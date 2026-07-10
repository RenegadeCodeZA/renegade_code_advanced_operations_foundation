# Copyright (c) 2026, Renegade Code

import frappe
from frappe import _
from frappe.model.document import Document


class OperationsConfigValue(Document):
	def validate(self):
		self._normalize_scope()
		self._validate_key_registered()
		self._validate_unique_scope()

	def _normalize_scope(self):
		if self.scope == "Site":
			self.company = None
			self.warehouse = None
		elif self.scope == "Company":
			self.warehouse = None
		elif self.scope == "Warehouse" and self.warehouse:
			warehouse_company = frappe.db.get_value("Warehouse", self.warehouse, "company")
			if self.company and self.company != warehouse_company:
				frappe.throw(
					_("Warehouse {0} belongs to {1}, not {2}.").format(
						self.warehouse, warehouse_company, self.company
					)
				)
			self.company = warehouse_company

	def _validate_key_registered(self):
		from renegade_code_advanced_operations_foundation.services.config import get_registered_keys

		registry = get_registered_keys()
		if self.config_key not in registry:
			frappe.throw(
				_("Unknown config key {0}. Registered keys: {1}").format(
					self.config_key, ", ".join(sorted(registry)) or _("none")
				)
			)

	def _validate_unique_scope(self):
		existing = frappe.db.get_value(
			"Operations Config Value",
			{
				"config_key": self.config_key,
				"scope": self.scope,
				"company": self.company or "",
				"warehouse": self.warehouse or "",
				"name": ("!=", self.name),
			},
			"name",
		)
		if existing:
			frappe.throw(
				_("A value for {0} at this scope already exists: {1}").format(self.config_key, existing)
			)

	def on_update(self):
		self._clear_config_cache()

	def on_trash(self):
		self._clear_config_cache()

	def _clear_config_cache(self):
		from renegade_code_advanced_operations_foundation.services.config import clear_config_cache

		clear_config_cache(self.config_key)
