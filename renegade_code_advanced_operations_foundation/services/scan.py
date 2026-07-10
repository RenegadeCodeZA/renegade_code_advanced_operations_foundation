"""Scan-resolution service: one normalized answer for every barcode.

Pipeline (first hit wins, ARCHITECTURE.md section 11):
1. GS1 element strings (AIs -> entities: SSCC->HU, GTIN->Item, batch, serial, ...)
2. Internal identifiers: Storage Location barcode, Handling Unit (LPN), Task
3. Extra resolvers contributed via the renegade_ops_scan_resolvers hook
4. ERPNext entities: Item barcode, Batch, Serial No
5. Optional fallback to erpnext.stock.utils.scan_barcode
6. FOUNDATION_SCAN_UNRESOLVED

Every workflow (foundation + depot + future forge/middleware) consumes THIS
service; new label conventions become new resolvers, not flow forks.
"""

import frappe

from renegade_code_advanced_operations_foundation.exceptions import ScanUnresolvedError
from renegade_code_advanced_operations_foundation.services import gs1

RESOLVERS_HOOK = "renegade_ops_scan_resolvers"


def resolve(raw: str, *, company: str | None = None, context: dict | None = None) -> dict:
	if not raw or not str(raw).strip():
		raise ScanUnresolvedError("Empty scan.", details={"raw": raw})
	raw = str(raw).strip()
	context = context or {}

	result = _try_gs1(raw, company)
	if result:
		return result

	result = _try_internal(raw, company)
	if result:
		return result

	result = _try_hook_resolvers(raw, company, context)
	if result:
		return result

	result = _try_erpnext_entities(raw, context)
	if result:
		return result

	result = _try_core_fallback(raw, context)
	if result:
		return result

	raise ScanUnresolvedError(
		frappe._("Scan could not be resolved: {0}").format(raw),
		details={"raw": raw},
	)


# ------------------------------------------------------------------ steps

def _try_gs1(raw, company):
	if not gs1.is_probably_gs1(raw):
		return None
	try:
		parsed = gs1.parse(raw)
	except ValueError:
		return None

	ais = parsed["ais"]
	entities = {"raw_ais": {ai: data["value"] for ai, data in ais.items()}}

	if "00" in ais:
		sscc = ais["00"]["value"]
		entities["sscc"] = sscc
		hu = _hu_by_sscc(sscc)
		if hu:
			entities["handling_unit"] = hu

	if "01" in ais:
		entities["gtin"] = ais["01"]["value"]
		item = _item_by_gtin(ais["01"]["value"])
		if item:
			entities["item"] = item

	for ai, key in (("10", "batch_id"), ("21", "serial_id"), ("17", "expiry_date"),
					("15", "best_before_date"), ("30", "qty"), ("37", "qty")):
		if ai in ais and key not in entities:
			entities[key] = ais[ai]["value"]
	for ai, data in ais.items():
		if len(ai) == 4 and data["label"].startswith(("net_weight", "gross_weight")):
			entities.setdefault("weight", data["value"])

	if entities.get("item") and entities.get("batch_id"):
		batch = _batch_lookup(entities["batch_id"], entities["item"])
		if batch:
			entities["batch"] = batch
	if entities.get("item") and entities.get("serial_id"):
		serial = frappe.db.get_value(
			"Serial No", {"serial_no": entities["serial_id"], "item_code": entities["item"]}, "name"
		)
		if serial:
			entities["serial"] = serial

	scan_type = "gs1_sscc" if "sscc" in entities else "gs1_item"
	return {"scan_type": scan_type, "entities": entities, "source": "gs1"}


def _try_internal(raw, company):
	# storage location (name or explicit barcode)
	location = frappe.db.get_value(
		"Storage Location", {"barcode": raw},
		["name", "location_code", "warehouse", "company", "status"], as_dict=True,
	) or (frappe.db.get_value(
		"Storage Location", {"name": raw},
		["name", "location_code", "warehouse", "company", "status"], as_dict=True,
	) if raw.startswith("SL-") else None)
	if location:
		return {
			"scan_type": "storage_location",
			"entities": {"location": dict(location)},
			"source": "internal",
		}

	hu = frappe.db.get_value(
		"Handling Unit", raw,
		["name", "hu_type", "status", "warehouse", "storage_location", "company"], as_dict=True,
	) or _hu_row_by_sscc(raw)
	if hu:
		return {"scan_type": "handling_unit", "entities": {"handling_unit_info": dict(hu), "handling_unit": hu.name}, "source": "internal"}

	if raw.startswith("TASK-") and frappe.db.exists("Operations Task", raw):
		return {"scan_type": "task", "entities": {"task": raw}, "source": "internal"}
	return None


def _try_hook_resolvers(raw, company, context):
	for handler_path in frappe.get_hooks(RESOLVERS_HOOK) or []:
		try:
			result = frappe.get_attr(handler_path)(raw=raw, company=company, context=context)
		except Exception:
			frappe.log_error(title=f"Scan resolver failed: {handler_path}"[:140])
			continue
		if result:
			result.setdefault("source", handler_path)
			return result
	return None


def _try_erpnext_entities(raw, context):
	item = _item_by_gtin(raw)
	if item:
		return {"scan_type": "item", "entities": {"item": item}, "source": "item_barcode"}

	batch_item = context.get("item")
	batch = _batch_lookup(raw, batch_item)
	if batch:
		item_of_batch = frappe.db.get_value("Batch", batch, "item")
		return {
			"scan_type": "batch",
			"entities": {"batch": batch, "item": item_of_batch},
			"source": "batch",
		}

	serial = frappe.db.get_value("Serial No", raw, ["name", "item_code"], as_dict=True)
	if serial:
		return {
			"scan_type": "serial",
			"entities": {"serial": serial.name, "item": serial.item_code},
			"source": "serial",
		}
	return None


def _try_core_fallback(raw, context):
	if not frappe.db.get_single_value("Operations Settings", "scan_fallback_to_core"):
		return None
	try:
		from erpnext.stock.utils import scan_barcode

		core = scan_barcode(raw)
	except Exception:
		return None
	if not core:
		return None
	entities = {}
	if core.get("item_code"):
		entities["item"] = core["item_code"]
	if core.get("batch_no"):
		entities["batch"] = core["batch_no"]
	if core.get("serial_no"):
		entities["serial"] = core["serial_no"]
	if not entities:
		return None
	return {"scan_type": "core", "entities": entities, "source": "erpnext_scan_barcode"}


# ------------------------------------------------------------------ lookups

def _item_by_gtin(gtin: str):
	if not gtin:
		return None
	candidates = {gtin, gtin.lstrip("0"), gtin.zfill(14)}
	for candidate in candidates:
		if not candidate:
			continue
		item = frappe.db.get_value("Item Barcode", {"barcode": candidate}, "parent")
		if item:
			return item
	return None


def _batch_lookup(batch_id: str, item: str | None):
	if not batch_id:
		return None
	if item:
		batch = frappe.db.get_value("Batch", {"batch_id": batch_id, "item": item}, "name")
		if batch:
			return batch
		return None
	return frappe.db.get_value("Batch", {"name": batch_id}, "name")


def _hu_by_sscc(sscc: str):
	row = _hu_row_by_sscc(sscc)
	return row.name if row else None


def _hu_row_by_sscc(sscc: str):
	fields = ["name", "hu_type", "status", "warehouse", "storage_location", "company"]
	row = frappe.db.get_value("Handling Unit", {"name": sscc}, fields, as_dict=True)
	if not row:
		row = frappe.db.get_value("Handling Unit", {"sscc": sscc}, fields, as_dict=True)
	return row
