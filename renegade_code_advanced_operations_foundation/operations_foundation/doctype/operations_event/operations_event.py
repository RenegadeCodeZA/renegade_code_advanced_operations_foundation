# Copyright (c) 2026, Renegade Code
# Append-only event log. Rows are inserted exclusively by
# services/events.py (emit) with ignore_permissions; users only read.

import frappe
from frappe.model.document import Document


class OperationsEvent(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Operations Event", ["reference_doctype", "reference_name"])
	frappe.db.add_index("Operations Event", ["topic", "creation"])
