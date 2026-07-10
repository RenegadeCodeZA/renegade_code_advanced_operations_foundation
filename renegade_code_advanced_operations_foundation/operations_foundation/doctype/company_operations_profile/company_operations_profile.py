# Copyright (c) 2026, Renegade Code

import frappe
from frappe import _
from frappe.model.document import Document


class CompanyOperationsProfile(Document):
	def validate(self):
		if self.hu_id_mode == "SSCC" and not self.gs1_company_prefix:
			frappe.throw(_("GS1 Company Prefix is required when Handling Unit ID Mode is SSCC."))
		if self.gs1_company_prefix:
			prefix = self.gs1_company_prefix.strip()
			if not prefix.isdigit() or not (4 <= len(prefix) <= 12):
				frappe.throw(_("GS1 Company Prefix must be 4-12 digits."))
			self.gs1_company_prefix = prefix
