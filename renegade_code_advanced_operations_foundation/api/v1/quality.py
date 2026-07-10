"""v1 endpoints: quality holds (API_CONTRACT.md section 9.6)."""

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import quality

SUPERVISOR_ROLES = ["Operations Supervisor", "Operations Manager"]
OPERATOR_ROLES = ["Operations Operator", "Operations Supervisor", "Operations Manager"]


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def place_hold(scope, company, reason, handling_unit=None, storage_location=None,
			   batch_no=None, item_code=None, warehouse=None, note=None, **kwargs):
	return quality.place_hold(
		scope=scope, company=company, reason=reason,
		handling_unit=handling_unit, storage_location=storage_location,
		batch_no=batch_no, item_code=item_code, warehouse=warehouse, note=note,
	)


@v1_endpoint(methods=["POST"], require_roles=SUPERVISOR_ROLES, idempotency="required")
def release_hold(hold, note=None, **kwargs):
	return quality.release_hold(hold, note=note)


@v1_endpoint(methods=["GET", "POST"], require_roles=OPERATOR_ROLES)
def list_active(company=None, handling_unit=None, storage_location=None, batch_no=None, limit=100, **kwargs):
	return {
		"holds": quality.active_holds(
			company=company, handling_unit=handling_unit,
			storage_location=storage_location, batch_no=batch_no, limit=limit,
		)
	}
