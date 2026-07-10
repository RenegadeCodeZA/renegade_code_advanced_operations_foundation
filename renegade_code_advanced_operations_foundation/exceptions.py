"""Structured exception hierarchy for the Advanced Operations apps.

Every error that can cross the API boundary carries a stable ``error_code``
(SCREAMING_SNAKE_CASE, see docs/API_CONTRACT.md section 4) and an HTTP status.
The api.v1 kernel converts these into the standard error envelope; raw
tracebacks never reach API clients.
"""

import frappe
from frappe import _


class OperationsError(frappe.ValidationError):
	"""Base class for all foundation/depot domain errors."""

	http_status_code = 417
	error_code = "FOUNDATION_VALIDATION_ERROR"

	def __init__(self, message=None, *, error_code=None, details=None, http_status_code=None):
		self.details = details or {}
		if error_code:
			self.error_code = error_code
		if http_status_code:
			self.http_status_code = http_status_code
		super().__init__(message or self.error_code)


class AuthRequiredError(OperationsError):
	http_status_code = 401
	error_code = "FOUNDATION_AUTH_REQUIRED"


class PermissionDeniedError(OperationsError):
	http_status_code = 403
	error_code = "FOUNDATION_PERMISSION_DENIED"


class NotFoundError(OperationsError):
	http_status_code = 404
	error_code = "FOUNDATION_NOT_FOUND"


class ConflictError(OperationsError):
	http_status_code = 409
	error_code = "FOUNDATION_CONFLICT"


class IdempotencyInFlightError(OperationsError):
	http_status_code = 409
	error_code = "FOUNDATION_IDEMPOTENCY_IN_FLIGHT"


class IdempotencyMismatchError(OperationsError):
	http_status_code = 422
	error_code = "FOUNDATION_IDEMPOTENCY_MISMATCH"


class ScanUnresolvedError(OperationsError):
	http_status_code = 404
	error_code = "FOUNDATION_SCAN_UNRESOLVED"


def throw_ops(message, error_code, *, details=None, http_status_code=417, exc=OperationsError):
	"""Raise a structured operations error (service-layer convenience)."""
	raise exc(
		_(message),
		error_code=error_code,
		details=details,
		http_status_code=http_status_code,
	)
