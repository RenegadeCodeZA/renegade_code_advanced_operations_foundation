"""Handling Unit (LPN) lifecycle services.

Single implementation for every HU mutation: create, contents in/out/transfer,
intra-warehouse moves, nesting, merge, split, close/reopen, stage/ship/consume.
Every mutation appends a Handling Unit Movement row and emits an event.
Cross-warehouse movement is NOT done here — it happens through posting services
as part of depot flows (D-014); this module only records the resulting state.
"""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from renegade_code_advanced_operations_foundation.exceptions import (
	ConflictError,
	NotFoundError,
	throw_ops,
)
from renegade_code_advanced_operations_foundation.services import events, locations
from renegade_code_advanced_operations_foundation.services.config import get_config

# status -> statuses it may transition to (service-enforced)
ALLOWED_TRANSITIONS = {
	"Open": {"Closed", "Consumed", "Void", "In Transit"},
	"Closed": {"Open", "Staged", "In Transit", "Consumed", "Void"},
	"Staged": {"Closed", "Shipped", "Open"},
	"In Transit": {"Open", "Closed"},
	"Shipped": set(),
	"Consumed": set(),
	"Void": set(),
}

CONTENT_MUTABLE_STATUSES = {"Open"}
MOVABLE_STATUSES = {"Open", "Closed"}


# ---------------------------------------------------------------- helpers

def get_hu(name: str, *, for_update: bool = False):
	try:
		doc = frappe.get_doc("Handling Unit", name, for_update=for_update)
	except frappe.DoesNotExistError:
		frappe.clear_last_message()
		raise NotFoundError(
			_("Handling unit {0} does not exist.").format(name),
			error_code="FOUNDATION_HU_NOT_FOUND",
			details={"handling_unit": name},
		)
	return doc


def _assert_not_held(hu_doc, action: str):
	"""Quality holds land in F6; consult them when the doctype exists."""
	if not frappe.db.exists("DocType", "Operational Hold"):
		return
	from renegade_code_advanced_operations_foundation.services import quality

	quality.assert_not_held(handling_unit=hu_doc.name, action=action, company=hu_doc.company)


def _log_movement(hu_doc, movement_type, *, summary=None, task=None, voucher=None, **from_to):
	row = frappe.get_doc(
		{
			"doctype": "Handling Unit Movement",
			"handling_unit": hu_doc.name,
			"movement_type": movement_type,
			"occurred_at": now_datetime(),
			"employee": _current_employee(),
			"summary": frappe.as_json(summary) if summary else None,
			"task": task,
			"voucher_type": voucher[0] if voucher else None,
			"voucher_no": voucher[1] if voucher else None,
			**from_to,
		}
	)
	row.flags.ignore_permissions = True
	row.insert()
	return row.name


def _current_employee():
	if frappe.session.user in ("Administrator", "Guest"):
		return None
	return frappe.db.get_value("Employee", {"user_id": frappe.session.user, "status": "Active"}, "name")


def _emit(topic, hu_doc, payload=None):
	events.emit(
		topic,
		{"handling_unit": hu_doc.name, "warehouse": hu_doc.warehouse,
		 "storage_location": hu_doc.storage_location, "status": hu_doc.status, **(payload or {})},
		company=hu_doc.company,
		reference=("Handling Unit", hu_doc.name),
		actor_employee=_current_employee(),
	)


def _set_status(hu_doc, new_status, movement_type="Status Change", summary=None, voucher=None, task=None):
	if new_status not in ALLOWED_TRANSITIONS.get(hu_doc.status, set()):
		raise ConflictError(
			_("Handling unit {0} cannot go from {1} to {2}.").format(hu_doc.name, hu_doc.status, new_status),
			error_code="FOUNDATION_HU_INVALID_TRANSITION",
			details={"handling_unit": hu_doc.name, "from": hu_doc.status, "to": new_status},
		)
	old = hu_doc.status
	hu_doc.db_set("status", new_status, update_modified=True)
	hu_doc.status = new_status
	_log_movement(hu_doc, movement_type, summary={"from": old, "to": new_status, **(summary or {})},
				  voucher=voucher, task=task)


# ---------------------------------------------------------------- lifecycle

