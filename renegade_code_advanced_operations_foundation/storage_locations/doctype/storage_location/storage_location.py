# Copyright (c) 2026, Renegade Code
# Physical storage location (zone/aisle/rack/level/position) beneath an
# ERPNext Warehouse. NEVER called "Bin" — ERPNext's Bin is an item-warehouse
# balance record, not a place (see docs/ARCHITECTURE.md section 4).

import frappe
from frappe import _
from frappe.utils.nestedset import NestedSet

from renegade_code_advanced_operations_foundation.services import events


class StorageLocation(NestedSet):
	nsm_parent_field = "parent_storage_location"

	def validate(self):
		self._validate_warehouse()
		self._validate_parent()
		self._validate_unique_code()
		if not self.barcode:
			self.barcode = self.name
		self._status_changed = (
			not self.is_new() and self.has_value_changed("status")
		)

	def _validate_warehouse(self):
		warehouse = frappe.db.get_value(
			"Warehouse", self.warehouse, ["is_group", "company", "disabled"], as_dict=True
		)
		if not warehouse:
			frappe.throw(_("Warehouse {0} does not exist.").format(self.warehouse))
		if warehouse.is_group:
			frappe.throw(
				_("Storage locations must belong to a leaf warehouse; {0} is a group.").format(
					self.warehouse
				)
			)
		self.company = warehouse.company

	def _validate_parent(self):
		if not self.parent_storage_location:
			return
		parent = frappe.db.get_value(
			"Storage Location",
			self.parent_storage_location,
			["warehouse", "is_group"],
			as_dict=True,
		)
		if not parent:
			frappe.throw(_("Parent storage location {0} does not exist.").format(self.parent_storage_location))
		if parent.warehouse != self.warehouse:
			frappe.throw(
				_("Parent location belongs to warehouse {0}; this location belongs to {1}. "
				  "A location tree may not span warehouses.").format(parent.warehouse, self.warehouse)
			)
		if not parent.is_group:
			frappe.throw(_("Parent storage location {0} must be a group.").format(self.parent_storage_location))

	def _validate_unique_code(self):
		duplicate = frappe.db.get_value(
			"Storage Location",
			{
				"location_code": self.location_code,
				"warehouse": self.warehouse,
				"name": ("!=", self.name),
			},
			"name",
		)
		if duplicate:
			frappe.throw(
				_("Location code {0} already exists in warehouse {1} ({2}).").format(
					self.location_code, self.warehouse, duplicate
				)
			)

	def on_update(self):
		super().on_update()
		if getattr(self, "_status_changed", False):
			events.emit(
				"foundation.location.status_changed",
				{"location": self.name, "location_code": self.location_code, "status": self.status},
				company=self.company,
				reference=("Storage Location", self.name),
			)

	def on_trash(self, allow_root_deletion: bool = False):
		if frappe.db.exists("DocType", "Handling Unit") and frappe.db.exists(
			"Handling Unit", {"storage_location": self.name}
		):
			frappe.throw(
				_("Storage location {0} still holds handling units and cannot be deleted.").format(
					self.location_code
				)
			)
		super().on_trash(allow_root_deletion=True)


def on_doctype_update():
	frappe.db.add_index("Storage Location", ["warehouse", "location_code"])
	frappe.db.add_index("Storage Location", ["warehouse", "pick_sequence"])
