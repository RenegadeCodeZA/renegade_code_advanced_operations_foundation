# Copyright (c) 2026, Renegade Code
# Idempotency-key store. Rows are managed exclusively by services/idempotency.py.
# The document NAME is a deterministic digest of (user, method, key), so the
# primary key itself enforces uniqueness under concurrency (D-017).

import hashlib

from frappe.model.document import Document


def idempotency_docname(user: str, method: str, idempotency_key: str) -> str:
	return hashlib.sha1(f"{user}::{method}::{idempotency_key}".encode()).hexdigest()


class APIIdempotencyKey(Document):
	def autoname(self):
		self.name = idempotency_docname(self.user, self.method, self.idempotency_key)
