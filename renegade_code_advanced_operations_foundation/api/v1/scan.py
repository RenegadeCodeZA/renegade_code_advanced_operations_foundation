"""v1 endpoints: scan resolution (API_CONTRACT.md section 9.1)."""

import json

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import scan

OPERATOR_ROLES = ["Operations Operator", "Operations Supervisor", "Operations Manager"]


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES)
def resolve(raw, company=None, context=None, **kwargs):
	if isinstance(context, str):
		context = json.loads(context)
	return scan.resolve(raw, company=company, context=context)
