# Copyright (c) 2026, Renegade Code

import frappe
from frappe import _
from frappe.model.document import Document


class TemperatureZone(Document):
	def validate(self):
		if self.min_c is not None and self.max_c is not None and self.min_c > self.max_c:
			frappe.throw(_("Minimum temperature cannot exceed maximum temperature."))
