# Copyright (c) 2026, Renegade Code
# Placement/release go through services/quality.py (role checks + events).

import frappe
from frappe import _
from frappe.model.document import Document


class OperationalHold(Document):
	def validate(self):
		scope_field = {
			"Handling Unit": "handling_unit",
			"Storage Location": "storage_location",
			"Batch": "batch_no",
			"Item-Warehouse": "item_code",
		}[self.hold_scope]
		if not self.get(scope_field):
			frappe.throw(_("Hold scope {0} requires {1}.").format(self.hold_scope, scope_field))
		reason = frappe.db.get_value(
			"Hold Reason", self.reason, ["requires_note"], as_dict=True
		)
		if reason and reason.requires_note and not self.placement_note:
			frappe.throw(_("Hold reason {0} requires a placement note.").format(self.reason))


def on_doctype_update():
	frappe.db.add_index("Operational Hold", ["status", "handling_unit"])
	frappe.db.add_index("Operational Hold", ["status", "storage_location"])
	frappe.db.add_index("Operational Hold", ["status", "batch_no"])
	frappe.db.add_index("Operational Hold", ["status", "item_code", "warehouse"])
