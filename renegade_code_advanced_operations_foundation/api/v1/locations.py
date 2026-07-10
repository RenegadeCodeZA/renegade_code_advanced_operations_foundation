"""v1 endpoints: storage locations (API_CONTRACT.md section 9.4)."""

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import locations


@v1_endpoint(methods=["GET", "POST"], require_roles=["Operations Operator", "Operations Supervisor", "Operations Manager"])
def lookup_by_barcode(barcode: str, company: str | None = None, **kwargs):
	return locations.get_by_barcode(barcode, company=company)


@v1_endpoint(methods=["GET", "POST"], require_roles=["Operations Operator", "Operations Supervisor", "Operations Manager"])
def contents(location: str, **kwargs):
	return locations.get_contents(location)


@v1_endpoint(methods=["POST"], require_roles=["Operations Supervisor", "Operations Manager"], idempotency="optional")
def set_status(location: str, status: str, reason: str | None = None, **kwargs):
	return locations.set_status(location, status, reason=reason)
