"""Idempotency-key infrastructure (API_CONTRACT.md section 5, D-017).

Mechanics (one implicit transaction per request):
- First request INSERTs the key row (PK = digest of user/method/key) and runs
  the operation; the response snapshot commits atomically with the effects.
- A concurrent duplicate blocks on the uncommitted PK, then either hits
  duplicate-key (-> replay / in-flight handling) or proceeds (first rolled back).
- Business failure rolls back the row too: a retry re-executes. That is the
  intended semantic — only *successful* outcomes are replayed.
"""

import hashlib
import json

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from renegade_code_advanced_operations_foundation.exceptions import (
	IdempotencyInFlightError,
	IdempotencyMismatchError,
)
from renegade_code_advanced_operations_foundation.operations_foundation.doctype.api_idempotency_key.api_idempotency_key import (
	idempotency_docname,
)


def payload_hash(kwargs: dict) -> str:
	canonical = json.dumps(
		{k: v for k, v in kwargs.items() if k not in ("idempotency_key", "cmd")},
		sort_keys=True,
		default=str,
	)
	return hashlib.sha256(canonical.encode()).hexdigest()


def begin(method: str, idempotency_key: str, kwargs: dict) -> dict | None:
	"""Register the key. Returns a stored envelope on replay, else None (fresh)."""
	user = frappe.session.user
	req_hash = payload_hash(kwargs)
	docname = idempotency_docname(user, method, idempotency_key)

	savepoint = "ops_idem_begin"
	frappe.db.savepoint(savepoint)
	try:
		row = frappe.get_doc(
			{
				"doctype": "API Idempotency Key",
				"idempotency_key": idempotency_key,
				"user": user,
				"method": method,
				"payload_hash": req_hash,
				"status": "In Flight",
				"expires_at": add_to_date(now_datetime(), hours=_ttl_hours()),
			}
		)
		row.flags.ignore_permissions = True
		row.insert()
		return None
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point=savepoint)  # discard only the failed insert attempt
		frappe.clear_last_message()  # drop the "Duplicate Name" msgprint from the response
		existing = frappe.db.get_value(
			"API Idempotency Key",
			docname,
			["status", "payload_hash", "response_json", "expires_at"],
			as_dict=True,
			for_update=True,
		)
		if not existing:
			# row vanished between duplicate error and read (expiry purge) — treat as fresh
			return begin(method, idempotency_key, kwargs)
		if existing.expires_at and get_datetime(existing.expires_at) < now_datetime():
			frappe.db.delete("API Idempotency Key", {"name": docname})
			return begin(method, idempotency_key, kwargs)
		if existing.payload_hash != req_hash:
			raise IdempotencyMismatchError(
				"This idempotency key was already used with a different payload.",
				details={"idempotency_key": idempotency_key},
			)
		if existing.status == "In Flight":
			raise IdempotencyInFlightError(
				"A request with this idempotency key is still being processed. Retry shortly.",
				details={"idempotency_key": idempotency_key},
			)
		return json.loads(existing.response_json or "{}")


def complete(method: str, idempotency_key: str, envelope: dict, http_status: int = 200):
	"""Snapshot the successful outcome in the same transaction as the effects."""
	docname = idempotency_docname(frappe.session.user, method, idempotency_key)
	frappe.db.set_value(
		"API Idempotency Key",
		docname,
		{
			"status": "Completed",
			"response_json": json.dumps(envelope, default=str),
			"http_status": http_status,
		},
		update_modified=False,
	)


def _ttl_hours() -> int:
	return frappe.db.get_single_value("Operations Settings", "idempotency_ttl_hours") or 48


def purge_expired_keys():
	"""Daily scheduled job: remove expired idempotency keys."""
	frappe.db.delete("API Idempotency Key", {"expires_at": ("<", now_datetime())})
