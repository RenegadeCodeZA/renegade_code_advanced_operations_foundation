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


def after_install():
	ensure_operations_settings_defaults()


def after_migrate():
	ensure_operations_settings_defaults()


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
