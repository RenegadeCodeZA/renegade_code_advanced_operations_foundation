"""System-level v1 endpoints: connectivity smoke tests and envelope proof."""

import frappe
from frappe.utils import now_datetime

from renegade_code_advanced_operations_foundation.api.kernel import v1_endpoint


@v1_endpoint(methods=["GET", "POST"], idempotency=None)
def ping(**kwargs):
	"""Connectivity + auth + envelope smoke test."""
	return {
		"pong": True,
		"user": frappe.session.user,
		"site_time": str(now_datetime()),
		"app_versions": {
			"foundation": frappe.get_attr(
				"renegade_code_advanced_operations_foundation.__version__"
			),
		},
	}


@v1_endpoint(methods=["POST"], idempotency="optional")
def echo(payload=None, **kwargs):
	"""Idempotency mechanics proof endpoint: echoes payload with a server nonce.

	Replaying the same idempotency_key must return the ORIGINAL nonce with
	meta.idempotency == "replay".
	"""
	return {
		"payload": payload,
		"nonce": frappe.generate_hash(length=12),
		"generated_at": str(now_datetime()),
	}
