"""Task engine services: creation, release, ATOMIC claim, execution, exceptions.

Concurrency contract: claiming is a single conditional UPDATE — exactly one
claimer wins a Ready task; losers get FOUNDATION_TASK_ALREADY_CLAIMED. Devices
then start/complete/except against their claim; stale devices get 409s.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from renegade_code_advanced_operations_foundation.exceptions import (
	ConflictError,
	NotFoundError,
	PermissionDeniedError,
	throw_ops,
)
from renegade_code_advanced_operations_foundation.services import events
from renegade_code_advanced_operations_foundation.services.performers import current_employee

TERMINAL_STATES = {"Completed", "Cancelled"}


# ---------------------------------------------------------------- creation

def create_task(
	*,
	task_type: str,
	company: str,
	warehouse: str,
	auto_ready: bool = True,
	priority: int | None = None,
	assigned_to: str | None = None,
	source: tuple[str, str] | None = None,
	reference: tuple[str, str] | None = None,
	group_key: str | None = None,
	sequence: int = 0,
	zone: str | None = None,
	due_at=None,
	instructions: str | None = None,
	**payload,
) -> str:
	type_row = _get_task_type(task_type)
	doc = frappe.get_doc(
		{
			"doctype": "Operations Task",
			"task_type": task_type,
			"state": "Open",
			"priority": priority if priority is not None else type_row.default_priority,
			"company": company,
			"warehouse": warehouse,
			"zone": zone,
			"group_key": group_key,
			"sequence": sequence,
			"assigned_to": assigned_to,
			"due_at": due_at,
			"instructions": instructions,
			"source_doctype": source[0] if source else None,
			"source_name": source[1] if source else None,
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
			**{k: v for k, v in payload.items() if k in TASK_PAYLOAD_FIELDS},
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	_log(doc.name, "Created", data={"task_type": task_type, "source": list(source) if source else None})
	if assigned_to:
		_log(doc.name, "Assigned", data={"assigned_to": assigned_to})
	if auto_ready:
		_to_ready(doc.name)
	events.emit(
		"foundation.task.created",
		{"task": doc.name, "task_type": task_type, "warehouse": warehouse,
		 "group_key": group_key, "priority": doc.priority},
		company=company,
		reference=("Operations Task", doc.name),
	)
	return doc.name


TASK_PAYLOAD_FIELDS = {
	"item_code", "qty", "uom", "batch_no", "serial_no",
	"handling_unit", "target_handling_unit",
	"from_location", "to_location", "suggested_to_location",
}


def release_to_queue(task: str) -> dict:
	"""Open -> Ready (used when tasks are created staged, e.g. wave planning)."""
	_to_ready(task)
	return {"task": task, "state": "Ready"}


def _to_ready(task: str):
	updated = _conditional_update(task, {"state": "Open"}, {"state": "Ready"})
	if updated:
		_log(task, "Ready")


# ---------------------------------------------------------------- claiming

def claim(task: str) -> dict:
	"""Claim a specific task atomically."""
	employee = current_employee(required=True)
	row = _get_task(task)
	_check_claim_eligibility(row, employee)
	won = _conditional_update(
		task,
		{"state": "Ready", "claimed_by": ("in", ("", None))},
		{"state": "Claimed", "claimed_by": employee, "claimed_at": now_datetime()},
	)
	if not won:
		# note: under REPEATABLE READ this may show the pre-race snapshot
		current = frappe.db.get_value("Operations Task", task, ["state", "claimed_by"], as_dict=True)
		raise ConflictError(
			_("Task {0} was claimed by someone else.").format(task),
			error_code="FOUNDATION_TASK_ALREADY_CLAIMED",
			details={"task": task, "state": current.state, "claimed_by": current.claimed_by},
		)
	_log(task, "Claimed", employee=employee)
	events.emit(
		"foundation.task.claimed",
		{"task": task, "task_type": row.task_type, "employee": employee, "warehouse": row.warehouse},
		company=row.company,
		reference=("Operations Task", task),
		actor_employee=employee,
	)
	return get(task)


def claim_next(
	*,
	warehouse: str | None = None,
	task_type: str | None = None,
	zone: str | None = None,
	group_key: str | None = None,
	company: str | None = None,
) -> dict:
	"""Claim the next eligible Ready task (priority, sequence, age order)."""
	employee = current_employee(required=True)
	_check_claim_limit(employee)

	filters = {"state": "Ready"}
	if warehouse:
		filters["warehouse"] = warehouse
	if task_type:
		filters["task_type"] = task_type
	if zone:
		filters["zone"] = zone
	if group_key:
		filters["group_key"] = group_key
	if company:
		filters["company"] = company

	user_roles = set(frappe.get_roles())
	candidates = frappe.get_all(
		"Operations Task",
		filters=filters,
		or_filters=[{"assigned_to": ("in", ("", None))}, {"assigned_to": employee}],
		fields=["name", "task_type", "assigned_to"],
		order_by="priority asc, sequence asc, creation asc",
		limit=25,
	)
	type_cache = {}
	for candidate in candidates:
		type_row = type_cache.setdefault(candidate.task_type, _get_task_type(candidate.task_type))
		if type_row.required_role and type_row.required_role not in user_roles and "System Manager" not in user_roles:
			continue
		won = _conditional_update(
			candidate.name,
			{"state": "Ready", "claimed_by": ("in", ("", None))},
			{"state": "Claimed", "claimed_by": employee, "claimed_at": now_datetime()},
		)
		if won:
			_log(candidate.name, "Claimed", employee=employee)
			row = _get_task(candidate.name)
			events.emit(
				"foundation.task.claimed",
				{"task": candidate.name, "task_type": row.task_type, "employee": employee,
				 "warehouse": row.warehouse},
				company=row.company,
				reference=("Operations Task", candidate.name),
				actor_employee=employee,
			)
			return get(candidate.name)
	raise NotFoundError(
		_("No eligible task is available in this queue."),
		error_code="FOUNDATION_TASK_QUEUE_EMPTY",
		details={"filters": filters},
	)


def _check_claim_eligibility(row, employee):
	if row.state != "Ready":
		raise ConflictError(
			_("Task {0} is {1}, not Ready.").format(row.name, row.state),
			error_code="FOUNDATION_TASK_NOT_READY",
			details={"task": row.name, "state": row.state},
		)
	if row.assigned_to and row.assigned_to != employee:
		raise PermissionDeniedError(
			_("Task {0} is assigned to another employee.").format(row.name),
			details={"task": row.name},
		)
	type_row = _get_task_type(row.task_type)
	roles = set(frappe.get_roles())
	if type_row.required_role and type_row.required_role not in roles and "System Manager" not in roles:
		raise PermissionDeniedError(
			_("Task type {0} requires role {1}.").format(row.task_type, type_row.required_role),
			details={"required_role": type_row.required_role},
		)
	_check_claim_limit(employee)


def _check_claim_limit(employee):
	limit = frappe.db.get_single_value("Operations Settings", "task_claim_limit") or 0
	if limit:
		held = frappe.db.count(
			"Operations Task", {"claimed_by": employee, "state": ("in", ("Claimed", "In Progress"))}
		)
		if held >= limit:
			raise ConflictError(
				_("You already hold {0} claimed tasks (limit {1}). Complete or release one first.").format(
					held, limit
				),
				error_code="FOUNDATION_TASK_CLAIM_LIMIT",
				details={"held": held, "limit": limit},
			)


# ---------------------------------------------------------------- execution

def start(task: str) -> dict:
	employee = current_employee(required=True)
	_assert_claim_owner(task, employee)
	won = _conditional_update(
		task, {"state": "Claimed", "claimed_by": employee},
		{"state": "In Progress", "started_at": now_datetime()},
	)
	if not won:
		_raise_stale(task)
	_log(task, "Started", employee=employee)
	return {"task": task, "state": "In Progress"}


def complete(task: str, completion: dict | None = None) -> dict:
	employee = current_employee(required=True)
	_assert_claim_owner(task, employee)
	row = _get_task(task)
	won = _conditional_update(
		task,
		{"state": ("in", ("Claimed", "In Progress")), "claimed_by": employee},
		{
			"state": "Completed",
			"completed_at": now_datetime(),
			"completion_payload": frappe.as_json(completion or {}),
		},
	)
	if not won:
		_raise_stale(task)
	_log(task, "Completed", employee=employee, data=completion)
	_run_sync_back(row, "Completed", completion)
	events.emit(
		"foundation.task.completed",
		{"task": task, "task_type": row.task_type, "employee": employee,
		 "warehouse": row.warehouse, "group_key": row.group_key},
		company=row.company,
		reference=("Operations Task", task),
		actor_employee=employee,
	)
	return {"task": task, "state": "Completed"}


def report_exception(task: str, exception_code: str, note: str | None = None) -> dict:
	employee = current_employee(required=True)
	_assert_claim_owner(task, employee)
	row = _get_task(task)
	won = _conditional_update(
		task,
		{"state": ("in", ("Claimed", "In Progress")), "claimed_by": employee},
		{"state": "Failed", "exception_code": exception_code, "exception_note": note or ""},
	)
	if not won:
		_raise_stale(task)
	_log(task, "Exception", employee=employee, data={"exception_code": exception_code, "note": note})
	_run_sync_back(row, "Failed", {"exception_code": exception_code, "note": note})
	events.emit(
		"foundation.task.exception",
		{"task": task, "task_type": row.task_type, "exception_code": exception_code,
		 "employee": employee, "warehouse": row.warehouse},
		company=row.company,
		reference=("Operations Task", task),
		actor_employee=employee,
	)
	return {"task": task, "state": "Failed", "exception_code": exception_code}


def release(task: str) -> dict:
	"""Give a claimed task back to the queue (device handoff / logout)."""
	employee = current_employee(required=True)
	won = _conditional_update(
		task,
		{"state": ("in", ("Claimed", "In Progress")), "claimed_by": employee},
		{"state": "Ready", "claimed_by": None, "claimed_at": None, "started_at": None},
	)
	if not won:
		_raise_stale(task)
	_log(task, "Released", employee=employee)
	return {"task": task, "state": "Ready"}


def cancel(task: str, reason: str | None = None) -> dict:
	"""Supervisor cancel — allowed from any non-terminal state."""
	row = _get_task(task)
	if row.state in TERMINAL_STATES:
		raise ConflictError(
			_("Task {0} is already {1}.").format(task, row.state),
			error_code="FOUNDATION_TASK_TERMINAL",
		)
	won = _conditional_update(
		task, {"state": ("in", ("Open", "Ready", "Claimed", "In Progress", "Failed"))},
		{"state": "Cancelled", "exception_note": reason or row.exception_note},
	)
	if not won:
		_raise_stale(task)
	_log(task, "Cancelled", data={"reason": reason})
	_run_sync_back(row, "Cancelled", {"reason": reason})
	events.emit(
		"foundation.task.cancelled",
		{"task": task, "task_type": row.task_type, "reason": reason, "warehouse": row.warehouse},
		company=row.company,
		reference=("Operations Task", task),
	)
	return {"task": task, "state": "Cancelled"}


def requeue_failed(task: str) -> str:
	"""Supervisor resolution: clone a Failed task back into the queue."""
	row = _get_task(task)
	if row.state != "Failed":
		raise ConflictError(
			_("Task {0} is {1}; only Failed tasks can be requeued.").format(task, row.state),
			error_code="FOUNDATION_TASK_NOT_FAILED",
		)
	new_task = create_task(
		task_type=row.task_type,
		company=row.company,
		warehouse=row.warehouse,
		priority=row.priority,
		source=(row.source_doctype, row.source_name) if row.source_doctype else None,
		reference=(row.reference_doctype, row.reference_name) if row.reference_doctype else None,
		group_key=row.group_key,
		sequence=row.sequence,
		zone=row.zone,
		instructions=row.instructions,
		item_code=row.item_code, qty=row.qty, uom=row.uom,
		batch_no=row.batch_no, serial_no=row.serial_no,
		handling_unit=row.handling_unit, target_handling_unit=row.target_handling_unit,
		from_location=row.from_location, to_location=row.to_location,
	)
	cancel(task, reason=f"Requeued as {new_task}")
	_log(new_task, "Requeued", data={"from_task": task})
	return new_task


# ---------------------------------------------------------------- queries

def get(task: str) -> dict:
	row = _get_task(task)
	type_row = _get_task_type(row.task_type)
	return {
		"task": row.name,
		"task_type": row.task_type,
		"category": type_row.category,
		"state": row.state,
		"priority": row.priority,
		"company": row.company,
		"warehouse": row.warehouse,
		"zone": row.zone,
		"group_key": row.group_key,
		"sequence": row.sequence,
		"assigned_to": row.assigned_to,
		"claimed_by": row.claimed_by,
		"item_code": row.item_code,
		"qty": row.qty,
		"uom": row.uom,
		"batch_no": row.batch_no,
		"serial_no": row.serial_no,
		"handling_unit": row.handling_unit,
		"target_handling_unit": row.target_handling_unit,
		"from_location": _location_brief(row.from_location),
		"to_location": _location_brief(row.to_location),
		"suggested_to_location": _location_brief(row.suggested_to_location),
		"instructions": row.instructions,
		"execution_route": type_row.execution_route,
		"requires_handling_unit": type_row.requires_handling_unit,
		"requires_location_confirm": type_row.requires_location_confirm,
	}


def my_queue(*, warehouse: str | None = None, limit: int = 20) -> dict:
	employee = current_employee(required=True)
	filters = {"claimed_by": employee, "state": ("in", ("Claimed", "In Progress"))}
	if warehouse:
		filters["warehouse"] = warehouse
	mine = frappe.get_all(
		"Operations Task",
		filters=filters,
		fields=["name", "task_type", "state", "priority", "sequence", "group_key",
				"item_code", "qty", "handling_unit", "from_location", "to_location"],
		order_by="priority asc, sequence asc",
		limit=int(limit),
	)
	return {"employee": employee, "tasks": mine}


def _location_brief(location):
	if not location:
		return None
	return frappe.db.get_value(
		"Storage Location", location, ["name", "location_code", "barcode"], as_dict=True
	)


# ---------------------------------------------------------------- internals

def _get_task(task):
	row = frappe.db.get_value(
		"Operations Task", task,
		["name", "task_type", "state", "priority", "company", "warehouse", "zone",
		 "group_key", "sequence", "assigned_to", "claimed_by", "item_code", "qty", "uom",
		 "batch_no", "serial_no", "handling_unit", "target_handling_unit",
		 "from_location", "to_location", "suggested_to_location", "instructions",
		 "source_doctype", "source_name", "reference_doctype", "reference_name",
		 "exception_note"],
		as_dict=True,
	)
	if not row:
		raise NotFoundError(
			_("Task {0} does not exist.").format(task),
			error_code="FOUNDATION_TASK_NOT_FOUND",
		)
	return row


def _get_task_type(name):
	row = frappe.db.get_value(
		"Operations Task Type", name,
		["name", "category", "claim_mode", "default_priority", "required_role",
		 "allow_interleave", "sla_minutes", "execution_route", "sync_back_handler",
		 "requires_handling_unit", "requires_location_confirm"],
		as_dict=True, cache=True,
	)
	if not row:
		raise NotFoundError(
			_("Task type {0} does not exist.").format(name),
			error_code="FOUNDATION_TASK_TYPE_NOT_FOUND",
		)
	return row


def _conditional_update(task: str, conditions: dict, updates: dict) -> bool:
	"""Single conditional UPDATE — the atomic transition primitive."""
	condition_sql = ["name = %(name)s"]
	params = {"name": task}
	for i, (field, value) in enumerate(conditions.items()):
		key = f"c{i}"
		if isinstance(value, tuple) and value[0] == "in":
			non_null = [v for v in value[1] if v is not None]
			clause = f"`{field}` IN ({', '.join(f'%({key}_{j})s' for j in range(len(non_null)))})"
			for j, v in enumerate(non_null):
				params[f"{key}_{j}"] = v
			if None in value[1]:
				clause = f"({clause} OR `{field}` IS NULL)"
			condition_sql.append(clause)
		else:
			condition_sql.append(f"`{field}` = %({key})s")
			params[key] = value
	set_sql = []
	for i, (field, value) in enumerate(updates.items()):
		key = f"u{i}"
		set_sql.append(f"`{field}` = %({key})s")
		params[key] = value
	set_sql.append("modified = NOW(6)")

	# MariaDB >= 11.6 ships innodb_snapshot_isolation=ON: if another transaction
	# changed the row after our snapshot, the UPDATE aborts with error 1020
	# (mapped to QueryDeadlockError) and MariaDB implicitly rolls back the WHOLE
	# transaction (savepoints included), exactly like a deadlock. For a
	# compare-and-set that simply means: we lost the race. Subsequent reads run
	# in a fresh transaction with a fresh snapshot.
	try:
		frappe.db.sql(
			f"UPDATE `tabOperations Task` SET {', '.join(set_sql)} WHERE {' AND '.join(condition_sql)}",
			params,
		)
	except frappe.QueryDeadlockError:
		return False
	return bool(frappe.db.sql("SELECT ROW_COUNT()")[0][0])


def _assert_claim_owner(task, employee):
	claimed_by = frappe.db.get_value("Operations Task", task, "claimed_by")
	if claimed_by != employee:
		raise ConflictError(
			_("Task {0} is not claimed by you.").format(task),
			error_code="FOUNDATION_TASK_NOT_YOURS",
			details={"task": task, "claimed_by": claimed_by},
		)


def _log(task, action, *, employee=None, data=None):
	row = frappe.get_doc(
		{
			"doctype": "Operations Task Activity",
			"task": task,
			"action": action,
			"employee": employee,
			"occurred_at": now_datetime(),
			"data": frappe.as_json(data) if data else None,
		}
	)
	row.flags.ignore_permissions = True
	row.insert()


def _run_sync_back(row, outcome, payload):
	handler = _get_task_type(row.task_type).sync_back_handler
	if not handler:
		return
	try:
		frappe.get_attr(handler)(task=dict(row), outcome=outcome, payload=payload or {})
	except Exception:
		frappe.log_error(
			title=f"Task sync-back failed: {row.name}"[:140],
			message=frappe.get_traceback(),
		)