def create(
	*,
	hu_type: str,
	company: str,
	warehouse: str,
	storage_location: str | None = None,
	parent_handling_unit: str | None = None,
	name: str | None = None,
	sscc: str | None = None,
	reference: tuple[str, str] | None = None,
) -> dict:
	if storage_location:
		locations.assert_usable(storage_location, for_stock=True, action="place handling unit")
	doc = frappe.get_doc(
		{
			"doctype": "Handling Unit",
			"hu_type": hu_type,
			"company": company,
			"warehouse": warehouse,
			"storage_location": storage_location,
			"sscc": sscc,
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
		}
	)
	if name:
		doc.name = name
	doc.insert()
	if parent_handling_unit:
		nest(doc.name, parent_handling_unit)
		doc.reload()
	_log_movement(doc, "Create", to_warehouse=warehouse, to_location=storage_location)
	_emit("foundation.hu.created", doc, {"hu_type": hu_type})
	return get(doc.name)


def get(name: str) -> dict:
	doc = get_hu(name)
	contents = frappe.get_all(
		"Handling Unit Content",
		filters={"handling_unit": name},
		fields=["name", "item_code", "qty", "uom", "batch_no", "serial_no", "expiry_date"],
		order_by="item_code asc",
	)
	children = frappe.get_all(
		"Handling Unit",
		filters={"parent_handling_unit": name},
		fields=["name", "hu_type", "status"],
		order_by="creation asc",
	)
	return {
		"handling_unit": doc.name,
		"hu_type": doc.hu_type,
		"status": doc.status,
		"company": doc.company,
		"warehouse": doc.warehouse,
		"storage_location": doc.storage_location,
		"parent_handling_unit": doc.parent_handling_unit,
		"sscc": doc.sscc,
		"sealed": doc.sealed,
		"contents": contents,
		"children": children,
	}


# ---------------------------------------------------------------- contents

def add_content(
	hu: str,
	item_code: str,
	qty: float,
	*,
	batch_no: str | None = None,
	serial_no: str | None = None,
	source_voucher: tuple[str, str] | None = None,
	task: str | None = None,
) -> dict:
	qty = flt(qty)
	if qty <= 0:
		throw_ops("Quantity must be positive.", "FOUNDATION_HU_INVALID_QTY", details={"qty": qty})
	doc = get_hu(hu, for_update=True)
	_assert_content_mutable(doc)
	_assert_not_held(doc, "add content")
	item = _get_item(item_code)
	_validate_tracking(item, batch_no, serial_no, qty)

	filters = {
		"handling_unit": hu,
		"item_code": item_code,
		"batch_no": batch_no or "",
		"serial_no": serial_no or "",
	}
	existing = frappe.db.get_value("Handling Unit Content", filters, ["name", "qty"], as_dict=True)
	if existing:
		if serial_no:
			raise ConflictError(
				_("Serial {0} is already inside {1}.").format(serial_no, hu),
				error_code="FOUNDATION_HU_SERIAL_DUPLICATE",
			)
		frappe.db.set_value(
			"Handling Unit Content", existing.name, "qty", flt(existing.qty) + qty, update_modified=True
		)
		content_name = existing.name
	else:
		if serial_no and frappe.db.exists(
			"Handling Unit Content", {"serial_no": serial_no}
		):
			other = frappe.db.get_value("Handling Unit Content", {"serial_no": serial_no}, "handling_unit")
			raise ConflictError(
				_("Serial {0} is already inside handling unit {1}.").format(serial_no, other),
				error_code="FOUNDATION_HU_SERIAL_ELSEWHERE",
				details={"serial_no": serial_no, "handling_unit": other},
			)
		row = frappe.get_doc(
			{
				"doctype": "Handling Unit Content",
				"handling_unit": hu,
				"item_code": item_code,
				"qty": qty,
				"uom": item.stock_uom,
				# store "" (not NULL) for empty tracking fields so the composite
				# lookups in remove/transfer match — SQL NULL never equals ''
				"batch_no": batch_no or "",
				"serial_no": serial_no or "",
				"expiry_date": frappe.db.get_value("Batch", batch_no, "expiry_date") if batch_no else None,
				"owner_company": doc.company,
				"source_voucher_type": source_voucher[0] if source_voucher else None,
				"source_voucher_no": source_voucher[1] if source_voucher else None,
			}
		)
		row.flags.ignore_permissions = True
		row.insert()
		content_name = row.name

	_log_movement(
		doc, "Content In",
		summary={"item_code": item_code, "qty": qty, "batch_no": batch_no, "serial_no": serial_no},
		task=task, voucher=source_voucher,
	)
	return {"content": content_name, "handling_unit": hu}


