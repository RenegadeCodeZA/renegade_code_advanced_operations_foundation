"""v1 endpoints: handling units (API_CONTRACT.md section 9.3)."""

import json

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import handling_units as hu

OPERATOR_ROLES = ["Operations Operator", "Operations Supervisor", "Operations Manager"]
SUPERVISOR_ROLES = ["Operations Supervisor", "Operations Manager"]


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def create(hu_type, company, warehouse, storage_location=None, parent_handling_unit=None, **kwargs):
	return hu.create(
		hu_type=hu_type,
		company=company,
		warehouse=warehouse,
		storage_location=storage_location,
		parent_handling_unit=parent_handling_unit,
	)


@v1_endpoint(methods=["GET", "POST"], require_roles=OPERATOR_ROLES)
def get(handling_unit, **kwargs):
	return hu.get(handling_unit)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def move(handling_unit, to_location, task=None, **kwargs):
	return hu.move(handling_unit, to_location, task=task)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def nest(handling_unit, parent_handling_unit, task=None, **kwargs):
	return hu.nest(handling_unit, parent_handling_unit, task=task)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def unnest(handling_unit, to_location=None, task=None, **kwargs):
	return hu.unnest(handling_unit, to_location=to_location, task=task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def merge(source, target, task=None, **kwargs):
	return hu.merge(source, target, task=task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def split(source, lines, hu_type=None, to_location=None, task=None, **kwargs):
	if isinstance(lines, str):
		lines = json.loads(lines)
	return hu.split(source, lines, hu_type=hu_type, to_location=to_location, task=task)


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES, idempotency="required")
def close(handling_unit, task=None, **kwargs):
	return hu.close(handling_unit, task=task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def reopen(handling_unit, task=None, **kwargs):
	return hu.reopen(handling_unit, task=task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def add_content(handling_unit, item_code, qty, batch_no=None, serial_no=None, task=None, **kwargs):
	return hu.add_content(handling_unit, item_code, qty, batch_no=batch_no, serial_no=serial_no, task=task)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def remove_content(handling_unit, item_code, qty, batch_no=None, serial_no=None, task=None, **kwargs):
	return hu.remove_content(handling_unit, item_code, qty, batch_no=batch_no, serial_no=serial_no, task=task)
