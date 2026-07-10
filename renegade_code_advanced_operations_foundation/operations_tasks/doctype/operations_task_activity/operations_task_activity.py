# Copyright (c) 2026, Renegade Code
# Append-only performer/action trail (D-008). Inserted only by services/tasks.py.

import frappe
from frappe.model.document import Document


class OperationsTaskActivity(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Operations Task Activity", ["task", "creation"])