def remove_content(
	hu: str,
	item_code: str,
	qty: float,
	*,
	batch_no: str | None = None,
	serial_no: str | None = None,
	task: str | None = None,
	voucher: tuple[str, str] | None = None,
	allow_closed: bool = False,
) -> dict:
	qty = flt(qty)
	doc = get_hu(hu, for_update=True)
	if not allow_closed:
		_assert_content_mutable(doc)
	_assert_not_held(doc, "remove content")

	filters = {
		"handling_unit": hu,
		"item_code": item_code,
		"batch_no": batch_no or "",
		"serial_no": serial_no or "",
	}
	existing = frappe.db.get_value("Handling Unit Content", filters, ["name", "qty"], as_dict=True)
	if not existing or flt(existing.qty) < qty - 1e-9:
		raise ConflictError(
			_("Handling unit {0} holds {1} of {2}, cannot remove {3}.").format(
				hu, flt(existing.qty) if existing else 0, item_code, qty
			),
			error_code="FOUNDATION_HU_INSUFFICIENT_CONTENT",
			details={
				"handling_unit": hu, "item_code": item_code,
				"available": flt(existing.qty) if existing else 0, "requested": qty,
			},
		)
	remaining = flt(existing.qty) - qty
	if remaining > 1e-9:
		frappe.db.set_value("Handling Unit Content", existing.name, "qty", remaining, update_modified=True)
	else:
		frappe.delete_doc("Handling Unit Content", existing.name, ignore_permissions=True, force=True)

	_log_movement(
		doc, "Content Out",
		summary={"item_code": item_code, "qty": qty, "batch_no": batch_no, "serial_no": serial_no},
		task=task, voucher=voucher,
	)
	return {"handling_unit": hu, "remaining": max(remaining, 0)}


def transfer_content(
	from_hu: str,
	to_hu: str,
	item_code: str,
	qty: float,
	*,
	batch_no: str | None = None,
	serial_no: str | None = None,
	task: str | None = None,
) -> dict:
	if from_hu == to_hu:
		throw_ops("Source and target handling units are the same.", "FOUNDATION_HU_SAME_UNIT")
	remove_content(from_hu, item_code, qty, batch_no=batch_no, serial_no=serial_no, task=task)
	return add_content(to_hu, item_code, qty, batch_no=batch_no, serial_no=serial_no, task=task)


def _assert_content_mutable(doc):
	if doc.status not in CONTENT_MUTABLE_STATUSES:
		raise ConflictError(
			_("Handling unit {0} is {1}; contents can only change while Open.").format(doc.name, doc.status),
			error_code="FOUNDATION_HU_NOT_OPEN",
			details={"handling_unit": doc.name, "status": doc.status},
		)


def _get_item(item_code):
	item = frappe.db.get_value(
		"Item", item_code, ["name", "stock_uom", "has_batch_no", "has_serial_no", "is_stock_item"], as_dict=True
	)
	if not item:
		raise NotFoundError(
			_("Item {0} does not exist.").format(item_code),
			error_code="FOUNDATION_ITEM_NOT_FOUND",
		)
	return item


def _validate_tracking(item, batch_no, serial_no, qty):
	if item.has_batch_no and not batch_no:
		throw_ops(
			f"Item {item.name} is batch-tracked; batch_no is required.",
			"FOUNDATION_HU_BATCH_REQUIRED", details={"item_code": item.name},
		)
	if item.has_serial_no and not serial_no:
		throw_ops(
			f"Item {item.name} is serialized; serial_no is required.",
			"FOUNDATION_HU_SERIAL_REQUIRED", details={"item_code": item.name},
		)
	if serial_no and abs(qty - 1) > 1e-9:
		throw_ops(
			"Serialized content rows must have qty 1.",
			"FOUNDATION_HU_SERIAL_QTY", details={"qty": qty},
		)
	if batch_no:
		batch_item = frappe.db.get_value("Batch", batch_no, "item")
		if batch_item != item.name:
			throw_ops(
				f"Batch {batch_no} belongs to item {batch_item}, not {item.name}.",
				"FOUNDATION_HU_BATCH_ITEM_MISMATCH",
				details={"batch_no": batch_no, "batch_item": batch_item, "item_code": item.name},
			)


# ---------------------------------------------------------------- movement

