"""Series-based naming helpers (D-016).

All operational identifiers use frappe's ``make_autoname`` series (row-locked
per resolved prefix in tabSeries). Per-company counters are achieved by
embedding the company abbreviation in the prefix. ``append_number_if_name_exists``
is banned project-wide (unlocked, races under concurrent scan traffic).
"""

import frappe
from frappe.model.naming import make_autoname


def company_abbr(company: str) -> str:
	abbr = frappe.db.get_value("Company", company, "abbr") or ""
	return abbr.replace(" ", "").upper()


def make_company_series_name(prefix: str, company: str, digits: int = 8) -> str:
	"""e.g. make_company_series_name("HU", company) -> HU-RC-00000042"""
	return make_autoname(f"{prefix}-{company_abbr(company)}-.{'#' * digits}.")


def next_sscc(company: str) -> str:
	"""Generate an SSCC-18 for the company (GS1 prefix + extension digit config)."""
	profile = frappe.db.get_value(
		"Company Operations Profile",
		{"company": company},
		["gs1_company_prefix", "sscc_extension_digit"],
		as_dict=True,
	)
	if not profile or not profile.gs1_company_prefix:
		from renegade_code_advanced_operations_foundation.exceptions import throw_ops

		throw_ops(
			f"Company {company} has no GS1 company prefix configured (Company Operations Profile).",
			"FOUNDATION_GS1_PREFIX_MISSING",
			details={"company": company},
		)

	prefix = profile.gs1_company_prefix
	extension = profile.sscc_extension_digit or "0"
	serial_len = 16 - len(prefix)  # extension(1) + prefix + serial = 17, + check digit = 18
	counter = make_autoname(f"SSCC-{company_abbr(company)}-.{'#' * serial_len}.")
	serial = counter.rsplit("-", 1)[-1]
	body = f"{extension}{prefix}{serial}"
	return body + gs1_check_digit(body)


def gs1_check_digit(body: str) -> str:
	"""GS1 mod-10 check digit (rightmost digit weighted 3)."""
	total = 0
	for position, char in enumerate(reversed(body)):
		weight = 3 if position % 2 == 0 else 1
		total += int(char) * weight
	return str((10 - (total % 10)) % 10)
