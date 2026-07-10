"""api.v1 endpoint kernel: envelope, structured errors, idempotency, auth.

Every public endpoint in foundation and depot is a thin wrapper:

	@v1_endpoint(methods=["POST"], require_roles=["Operations Operator"], idempotency="required")
	def confirm_pick(task, qty, idempotency_key=None, **_):
		return picking.confirm(task, qty)   # returns the `data` dict

The decorator produces the API_CONTRACT.md envelope for success AND failure,
maps exceptions to stable error codes (never a raw traceback), enforces roles,
and applies idempotency-key semantics (D-017). Frappe wraps our return value
under "message" — documented consumer-side unwrapping rule.
"""

import functools
import uuid

import frappe
from frappe import _

from renegade_code_advanced_operations_foundation.exceptions import (
	AuthRequiredError,
	OperationsError,
	PermissionDeniedError,
)
from renegade_code_advanced_operations_foundation.services import idempotency as idem

API_VERSION = "v1"


def v1_endpoint(methods=("POST",), require_roles=None, idempotency: str | None = None, allow_guest=False):
	"""Decorator factory for public v1 endpoints.

	idempotency: None (not idempotent-capable) | "optional" | "required".
	"""

	def decorator(fn):
		@frappe.whitelist(allow_guest=allow_guest, methods=list(methods))
		@functools.wraps(fn)
		def wrapper(*args, **kwargs):
			request_id = f"r-{uuid.uuid4().hex[:16]}"
			method_path = f"{fn.__module__}.{fn.__name__}"
			kwargs.pop("cmd", None)

			try:
				_check_auth(allow_guest)
				_check_roles(require_roles)

				key = kwargs.get("idempotency_key")
				if idempotency == "required" and not key:
					raise OperationsError(
						_("idempotency_key is required for this operation."),
						error_code="FOUNDATION_IDEMPOTENCY_KEY_REQUIRED",
						http_status_code=417,
					)

				if idempotency and key:
					stored = idem.begin(method_path, key, kwargs)
					if stored is not None:
						stored.setdefault("meta", {})["idempotency"] = "replay"
						stored["meta"]["request_id"] = request_id
						return stored

				data = fn(*args, **kwargs)
				envelope = _success(data, request_id, "fresh" if (idempotency and key) else None)

				if idempotency and key:
					idem.complete(method_path, key, envelope)
				return envelope

			except OperationsError as exc:
				return _fail(exc.error_code, str(exc), exc.details, exc.http_status_code, request_id)
			except frappe.PermissionError as exc:
				return _fail("FOUNDATION_PERMISSION_DENIED", str(exc) or _("Not permitted."), {}, 403, request_id)
			except frappe.DoesNotExistError as exc:
				return _fail("FOUNDATION_NOT_FOUND", str(exc) or _("Not found."), {}, 404, request_id)
			except frappe.ValidationError as exc:
				return _fail("FOUNDATION_VALIDATION_ERROR", str(exc), {}, 417, request_id)
			except Exception:
				frappe.db.rollback()
				frappe.log_error(title=f"API failure {method_path}"[:140])
				return _fail(
					"FOUNDATION_INTERNAL_ERROR",
					_("An unexpected error occurred. It has been logged."),
					{"request_id": request_id},
					500,
					request_id,
				)

		return wrapper

	return decorator


def _check_auth(allow_guest):
	if not allow_guest and frappe.session.user in (None, "", "Guest"):
		raise AuthRequiredError(_("Authentication required."))


def _check_roles(require_roles):
	if not require_roles:
		return
	user_roles = set(frappe.get_roles())
	if user_roles.isdisjoint(set(require_roles) | {"System Manager"}):
		raise PermissionDeniedError(
			_("Requires one of the roles: {0}").format(", ".join(require_roles)),
			details={"required_roles": list(require_roles)},
		)


def _success(data, request_id, idem_status):
	meta = {"request_id": request_id, "api_version": API_VERSION}
	if idem_status:
		meta["idempotency"] = idem_status
	return {"ok": True, "data": data, "meta": meta}


def _fail(code, message, details, http_status, request_id):
	# error envelope replaces the response body; effects of the failed attempt
	# must not persist (frappe would otherwise commit on POST since we return
	# instead of raising)
	if http_status >= 400 and code not in ("FOUNDATION_IDEMPOTENCY_IN_FLIGHT",):
		frappe.db.rollback()
	frappe.local.response["http_status_code"] = http_status
	return {
		"ok": False,
		"error": {"code": code, "message": message, "details": details or {}},
		"meta": {"request_id": request_id, "api_version": API_VERSION},
	}
