# Copyright (c) 2026, Renegade Code
# Append-only movement audit. Inserted exclusively by services/handling_units.py.

import frappe
from frappe.model.document import Document


class HandlingUnitMovement(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Handling Unit Movement", ["handling_unit", "creation"])