def move(hu: str, to_location: str, *, task: str | None = None) -> dict:
	"""Intra-warehouse physical move (no ERPNext posting — ARCHITECTURE §5)."""
	doc = get_hu(hu, for_update=True)
	if doc.status not in MOVABLE_STATUSES:
		raise ConflictError(
			_("Handling unit {0} is {1} and cannot be moved.").format(doc.name, doc.status),
			error_code="FOUNDATION_HU_NOT_MOVABLE",
			details={"handling_unit": doc.name, "status": doc.status},
		)
	if doc.parent_handling_unit:
		raise ConflictError(
			_("Handling unit {0} is nested inside {1}; move the parent or unnest first.").format(
				doc.name, doc.parent_handling_unit
			),
			error_code="FOUNDATION_HU_IS_NESTED",
			details={"handling_unit": doc.name, "parent": doc.parent_handling_unit},
		)
	_assert_not_held(doc, "move")
	target = locations.assert_usable(to_location, for_stock=True, action="move handling unit")
	if target.warehouse != doc.warehouse:
		throw_ops(
			"Cross-warehouse moves must go through a posting flow (transfer), not a physical move.",
			"FOUNDATION_HU_CROSS_WAREHOUSE_MOVE",
			details={"handling_unit": hu, "from_warehouse": doc.warehouse, "to_warehouse": target.warehouse},
		)
	_check_location_capacity(target)

	from_location = doc.storage_location
	doc.db_set("storage_location", target.name, update_modified=True)
	_move_children_with(doc, target.name)
	_log_movement(doc, "Move", from_warehouse=doc.warehouse, from_location=from_location,
				  to_warehouse=doc.warehouse, to_location=target.name, task=task)
	doc.storage_location = target.name
	_emit("foundation.hu.moved", doc, {"from_location": from_location, "to_location": target.name})
	return {"handling_unit": hu, "storage_location": target.name}


def _move_children_with(doc, to_location):
	for child in frappe.get_all("Handling Unit", filters={"parent_handling_unit": doc.name}, pluck="name"):
		frappe.db.set_value("Handling Unit", child, "storage_location", to_location, update_modified=True)
		_move_children_with(frappe._dict(name=child), to_location)


def _check_location_capacity(target_row):
	max_hus = frappe.db.get_value("Storage Location", target_row.name, "max_handling_units")
	if max_hus:
		current = frappe.db.count("Handling Unit", {"storage_location": target_row.name})
		if current >= max_hus:
			raise ConflictError(
				_("Storage location {0} is at capacity ({1} handling units).").format(
					target_row.location_code, max_hus
				),
				error_code="FOUNDATION_LOCATION_AT_CAPACITY",
				details={"location": target_row.name, "max_handling_units": max_hus},
			)


def record_warehouse_transfer(
	hu: str, to_warehouse: str, to_location: str | None, *, voucher: tuple[str, str], task: str | None = None
) -> dict:
	"""Record HU state after a POSTED cross-warehouse transfer (called by
	posting flows, never directly by devices)."""
	doc = get_hu(hu, for_update=True)
	from_warehouse, from_location = doc.warehouse, doc.storage_location
	if to_location:
		target = locations.assert_usable(to_location, for_stock=True, action="receive handling unit")
		if target.warehouse != to_warehouse:
			throw_ops(
				f"Location {to_location} is not in warehouse {to_warehouse}.",
				"FOUNDATION_HU_LOCATION_WAREHOUSE_MISMATCH",
			)
	frappe.db.set_value(
		"Handling Unit", hu,
		{"warehouse": to_warehouse, "storage_location": to_location},
		update_modified=True,
	)
	doc.warehouse, doc.storage_location = to_warehouse, to_location
	_log_movement(doc, "Move", from_warehouse=from_warehouse, from_location=from_location,
				  to_warehouse=to_warehouse, to_location=to_location, voucher=voucher, task=task)
	_emit("foundation.hu.moved", doc, {
		"from_warehouse": from_warehouse, "to_warehouse": to_warehouse, "voucher": list(voucher),
	})
	return {"handling_unit": hu, "warehouse": to_warehouse, "storage_location": to_location}


# ---------------------------------------------------------------- nesting

