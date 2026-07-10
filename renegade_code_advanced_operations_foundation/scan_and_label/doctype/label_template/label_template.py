# Copyright (c) 2026, Renegade Code

import frappe
from frappe.model.document import Document


class LabelTemplate(Document):
	def validate(self):
		if self.is_default_for_type:
			frappe.db.set_value(
				"Label Template",
				{"label_type": self.label_type, "is_default_for_type": 1, "name": ("!=", self.name)},
				"is_default_for_type",
				0,
				update_modified=False,
			)
