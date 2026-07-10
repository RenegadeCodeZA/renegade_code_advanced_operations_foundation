"""v1 endpoints: task engine (API_CONTRACT.md section 9.2)."""

import json

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import tasks

OPERATOR_ROLES = ["Operations Operator", "Operations Supervisor", "Operations Manager"]
SUPERVISOR_ROLES = ["Operations Supervisor", "Operations Manager"]


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="optional")
def claim_next(warehouse=None, task_type=None, zone=None, group_key=None, company=None, **kwargs):
	return tasks.claim_next(
		warehouse=warehouse, task_type=task_type, zone=zone, group_key=group_key, company=company
	)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="optional")
def claim(task, **kwargs):
	return tasks.claim(task)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="optional")
def start(task, **kwargs):
	return tasks.start(task)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def complete(task, completion=None, **kwargs):
	if isinstance(completion, str):
		completion = json.loads(completion)
	return tasks.complete(task, completion)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def report_exception(task, exception_code, note=None, **kwargs):
	return tasks.report_exception(task, exception_code, note)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="optional")
def release(task, **kwargs):
	return tasks.release(task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def cancel(task, reason=None, **kwargs):
	return tasks.cancel(task, reason)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def requeue_failed(task, **kwargs):
	return {"new_task": tasks.requeue_failed(task)}


@v1_endpoint(methods=["GET", "POST"], require_roles=OPERATOR_ROLES)
def get(task, **kwargs):
	return tasks.get(task)


@v1_endpoint(methods=["GET", "POST"], require_roles=OPERATOR_ROLES)
def my_queue(warehouse=None, limit=20, **kwargs):
	return tasks.my_queue(warehouse=warehouse, limit=limit)