def nest(child: str, parent: str, *, task: str | None = None) -> dict:
	child_doc = get_hu(child, for_update=True)
	parent_doc = get_hu(parent, for_update=True)
	if child == parent:
		throw_ops("A handling unit cannot be nested into itself.", "FOUNDATION_HU_SELF_NEST")
	if child_doc.parent_handling_unit:
		raise ConflictError(
			_("Handling unit {0} is already nested in {1}.").format(child, child_doc.parent_handling_unit),
			error_code="FOUNDATION_HU_ALREADY_NESTED",
		)
	if parent_doc.status != "Open":
		raise ConflictError(
			_("Parent handling unit {0} is {1}; nesting requires Open.").format(parent, parent_doc.status),
			error_code="FOUNDATION_HU_PARENT_NOT_OPEN",
		)
	if child_doc.status not in MOVABLE_STATUSES:
		raise ConflictError(
			_("Handling unit {0} is {1} and cannot be nested.").format(child, child_doc.status),
			error_code="FOUNDATION_HU_NOT_MOVABLE",
		)
	if parent_doc.warehouse != child_doc.warehouse:
		throw_ops(
			"Parent and child handling units must be in the same warehouse.",
			"FOUNDATION_HU_NEST_WAREHOUSE_MISMATCH",
			details={"child_warehouse": child_doc.warehouse, "parent_warehouse": parent_doc.warehouse},
		)
	_assert_not_held(child_doc, "nest")
	_assert_not_held(parent_doc, "nest into")
	_validate_nesting_rules(child_doc, parent_doc)

	frappe.db.set_value(
		"Handling Unit", child,
		{"parent_handling_unit": parent, "storage_location": parent_doc.storage_location},
		update_modified=True,
	)
	_log_movement(child_doc, "Nest", from_parent=None, to_parent=parent,
				  to_location=parent_doc.storage_location, task=task)
	child_doc.parent_handling_unit = parent
	_emit("foundation.hu.nested", child_doc, {"parent": parent})
	return {"handling_unit": child, "parent_handling_unit": parent}


def unnest(child: str, *, to_location: str | None = None, task: str | None = None) -> dict:
	child_doc = get_hu(child, for_update=True)
	if not child_doc.parent_handling_unit:
		raise ConflictError(
			_("Handling unit {0} is not nested.").format(child),
			error_code="FOUNDATION_HU_NOT_NESTED",
		)
	_assert_not_held(child_doc, "unnest")
	old_parent = child_doc.parent_handling_unit
	updates = {"parent_handling_unit": None}
	if to_location:
		target = locations.assert_usable(to_location, for_stock=True, action="place handling unit")
		if target.warehouse != child_doc.warehouse:
			throw_ops(
				"Unnest target location is in a different warehouse.",
				"FOUNDATION_HU_CROSS_WAREHOUSE_MOVE",
			)
		updates["storage_location"] = to_location
	frappe.db.set_value("Handling Unit", child, updates, update_modified=True)
	_log_movement(child_doc, "Unnest", from_parent=old_parent, to_parent=None,
				  to_location=to_location or child_doc.storage_location, task=task)
	child_doc.parent_handling_unit = None
	_emit("foundation.hu.unnested", child_doc, {"old_parent": old_parent})
	return {"handling_unit": child, "parent_handling_unit": None}


def _validate_nesting_rules(child_doc, parent_doc):
	child_type = frappe.get_doc("Handling Unit Type", child_doc.hu_type)
	if not child_type.allow_nesting:
		throw_ops(
			f"Handling unit type {child_doc.hu_type} does not allow nesting.",
			"FOUNDATION_HU_TYPE_NO_NESTING",
		)
	allowed = [row.hu_type for row in (child_type.allowed_parent_types or [])]
	if allowed and parent_doc.hu_type not in allowed:
		throw_ops(
			f"Type {child_doc.hu_type} may only nest into: {', '.join(allowed)}.",
			"FOUNDATION_HU_PARENT_TYPE_NOT_ALLOWED",
			details={"parent_type": parent_doc.hu_type, "allowed": allowed},
		)
	max_depth = int(get_config("foundation.hu.nesting_max_depth") or 3)
	depth = 1
	cursor = parent_doc.parent_handling_unit
	while cursor:
		depth += 1
		if depth >= max_depth:
			throw_ops(
				f"Nesting depth limit ({max_depth}) reached.",
				"FOUNDATION_HU_NESTING_TOO_DEEP",
			)
		cursor = frappe.db.get_value("Handling Unit", cursor, "parent_handling_unit")


# ---------------------------------------------------------------- merge/split

