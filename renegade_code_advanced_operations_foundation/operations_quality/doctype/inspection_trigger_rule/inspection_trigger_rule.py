# Copyright (c) 2026, Renegade Code

import frappe
from frappe import _
from frappe.model.document import Document


class InspectionTriggerRule(Document):
	def validate(self):
		if self.action in ("Place Hold", "Both") and not self.hold_reason:
			frappe.throw(_("Action {0} requires a Hold Reason.").format(self.action))
		if self.sampling_mode == "Percent" and not (0 < (self.sampling_value or 0) <= 100):
			frappe.throw(_("Percent sampling requires a value between 0 and 100."))
		if self.sampling_mode == "Every Nth" and (self.sampling_value or 0) < 1:
			frappe.throw(_("Every Nth sampling requires a value of at least 1."))
