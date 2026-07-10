"""Quality primitives: operational holds, inspection triggers (D-012).

Holds are the workflow; ERPNext Quality Inspection records are created when
configuration demands them. Enforcement is a cheap indexed lookup consulted
by HU / task / posting services (assert_not_held).
"""

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from renegade_code_advanced_operations_foundation.exceptions import (
	ConflictError,
	NotFoundError,
	PermissionDeniedError,
	throw_ops,
)
from renegade_code_advanced_operations_foundation.services import events

# action name -> hold block flag
ACTION_FLAGS = {
	"move": "block_move",
	"nest": "block_move",
	"nest into": "block_move",
	"unnest": "block_move",
	"merge": "block_move",
	"merge into": "block_move",
	"split": "block_move",
	"add content": "block_move",
	"remove content": "block_move",
	"place handling unit": "block_move",
	"pick": "block_pick",
	"ship": "block_ship",
	"stage": "block_ship",
	"receive_putaway": "block_receive_putaway",
	"putaway": "block_receive_putaway",
}


# ---------------------------------------------------------------- placement

def place_hold(
	*,
	scope: str,
	company: str,
	reason: str,
	handling_unit: str | None = None,
	storage_location: str | None = None,
	batch_no: str | None = None,
	item_code: str | None = None,
	warehouse: str | None = None,
	note: str | None = None,
	reference: tuple[str, str] | None = None,
) -> dict:
	reason_row = frappe.db.get_value(
		"Hold Reason", reason,
		["name", "block_move", "block_pick", "block_ship", "block_receive_putaway"],
		as_dict=True,
	)
	if not reason_row:
		raise NotFoundError(
			_("Hold reason {0} does not exist.").format(reason),
			error_code="FOUNDATION_HOLD_REASON_NOT_FOUND",
		)
	doc = frappe.get_doc(
		{
			"doctype": "Operational Hold",
			"hold_scope": scope,
			"company": company,
			"reason": reason,
			"handling_unit": handling_unit,
			"storage_location": storage_location,
			"batch_no": batch_no,
			"item_code": item_code,
			"warehouse": warehouse,
			"status": "Active",
			"block_move": reason_row.block_move,
			"block_pick": reason_row.block_pick,
			"block_ship": reason_row.block_ship,
			"block_receive_putaway": reason_row.block_receive_putaway,
			"placed_by": frappe.session.user,
			"placed_at": now_datetime(),
			"placement_note": note,
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	events.emit(
		"foundation.hold.placed",
		{"hold": doc.name, "scope": scope, "reason": reason,
		 "handling_unit": handling_unit, "storage_location": storage_location,
		 "batch_no": batch_no, "item_code": item_code},
		company=company,
		reference=("Operational Hold", doc.name),
	)
	return {"hold": doc.name, "status": "Active"}


def release_hold(hold: str, *, note: str | None = None) -> dict:
	doc = frappe.get_doc("Operational Hold", hold)
	if doc.status != "Active":
		raise ConflictError(
			_("Hold {0} is already released.").format(hold),
			error_code="FOUNDATION_HOLD_NOT_ACTIVE",
		)
	release_role = frappe.db.get_value("Hold Reason", doc.reason, "release_role")
	roles = set(frappe.get_roles())
	if release_role and release_role not in roles and "System Manager" not in roles:
		raise PermissionDeniedError(
			_("Releasing this hold requires the role {0}.").format(release_role),
			details={"required_role": release_role},
		)
	doc.db_set(
		{
			"status": "Released",
			"released_by": frappe.session.user,
			"released_at": now_datetime(),
			"release_note": note or "",
		}
	)
	events.emit(
		"foundation.hold.released",
		{"hold": hold, "scope": doc.hold_scope, "reason": doc.reason},
		company=doc.company,
		reference=("Operational Hold", hold),
	)
	return {"hold": hold, "status": "Released"}


# ---------------------------------------------------------------- enforcement

def assert_not_held(
	*,
	action: str,
	company: str | None = None,
	handling_unit: str | None = None,
	storage_location: str | None = None,
	batch_no: str | None = None,
	item_code: str | None = None,
	warehouse: str | None = None,
):
	"""Raise FOUNDATION_HELD if an Active hold blocks this action on any given scope."""
	flag = ACTION_FLAGS.get(action, "block_move")
	if handling_unit and not storage_location:
		storage_location = frappe.db.get_value("Handling Unit", handling_unit, "storage_location")

	checks = []
	if handling_unit:
		checks.append({"handling_unit": handling_unit})
	if storage_location:
		checks.append({"storage_location": storage_location})
	if batch_no:
		checks.append({"batch_no": batch_no})
	if item_code and warehouse:
		checks.append({"item_code": item_code, "warehouse": warehouse})

	for scope_filter in checks:
		hold = frappe.db.get_value(
			"Operational Hold",
			{"status": "Active", flag: 1, **scope_filter},
			["name", "reason", "hold_scope"],
			as_dict=True,
		)
		if hold:
			throw_ops(
				f"Blocked by hold {hold.name} ({hold.reason}, scope {hold.hold_scope}).",
				"FOUNDATION_HELD",
				details={"hold": hold.name, "reason": hold.reason, "action": action, **scope_filter},
				http_status_code=409,
				exc=ConflictError,
			)


def active_holds(
	*,
	company: str | None = None,
	handling_unit: str | None = None,
	storage_location: str | None = None,
	batch_no: str | None = None,
	limit: int = 100,
) -> list[dict]:
	filters = {"status": "Active"}
	if company:
		filters["company"] = company
	if handling_unit:
		filters["handling_unit"] = handling_unit
	if storage_location:
		filters["storage_location"] = storage_location
	if batch_no:
		filters["batch_no"] = batch_no
	return frappe.get_all(
		"Operational Hold",
		filters=filters,
		fields=["name", "hold_scope", "reason", "handling_unit", "storage_location",
				"batch_no", "item_code", "warehouse", "placed_by", "placed_at",
				"block_move", "block_pick", "block_ship", "block_receive_putaway"],
		order_by="placed_at desc",
		limit=cint(limit),
	)


# ---------------------------------------------------------------- triggers

def evaluate_triggers(
	trigger_event: str,
	*,
	company: str,
	warehouse: str | None = None,
	item_code: str | None = None,
	supplier: str | None = None,
	context: dict | None = None,
) -> list[dict]:
	"""Evaluate Inspection Trigger Rules for an operational event.

	Returns actions performed: [{"rule", "action", "hold"?, "quality_inspection"?}].
	Callers pass context for hold placement (handling_unit / batch_no / reference).
	"""
	context = context or {}
	item_group = frappe.db.get_value("Item", item_code, "item_group") if item_code else None
	rules = frappe.get_all(
		"Inspection Trigger Rule",
		filters={"trigger_event": trigger_event, "active": 1},
		fields=["name", "company", "warehouse", "item_code", "item_group", "supplier",
				"sampling_mode", "sampling_value", "action", "hold_reason", "qi_template"],
	)
	performed = []
	for rule in rules:
		if rule.company and rule.company != company:
			continue
		if rule.warehouse and rule.warehouse != warehouse:
			continue
		if rule.item_code and rule.item_code != item_code:
			continue
		if rule.item_group and rule.item_group != item_group:
			continue
		if rule.supplier and rule.supplier != supplier:
			continue
		if not _sampled(rule):
			continue

		outcome = {"rule": rule.name, "action": rule.action}
		if rule.action in ("Place Hold", "Both"):
			hold = place_hold(
				scope="Handling Unit" if context.get("handling_unit") else "Batch",
				company=company,
				reason=rule.hold_reason,
				handling_unit=context.get("handling_unit"),
				batch_no=context.get("batch_no") if not context.get("handling_unit") else None,
				note=f"Auto-hold by rule {rule.name} on {trigger_event}",
				reference=context.get("reference"),
			)
			outcome["hold"] = hold["hold"]
		if rule.action in ("Create Quality Inspection", "Both") and item_code:
			outcome["quality_inspection"] = _create_quality_inspection(rule, item_code, context)
		performed.append(outcome)
	return performed


def _sampled(rule) -> bool:
	if rule.sampling_mode == "All":
		return True
	counter_key = f"ops_trigger_counter::{rule.name}"
	count = frappe.cache.incrby(counter_key, 1)
	if rule.sampling_mode == "Every Nth":
		return count % max(int(rule.sampling_value or 1), 1) == 0
	if rule.sampling_mode == "Percent":
		# deterministic modulo sampling — every worker-independent, restart-safe
		return (count * 100) % 10000 < (rule.sampling_value or 0) * 100
	return True


def _create_quality_inspection(rule, item_code, context):
	reference = context.get("reference") or (None, None)
	doc = frappe.get_doc(
		{
			"doctype": "Quality Inspection",
			"inspection_type": "Incoming",
			"reference_type": reference[0] if reference[0] in _QI_REFERENCE_TYPES else None,
			"reference_name": reference[1] if reference[0] in _QI_REFERENCE_TYPES else None,
			"item_code": item_code,
			"batch_no": context.get("batch_no"),
			"sample_size": context.get("sample_size") or 1,
			"inspected_by": frappe.session.user,
			"quality_inspection_template": rule.qi_template,
			"status": "Under Review",
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


_QI_REFERENCE_TYPES = {
	"Purchase Receipt", "Purchase Invoice", "Subcontracting Receipt",
	"Delivery Note", "Sales Invoice", "Stock Entry", "Job Card",
}