def merge(source: str, target: str, *, task: str | None = None) -> dict:
	"""Move ALL contents of source into target; source becomes Consumed."""
	source_doc = get_hu(source, for_update=True)
	target_doc = get_hu(target, for_update=True)
	if source == target:
		throw_ops("Cannot merge a handling unit into itself.", "FOUNDATION_HU_SAME_UNIT")
	_assert_content_mutable(source_doc)
	_assert_content_mutable(target_doc)
	_assert_not_held(source_doc, "merge")
	_assert_not_held(target_doc, "merge into")
	if source_doc.warehouse != target_doc.warehouse:
		throw_ops(
			"Merging across warehouses is not allowed; transfer first.",
			"FOUNDATION_HU_NEST_WAREHOUSE_MISMATCH",
		)
	if frappe.db.exists("Handling Unit", {"parent_handling_unit": source}):
		throw_ops(
			"Source handling unit has nested children; unnest them before merging.",
			"FOUNDATION_HU_HAS_CHILDREN",
		)

	moved = []
	for row in frappe.get_all(
		"Handling Unit Content",
		filters={"handling_unit": source},
		fields=["item_code", "qty", "batch_no", "serial_no"],
	):
		remove_content(source, row.item_code, row.qty, batch_no=row.batch_no,
					   serial_no=row.serial_no, task=task)
		add_content(target, row.item_code, row.qty, batch_no=row.batch_no,
					serial_no=row.serial_no, task=task)
		moved.append(dict(row))

	_set_status(source_doc, "Consumed", movement_type="Merge",
				summary={"merged_into": target, "lines": len(moved)}, task=task)
	_log_movement(target_doc, "Merge", summary={"merged_from": source, "lines": len(moved)}, task=task)
	_emit("foundation.hu.merged", target_doc, {"merged_from": source, "lines": len(moved)})
	return {"source": source, "target": target, "moved_lines": len(moved)}


def split(
	source: str,
	lines: list[dict],
	*,
	hu_type: str | None = None,
	to_location: str | None = None,
	task: str | None = None,
) -> dict:
	"""Create a new HU containing the given subset of source's contents.

	lines: [{"item_code", "qty", "batch_no"?, "serial_no"?}, ...]
	"""
	source_doc = get_hu(source, for_update=True)
	_assert_content_mutable(source_doc)
	_assert_not_held(source_doc, "split")
	if not lines:
		throw_ops("At least one line is required to split.", "FOUNDATION_HU_SPLIT_EMPTY")

	new_hu = create(
		hu_type=hu_type or source_doc.hu_type,
		company=source_doc.company,
		warehouse=source_doc.warehouse,
		storage_location=to_location or source_doc.storage_location,
	)["handling_unit"]

	for line in lines:
		remove_content(source, line["item_code"], flt(line["qty"]),
					   batch_no=line.get("batch_no"), serial_no=line.get("serial_no"), task=task)
		add_content(new_hu, line["item_code"], flt(line["qty"]),
					batch_no=line.get("batch_no"), serial_no=line.get("serial_no"), task=task)

	_log_movement(source_doc, "Split", summary={"split_to": new_hu, "lines": len(lines)}, task=task)
	_emit("foundation.hu.split", source_doc, {"split_to": new_hu, "lines": len(lines)})
	return {"source": source, "new_handling_unit": new_hu, "moved_lines": len(lines)}


# ---------------------------------------------------------------- status ops

def close(hu: str, *, task: str | None = None) -> dict:
	doc = get_hu(hu, for_update=True)
	_set_status(doc, "Closed", task=task)
	_emit("foundation.hu.closed", doc)
	return {"handling_unit": hu, "status": "Closed"}


def reopen(hu: str, *, task: str | None = None) -> dict:
	doc = get_hu(hu, for_update=True)
	_set_status(doc, "Open", task=task)
	_emit("foundation.hu.reopened", doc)
	return {"handling_unit": hu, "status": "Open"}


def set_status(hu: str, status: str, *, voucher: tuple[str, str] | None = None, task: str | None = None) -> dict:
	"""Posting-flow hook for Staged / In Transit / Shipped / Consumed / Void."""
	doc = get_hu(hu, for_update=True)
	movement = {"Staged": "Stage", "Shipped": "Ship", "Consumed": "Consume", "Void": "Void"}.get(
		status, "Status Change"
	)
	_set_status(doc, status, movement_type=movement, voucher=voucher, task=task)
	_emit(f"foundation.hu.{movement.lower()}", doc)
	return {"handling_unit": hu, "status": status}
