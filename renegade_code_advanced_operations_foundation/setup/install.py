# Copyright (c) 2026, Renegade Code
# Idempotent install/migrate setup. Runs on after_install and after_migrate.

import frappe

OPERATIONS_SETTINGS_DEFAULTS = {
	"enable_event_log": 1,
	"event_retention_days": 180,
	"idempotency_ttl_hours": 48,
	"default_label_renderer": "HTML",
	"scan_fallback_to_core": 1,
	"task_claim_limit": 3,
}


DEFAULT_LOCATION_TYPES = [
	{"name": "Zone", "depth_hint": 1, "holds_stock": 0},
	{"name": "Aisle", "depth_hint": 2, "holds_stock": 0},
	{"name": "Rack", "depth_hint": 3, "holds_stock": 0},
	{"name": "Level", "depth_hint": 4, "holds_stock": 0},
	{"name": "Position", "depth_hint": 5, "holds_stock": 1},
	{"name": "Receiving", "depth_hint": 1, "holds_stock": 1},
	{"name": "Staging Lane", "depth_hint": 1, "holds_stock": 1, "is_staging": 1},
	{"name": "Dock", "depth_hint": 1, "holds_stock": 1, "is_dock": 1},
	{"name": "Quarantine", "depth_hint": 1, "holds_stock": 1, "is_quarantine": 1},
]


DEFAULT_HU_TYPES = [
	{"name": "Pallet", "is_shippable": 1, "allow_nesting": 0, "default_max_weight_kg": 1000},
	{"name": "Carton", "is_shippable": 1, "allow_nesting": 1, "parents": ["Pallet"]},
	{"name": "Tote", "is_shippable": 0, "allow_nesting": 1, "parents": ["Pallet"]},
]


DEFAULT_LABEL_TEMPLATES = [
	{
		"name": "Standard Handling Unit Label",
		"label_type": "Handling Unit",
		"renderer": "HTML",
		"width_mm": 100,
		"height_mm": 150,
		"is_default_for_type": 1,
		"body": (
			"<div class=\"hu-label\">\n"
			"  <div class=\"head\">{{ hu.hu_type }} — {{ hu.company }}</div>\n"
			"  <div class=\"code\">{{ hu.handling_unit }}</div>\n"
			"  <div class=\"barcode\">{{ barcode_svg(hu.handling_unit) }}</div>\n"
			"  <div class=\"meta\">WH: {{ hu.warehouse }}</div>\n"
			"  {% if hu.contents %}<table class=\"contents\">\n"
			"  {% for line in hu.contents[:6] %}<tr><td>{{ line.item_code }}</td>"
			"<td>{{ line.qty }} {{ line.uom }}</td><td>{{ line.batch_no or '' }}</td></tr>{% endfor %}\n"
			"  </table>{% endif %}\n"
			"  <div class=\"printed\">{{ now }}</div>\n"
			"</div>"
		),
		"css": (
			".hu-label { padding: 4mm; }\n"
			".head { font-size: 10pt; }\n"
			".code { font-size: 16pt; font-weight: bold; margin: 2mm 0; }\n"
			".barcode svg { width: 90mm; height: 20mm; }\n"
			".contents { width: 100%; font-size: 8pt; border-collapse: collapse; }\n"
			".contents td { border-bottom: 0.2mm solid #999; padding: 1mm; }\n"
			".printed { font-size: 7pt; margin-top: 2mm; }"
		),
	},
	{
		"name": "Standard Location Label",
		"label_type": "Storage Location",
		"renderer": "HTML",
		"width_mm": 100,
		"height_mm": 50,
		"is_default_for_type": 1,
		"body": (
			"<div class=\"loc-label\">\n"
			"  <div class=\"code\">{{ location.location_code }}</div>\n"
			"  <div class=\"barcode\">{{ barcode_svg(location.barcode) }}</div>\n"
			"  <div class=\"meta\">{{ location.warehouse }} · {{ location.location_type }}</div>\n"
			"</div>"
		),
		"css": (
			".loc-label { padding: 3mm; text-align: center; }\n"
			".code { font-size: 20pt; font-weight: bold; }\n"
			".barcode svg { width: 80mm; height: 15mm; }\n"
			".meta { font-size: 8pt; }"
		),
	},
]


DEFAULT_HOLD_REASONS = [
	{"name": "Quality Inspection", "block_move": 0, "block_pick": 1, "block_ship": 1,
	 "block_receive_putaway": 0, "description": "Awaiting quality inspection outcome."},
	{"name": "Damage", "block_move": 0, "block_pick": 1, "block_ship": 1,
	 "requires_note": 1, "description": "Damaged goods pending disposition."},
	{"name": "Recall", "block_move": 1, "block_pick": 1, "block_ship": 1,
	 "block_receive_putaway": 1, "description": "Product recall — full stop."},
	{"name": "Administrative", "block_move": 0, "block_pick": 1, "block_ship": 1,
	 "description": "Administrative hold (billing, documentation, customer request)."},
]


