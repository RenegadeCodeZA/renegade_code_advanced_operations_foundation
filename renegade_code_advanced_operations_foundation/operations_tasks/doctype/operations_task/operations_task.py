# Copyright (c) 2026, Renegade Code
# The unit of directed work. State transitions happen ONLY through
# services/tasks.py (atomic claim, guarded confirms) — the controller
# validates shape, never flow.

import frappe
from frappe import _
from frappe.model.document import Document


class OperationsTask(Document):
	def validate(self):
		wh_company = frappe.db.get_value("Warehouse", self.warehouse, "company")
		if wh_company != self.company:
			frappe.throw(
				_("Warehouse {0} belongs to {1}, not {2}.").format(self.warehouse, wh_company, self.company)
			)
		if self.zone:
			zone_wh = frappe.db.get_value("Storage Location", self.zone, "warehouse")
			if zone_wh != self.warehouse:
				frappe.throw(_("Zone {0} is not in warehouse {1}.").format(self.zone, self.warehouse))


def on_doctype_update():
	frappe.db.add_index("Operations Task", ["state", "warehouse", "task_type", "priority"])
	frappe.db.add_index("Operations Task", ["claimed_by", "state"])
	frappe.db.add_index("Operations Task", ["source_doctype", "source_name"])
