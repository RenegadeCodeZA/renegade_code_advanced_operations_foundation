# Copyright (c) 2026, Renegade Code
# Standalone content rows (not a child table) so cross-HU queries stay indexed:
# "which HUs hold batch X", "all stock in location Y" (via HU join).
# Managed exclusively by services/handling_units.py.

import frappe
from frappe.model.document import Document


class HandlingUnitContent(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Handling Unit Content", ["item_code", "batch_no"])
	frappe.db.add_index("Handling Unit Content", ["handling_unit", "item_code", "batch_no", "serial_no"])
