"""Scoped configuration framework (ARCHITECTURE.md section 8).

Keys are registered in code via the ``renegade_ops_config_keys`` hook:

	renegade_ops_config_keys = {
		"depot.putaway_strategy": {
			"type": "str",
			"default": "capacity_based",
			"description": "Putaway strategy registry name",
		},
	}

Values are data (Operations Config Value rows) resolved most-specific-first:
Warehouse -> Company -> Site -> registered default.
"""

import json

import frappe

from renegade_code_advanced_operations_foundation.exceptions import throw_ops

CONFIG_KEYS_HOOK = "renegade_ops_config_keys"
STRATEGIES_HOOK = "renegade_ops_strategies"
_CACHE_PREFIX = "renegade_ops_config"


def get_registered_keys() -> dict:
	"""Merged config-key registry from all installed apps."""
	registry = {}
	hook_value = frappe.get_hooks(CONFIG_KEYS_HOOK) or {}
	# dict hooks merge across apps; guard for list-of-dicts form as well
	if isinstance(hook_value, dict):
		items = [hook_value]
	else:
		items = hook_value
	for entry in items:
		for key, spec in (entry or {}).items():
			# frappe.get_hooks wraps scalar dict-values in lists — at every level
			if isinstance(spec, list):
				spec = spec[0] if spec else {}
			registry[key] = {
				k: (v[0] if isinstance(v, list) and len(v) == 1 else v) for k, v in (spec or {}).items()
			}
	return registry


def get_config(key: str, company: str | None = None, warehouse: str | None = None):
	"""Resolve a config value: Warehouse -> Company -> Site -> coded default."""
	registry = get_registered_keys()
	if key not in registry:
		throw_ops(
			f"Config key {key} is not registered by any installed app.",
			"FOUNDATION_CONFIG_KEY_UNKNOWN",
			details={"key": key},
		)

	if warehouse and not company:
		company = frappe.db.get_value("Warehouse", warehouse, "company")

	cache_key = f"{_CACHE_PREFIX}::{key}::{company or ''}::{warehouse or ''}"
	cached = frappe.cache.get_value(cache_key)
	if cached is not None:
		return json.loads(cached)["v"]

	value = _resolve(key, company, warehouse, registry[key])
	frappe.cache.set_value(cache_key, json.dumps({"v": value}), expires_in_sec=300)
	return value


def _resolve(key, company, warehouse, spec):
	rows = frappe.get_all(
		"Operations Config Value",
		filters={"config_key": key},
		fields=["scope", "company", "warehouse", "value"],
	)
	by_scope = {}
	for row in rows:
		by_scope.setdefault(row.scope, []).append(row)

	if warehouse:
		for row in by_scope.get("Warehouse", []):
			if row.warehouse == warehouse:
				return _parse(row.value)
	if company:
		for row in by_scope.get("Company", []):
			if row.company == company:
				return _parse(row.value)
	for row in by_scope.get("Site", []):
		return _parse(row.value)
	return (spec or {}).get("default")


def _parse(raw):
	if raw is None or raw == "":
		return None
	try:
		return json.loads(raw)
	except (TypeError, ValueError):
		return raw


def clear_config_cache(key: str | None = None):
	"""Invalidate cached resolutions (all scopes) for a key, or everything."""
	frappe.cache.delete_keys(f"{_CACHE_PREFIX}::{key or ''}")


def set_config(key: str, value, *, scope: str = "Site", company: str | None = None, warehouse: str | None = None):
	"""Create or update a scoped config value (service/API path)."""
	# mirror the doctype's scope normalization so lookups match stored rows
	if scope == "Warehouse" and warehouse and not company:
		company = frappe.db.get_value("Warehouse", warehouse, "company")
	filters = {
		"config_key": key,
		"scope": scope,
		"company": company or "",
		"warehouse": warehouse or "",
	}
	existing = frappe.db.get_value("Operations Config Value", filters, "name")
	payload = json.dumps(value)
	if existing:
		doc = frappe.get_doc("Operations Config Value", existing)
		doc.value = payload
		doc.save()
	else:
		doc = frappe.get_doc(
			{
				"doctype": "Operations Config Value",
				"config_key": key,
				"scope": scope,
				"company": company,
				"warehouse": warehouse,
				"value": payload,
			}
		)
		doc.insert()
	return doc.name


def get_strategy(domain: str, name: str):
	"""Resolve a registered strategy callable from the strategy registry hook.

	Apps register:  renegade_ops_strategies = {"putaway": {"capacity_based": "app.module.fn"}}
	"""
	hook_value = frappe.get_hooks(STRATEGIES_HOOK) or {}
	entries = [hook_value] if isinstance(hook_value, dict) else hook_value
	for entry in entries:
		domain_map = (entry or {}).get(domain)
		if not domain_map:
			continue
		if isinstance(domain_map, list):
			domain_map = domain_map[0]
		path = domain_map.get(name)
		if isinstance(path, list):
			path = path[0]
		if path:
			return frappe.get_attr(path)
	throw_ops(
		f"No strategy named {name} registered for domain {domain}.",
		"FOUNDATION_STRATEGY_UNKNOWN",
		details={"domain": domain, "strategy": name},
	)


def list_strategies(domain: str) -> list[str]:
	hook_value = frappe.get_hooks(STRATEGIES_HOOK) or {}
	entries = [hook_value] if isinstance(hook_value, dict) else hook_value
	names = set()
	for entry in entries:
		domain_map = (entry or {}).get(domain) or {}
		if isinstance(domain_map, list):
			domain_map = domain_map[0]
		names.update(domain_map.keys())
	return sorted(names)
