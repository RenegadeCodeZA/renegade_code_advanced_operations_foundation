"""Employee performer resolution (D-008).

Tasks and movements reference Employee (ERPNext core doctype — no HRMS hard
dependency). Shift-awareness / attendance gating are future QUERY-TIME filters
added here without schema changes.
"""

import frappe
from frappe import _

from renegade_code_advanced_operations_foundation.exceptions import throw_ops


def current_employee(*, required: bool = False) -> str | None:
	"""Active Employee linked to the session user (user_id)."""
	user = frappe.session.user
	if user in ("Administrator", "Guest", None, ""):
		if required and user != "Administrator":
			_throw_no_employee(user)
		return None
	employee = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "name")
	if not employee and required:
		_throw_no_employee(user)
	return employee


def _throw_no_employee(user):
	throw_ops(
		f"No active Employee record is linked to user {user}.",
		"FOUNDATION_NO_EMPLOYEE_FOR_USER",
		details={"user": user},
		http_status_code=403,
	)