DEFAULT_TEMPERATURE_ZONES = [
	{"name": "Ambient", "min_c": 10, "max_c": 25, "description": "Room temperature / dry goods."},
	{"name": "Chilled", "min_c": 0, "max_c": 8, "description": "Refrigerated / cold chain."},
	{"name": "Frozen", "min_c": -25, "max_c": -18, "description": "Frozen storage."},
]


def after_install():
	ensure_operations_settings_defaults()
	ensure_location_types()
	ensure_hu_types()
	ensure_task_types()
	ensure_label_templates()
	ensure_hold_reasons()
	ensure_temperature_zones()


def after_migrate():
	ensure_operations_settings_defaults()
	ensure_location_types()
	ensure_hu_types()
	ensure_task_types()
	ensure_label_templates()
	ensure_hold_reasons()
	ensure_temperature_zones()


def ensure_temperature_zones():
	for spec in DEFAULT_TEMPERATURE_ZONES:
		if frappe.db.exists("Temperature Zone", spec["name"]):
			continue
		doc = frappe.get_doc({"doctype": "Temperature Zone", **spec})
		doc.flags.ignore_permissions = True
		doc.insert()


def ensure_hold_reasons():
	for spec in DEFAULT_HOLD_REASONS:
		if frappe.db.exists("Hold Reason", spec["name"]):
			continue
		doc = frappe.get_doc({"doctype": "Hold Reason", **spec})
		doc.flags.ignore_permissions = True
		doc.insert()


def ensure_label_templates():
	"""Seed the standard label templates (idempotent; users may clone/replace
	and re-point the default flag — seeds are only created, never overwritten)."""
	for spec in DEFAULT_LABEL_TEMPLATES:
		if frappe.db.exists("Label Template", spec["name"]):
			continue
		doc = frappe.get_doc({"doctype": "Label Template", **spec})
		doc.flags.ignore_permissions = True
		doc.insert()


def ensure_task_types():
	"""Sync task types contributed via the renegade_ops_task_types hook.

	Apps declare: renegade_ops_task_types = [{"name": "pick", "title": "Pick", ...}]
	Existing types are updated field-by-field (idempotent); user-added types
	are never touched.
	"""
	declared = []
	for entry in frappe.get_hooks("renegade_ops_task_types") or []:
		if isinstance(entry, dict):
			declared.append(entry)
		elif isinstance(entry, list):
			declared.extend(entry)
	for spec in declared:
		spec = dict(spec)
		name = spec.pop("name")
		if frappe.db.exists("Operations Task Type", name):
			doc = frappe.get_doc("Operations Task Type", name)
			changed = False
			for field, value in spec.items():
				if doc.get(field) != value:
					doc.set(field, value)
					changed = True
			if changed:
				doc.flags.ignore_permissions = True
				doc.save()
		else:
			doc = frappe.get_doc({"doctype": "Operations Task Type", "name": name, **spec})
			doc.flags.ignore_permissions = True
			doc.insert()


def ensure_hu_types():
	"""Seed standard handling-unit types (idempotent; user-extensible data)."""
	for spec in DEFAULT_HU_TYPES:
		if frappe.db.exists("Handling Unit Type", spec["name"]):
			continue
		parents = spec.pop("parents", [])
		doc = frappe.get_doc({"doctype": "Handling Unit Type", **spec})
		for parent in parents:
			doc.append("allowed_parent_types", {"hu_type": parent})
		doc.flags.ignore_permissions = True
		doc.insert()
		spec["parents"] = parents


def ensure_location_types():
	"""Seed the standard location types (idempotent; user-extensible data)."""
	for spec in DEFAULT_LOCATION_TYPES:
		if frappe.db.exists("Storage Location Type", spec["name"]):
			continue
		doc = frappe.get_doc({"doctype": "Storage Location Type", **spec})
		doc.flags.ignore_permissions = True
		doc.insert()


def ensure_operations_settings_defaults():
	"""Materialize Single defaults. Frappe does not persist JSON field defaults
	for Singles until first save, and get_single_value casts absent Check
	fields to 0 — so unsaved settings would read as 'disabled'. Only fills
	fields that have never been stored; never overwrites user choices."""
	stored = set(
		frappe.get_all(
			"Singles",
			filters={"doctype": "Operations Settings"},
			pluck="field",
			order_by=None,  # tabSingles has no creation column
		)
	)
	doc = frappe.get_single("Operations Settings")
	changed = False
	for field, value in OPERATIONS_SETTINGS_DEFAULTS.items():
		if field not in stored:
			doc.set(field, value)
			changed = True
	if changed:
		doc.flags.ignore_permissions = True
		doc.save()
