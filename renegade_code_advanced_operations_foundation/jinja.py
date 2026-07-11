# Copyright (c) 2026, Renegade Code
# Jinja methods exposed to Print Formats and web templates (registered via the
# `jinja` hook). Barcode/QR rendering reuses the label service's SVG factories.


def rc_barcode_svg(value, height_mm: float = 13):
	"""Inline Code128 SVG for a value — usable in any Print Format."""
	if not value:
		return ""
	from renegade_code_advanced_operations_foundation.services.labels import barcode_svg

	try:
		return barcode_svg(str(value), height_mm=height_mm)
	except Exception:
		return f"<span style='font-family:monospace'>{value}</span>"


def rc_qr_svg(value, box_size: int = 8):
	"""Inline QR SVG for a value."""
	if not value:
		return ""
	from renegade_code_advanced_operations_foundation.services.labels import qr_svg

	try:
		return qr_svg(str(value), box_size=box_size)
	except Exception:
		return ""
