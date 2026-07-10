# Copyright (c) 2026, Renegade Code
# Handling Unit (LPN). The document NAME is the scannable LPN identifier
# (internal series or SSCC-18, per Company Operations Profile — D-016).
# ALL mutations (contents, moves, nesting, merges, splits, status) go through
# services/handling_units.py, which appends Handling Unit Movement rows and
# emits events. Controllers only guard invariants.

import frappe
from frappe import _
from frappe.model.document import Document

from renegade_code_advanced_operations_foundation.services import naming


class HandlingUnit(Document):
	def autoname(self):
		if self.name:  # service may pre-assign (e.g. captured SSCC as LPN)
			return
		mode = frappe.db.get_value(
			"Company Operations Profile", {"company": self.company}, "hu_id_mode"
		)
		if mode == "SSCC":
			self.name = naming.next_sscc(self.company)
		else:
			self.name = naming.make_company_series_name("HU", self.company)

	def validate(self):
		if self.storage_location:
			location_wh = frappe.db.get_value("Storage Location", self.storage_location, "warehouse")
			if location_wh != self.warehouse:
				frappe.throw(
					_("Storage location {0} is in warehouse {1}, but this handling unit is in {2}.").format(
						self.storage_location, location_wh, self.warehouse
					)
				)
		wh_company = frappe.db.get_value("Warehouse", self.warehouse, "company")
		if wh_company != self.company:
			frappe.throw(
				_("Warehouse {0} belongs to {1}, not {2}.").format(self.warehouse, wh_company, self.company)
			)

	def on_trash(self):
		if frappe.db.exists("Handling Unit Content", {"handling_unit": self.name}):
			frappe.throw(_("Handling unit {0} still has contents and cannot be deleted.").format(self.name))
		if frappe.db.exists("Handling Unit", {"parent_handling_unit": self.name}):
			frappe.throw(_("Handling unit {0} still has nested children.").format(self.name))


def on_doctype_update():
	frappe.db.add_index("Handling Unit", ["warehouse", "status"])
	frappe.db.add_index("Handling Unit", ["storage_location", "status"])
