"""Storage-location services: creation, lookup, status, usability checks.

All flows (foundation HU moves, depot putaway/pick/count) consult these
helpers rather than querying Storage Location directly.
"""

import frappe
from frappe import _

from renegade_code_advanced_operations_foundation.exceptions import (
	NotFoundError,
	throw_ops,
)
from renegade_code_advanced_operations_foundation.services import events


def get_by_barcode(barcode: str, *, company: str | None = None) -> dict:
	"""Indexed lookup of a location by barcode or name. Hot path for scans."""
	fields = [
		"name", "location_code", "barcode", "warehouse", "company", "status",
		"location_type", "is_group", "pick_sequence", "parent_storage_location",
	]
	row = frappe.db.get_value("Storage Location", {"barcode": barcode}, fields, as_dict=True)
	if not row:
		row = frappe.db.get_value("Storage Location", {"name": barcode}, fields, as_dict=True)
	if not row:
		raise NotFoundError(
			_("No storage location matches {0}.").format(barcode),
			error_code="FOUNDATION_LOCATION_NOT_FOUND",
			details={"barcode": barcode},
		)
	if company and row.company != company:
		raise NotFoundError(
			_("Storage location {0} belongs to another company.").format(barcode),
			error_code="FOUNDATION_LOCATION_NOT_FOUND",
			details={"barcode": barcode, "company": company},
		)
	return row


def create_location(
	*,
	location_code: str,
	warehouse: str,
	location_type: str,
	parent: str | None = None,
	is_group: bool = False,
	barcode: str | None = None,
	pick_sequence: int = 0,
	**attributes,
) -> str:
	doc = frappe.get_doc(
		{
			"doctype": "Storage Location",
			"location_code": location_code,
			"warehouse": warehouse,
			"location_type": location_type,
			"parent_storage_location": parent,
			"is_group": 1 if is_group else 0,
			"barcode": barcode,
			"pick_sequence": pick_sequence,
			**attributes,
		}
	)
	doc.insert()
	return doc.name


def build_hierarchy(warehouse: str, tree: dict, parent: str | None = None) -> list[str]:
	"""Create a nested location hierarchy from a dict spec (setup/demo tooling).

	tree = {"code": "A", "type": "Zone", "children": [...], ...attrs}
	"""
	created = []
	name = create_location(
		location_code=tree["code"],
		warehouse=warehouse,
		location_type=tree["type"],
		parent=parent,
		is_group=bool(tree.get("children")),
		pick_sequence=tree.get("pick_sequence", 0),
		**{k: v for k, v in tree.items() if k not in ("code", "type", "children", "pick_sequence")},
	)
	created.append(name)
	for child in tree.get("children", []):
		created.extend(build_hierarchy(warehouse, child, parent=name))
	return created


def set_status(location: str, status: str, *, reason: str | None = None) -> dict:
	if status not in ("Active", "Blocked", "Maintenance"):
		throw_ops(
			f"Invalid location status {status}.",
			"FOUNDATION_LOCATION_INVALID_STATUS",
			details={"status": status},
		)
	doc = frappe.get_doc("Storage Location", location)
	doc.status = status
	if reason:
		doc.notes = f"{doc.notes or ''}\n[{frappe.utils.now()}] {status}: {reason}".strip()
	doc.save()
	return {"location": doc.name, "status": doc.status}


def assert_usable(location: str, *, for_stock: bool = True, action: str = "use") -> dict:
	"""Guard used by HU placement / putaway / picking services."""
	row = frappe.db.get_value(
		"Storage Location",
		location,
		["name", "location_code", "status", "is_group", "location_type", "warehouse", "company"],
		as_dict=True,
	)
	if not row:
		raise NotFoundError(
			_("Storage location {0} does not exist.").format(location),
			error_code="FOUNDATION_LOCATION_NOT_FOUND",
		)
	if row.status != "Active":
		throw_ops(
			f"Storage location {row.location_code} is {row.status}.",
			"FOUNDATION_LOCATION_NOT_ACTIVE",
			details={"location": row.name, "status": row.status, "action": action},
			http_status_code=409,
		)
	if for_stock:
		if row.is_group:
			throw_ops(
				f"Storage location {row.location_code} is a group and cannot hold stock.",
				"FOUNDATION_LOCATION_IS_GROUP",
				details={"location": row.name},
			)
		holds_stock = frappe.db.get_value("Storage Location Type", row.location_type, "holds_stock")
		if not holds_stock:
			throw_ops(
				f"Location type {row.location_type} cannot hold stock.",
				"FOUNDATION_LOCATION_TYPE_NOT_STOCKABLE",
				details={"location": row.name, "location_type": row.location_type},
			)
	return row


def get_contents(location: str) -> dict:
	"""Handling units (and their content rollup) at a location."""
	loc = frappe.db.get_value(
		"Storage Location", location, ["name", "location_code", "warehouse", "status"], as_dict=True
	)
	if not loc:
		raise NotFoundError(
			_("Storage location {0} does not exist.").format(location),
			error_code="FOUNDATION_LOCATION_NOT_FOUND",
		)
	handling_units = []
	if frappe.db.exists("DocType", "Handling Unit"):
		handling_units = frappe.get_all(
			"Handling Unit",
			filters={"storage_location": loc.name},
			fields=["name", "hu_type", "status", "parent_handling_unit"],
			order_by="creation asc",
		)
	return {"location": loc, "handling_units": handling_units}
