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


def after_install():
	ensure_operations_settings_defaults()
	ensure_location_types()
	ensure_hu_types()
	ensure_task_types()


def after_migrate():
	ensure_operations_settings_defaults()
	ensure_location_types()
	ensure_hu_types()
	ensure_task_types()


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
