"""Internal event dispatcher (ARCHITECTURE.md section 7).

One funnel for significant lifecycle events:

	emit("foundation.task.completed", {...}, company=..., reference=("Operations Task", name))

Responsibilities:
1. Append to the Operations Event log (auditable; future webhook cursor).
2. Fan out in-process to subscribers registered via the
   ``renegade_ops_event_subscribers`` hook (fnmatch topic patterns). Subscriber
   errors are logged, never propagated — emission must not break the emitting
   transaction. Heavy subscribers must enqueue their own background work.
3. Mirror to socketio (after_commit, coalesced payloads — D-018) for realtime
   supervisor surfaces.
"""

from fnmatch import fnmatch

import frappe
from frappe.utils import now_datetime

SUBSCRIBERS_HOOK = "renegade_ops_event_subscribers"


def emit(
	topic: str,
	payload: dict | None = None,
	*,
	company: str | None = None,
	reference: tuple[str, str] | None = None,
	actor_employee: str | None = None,
	realtime: bool = True,
):
	"""Emit an operations event. Safe to call from doc events and services."""
	payload = payload or {}
	event_name = None

	# defaults are materialized by setup/install.py on install/migrate
	if frappe.db.get_single_value("Operations Settings", "enable_event_log"):
		doc = frappe.get_doc(
			{
				"doctype": "Operations Event",
				"topic": topic,
				"payload": frappe.as_json(payload),
				"company": company,
				"reference_doctype": reference[0] if reference else None,
				"reference_name": reference[1] if reference else None,
				"actor_user": frappe.session.user,
				"actor_employee": actor_employee,
				"occurred_at": now_datetime(),
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		event_name = doc.name

	_fan_out(topic, payload, company, reference)

	if realtime:
		frappe.publish_realtime(
			event=topic,
			message={
				"topic": topic,
				"event": event_name,
				"company": company,
				"reference": list(reference) if reference else None,
				"payload": payload,
			},
			after_commit=True,
		)

	return event_name


def _fan_out(topic, payload, company, reference):
	for pattern, handlers in _get_subscribers().items():
		if not fnmatch(topic, pattern):
			continue
		for handler_path in handlers:
			try:
				frappe.get_attr(handler_path)(
					topic=topic, payload=payload, company=company, reference=reference
				)
			except Exception:
				frappe.log_error(
					title=f"Ops event subscriber failed: {handler_path}"[:140],
					message=frappe.get_traceback()
					+ f"\n\ntopic={topic}\npayload={frappe.as_json(payload)}",
				)


def _get_subscribers() -> dict[str, list[str]]:
	hook_value = frappe.get_hooks(SUBSCRIBERS_HOOK) or {}
	entries = [hook_value] if isinstance(hook_value, dict) else hook_value
	merged: dict[str, list[str]] = {}
	for entry in entries:
		for pattern, handlers in (entry or {}).items():
			if isinstance(handlers, str):
				handlers = [handlers]
			merged.setdefault(pattern, []).extend(handlers)
	return merged


def purge_expired_events():
	"""Daily scheduled job: delete events past the retention window."""
	retention_days = frappe.db.get_single_value("Operations Settings", "event_retention_days") or 180
	frappe.db.delete(
		"Operations Event",
		{"creation": ("<", frappe.utils.add_days(now_datetime(), -int(retention_days)))},
	)
