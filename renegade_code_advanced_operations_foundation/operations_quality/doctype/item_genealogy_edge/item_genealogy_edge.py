# Copyright (c) 2026, Renegade Code
# Append-only transformation edges (D-009 #4). Custody trails live in
# Handling Unit Movement + Operations Task Activity; edges record
# transformations only (repack/kitting now; manufacture genealogy later).

import frappe
from frappe.model.document import Document


class ItemGenealogyEdge(Document):
	pass


def on_doctype_update():
	frappe.db.add_index("Item Genealogy Edge", ["parent_batch", "edge_type"])
	frappe.db.add_index("Item Genealogy Edge", ["child_batch", "edge_type"])
	frappe.db.add_index("Item Genealogy Edge", ["voucher_type", "voucher_no"])
