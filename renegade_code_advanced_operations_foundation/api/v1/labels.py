"""v1 endpoints: label rendering (API_CONTRACT.md section 9.5)."""

import json

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint
from renegade_code_advanced_operations_foundation.services import labels

OPERATOR_ROLES = ["Operations Operator", "Operations Supervisor", "Operations Manager"]


@v1_endpoint(methods=["POST"], require_roles=OPERATOR_ROLES)
def render(template=None, label_type=None, context=None, fmt="html", **kwargs):
	"""Render by explicit template, or by the default template for label_type."""
	if isinstance(context, str):
		context = json.loads(context)
	if not template and label_type:
		template = labels.default_template_for(label_type)
	return labels.render(template, context, fmt=fmt)
