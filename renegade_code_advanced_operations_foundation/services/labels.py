"""Label service: template-driven rendering (D-019).

Renderer registry: HTML today (screen + PDF via wkhtmltopdf); a ZPL renderer
becomes a new entry here plus raw-printing delivery later — templates and API
stay unchanged. Barcode/QR imagery is generated server-side as inline SVG
(python-barcode / qrcode svg factories — no PIL dependency).
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from renegade_code_advanced_operations_foundation.exceptions import (
	NotFoundError,
	throw_ops,
)

LABEL_CONTEXT_HOOK = "renegade_ops_label_context"


def render(template: str, context: dict | None = None, *, fmt: str = "html") -> dict:
	"""Render a Label Template. context carries entity ids per label type,
	e.g. {"handling_unit": "HU-RTC-00000001"} or {"location": "SL-..."}."""
	doc = frappe.db.get_value(
		"Label Template", template,
		["name", "label_type", "renderer", "body", "css", "width_mm", "height_mm"],
		as_dict=True,
	)
	if not doc:
		raise NotFoundError(
			_("Label template {0} does not exist.").format(template),
			error_code="FOUNDATION_LABEL_TEMPLATE_NOT_FOUND",
		)
	if doc.renderer != "HTML":
		throw_ops(
			f"Renderer {doc.renderer} is not available.",
			"FOUNDATION_LABEL_RENDERER_UNKNOWN",
		)

	jinja_context = build_context(doc.label_type, context or {})
	body_html = frappe.render_template(doc.body, jinja_context)
	html = _wrap_html(body_html, doc)

	if fmt == "pdf":
		from frappe.utils.pdf import get_pdf

		pdf = get_pdf(html, options={
			"page-width": f"{doc.width_mm}mm", "page-height": f"{doc.height_mm}mm",
			"margin-top": "0", "margin-bottom": "0", "margin-left": "0", "margin-right": "0",
		})
		return {"mime": "application/pdf", "content_base64": frappe.safe_decode(
			__import__("base64").b64encode(pdf)
		), "template": doc.name}
	return {"mime": "text/html", "content": html, "template": doc.name}


def default_template_for(label_type: str) -> str | None:
	return frappe.db.get_value(
		"Label Template", {"label_type": label_type, "is_default_for_type": 1}, "name"
	)


def build_context(label_type: str, context: dict) -> dict:
	ctx = {
		"barcode_svg": barcode_svg,
		"qr_svg": qr_svg,
		"now": now_datetime(),
		**context,
	}
	if label_type == "Handling Unit" and context.get("handling_unit"):
		from renegade_code_advanced_operations_foundation.services import handling_units

		ctx["hu"] = handling_units.get(context["handling_unit"])
	if label_type == "Storage Location" and context.get("location"):
		ctx["location"] = frappe.db.get_value(
			"Storage Location", context["location"],
			["name", "location_code", "barcode", "warehouse", "company", "location_type"],
			as_dict=True,
		)
	if label_type == "Item" and context.get("item"):
		ctx["item"] = frappe.db.get_value(
			"Item", context["item"], ["name", "item_name", "stock_uom", "description"], as_dict=True
		)
	for provider in frappe.get_hooks(LABEL_CONTEXT_HOOK) or []:
		try:
			extra = frappe.get_attr(provider)(label_type=label_type, context=context)
			if extra:
				ctx.update(extra)
		except Exception:
			frappe.log_error(title=f"Label context provider failed: {provider}"[:140])
	return ctx


def barcode_svg(value: str, *, height_mm: float = 15) -> str:
	"""Code128 inline SVG for a value."""
	import io

	from barcode import Code128
	from barcode.writer import SVGWriter

	buffer = io.BytesIO()
	Code128(str(value), writer=SVGWriter()).write(
		buffer,
		options={"module_height": height_mm, "write_text": False, "quiet_zone": 1},
	)
	svg = buffer.getvalue().decode("utf-8")
	# strip XML prolog so it can be inlined
	return svg[svg.find("<svg"):]


def qr_svg(value: str, *, box_size: int = 10) -> str:
	import io

	import qrcode
	import qrcode.image.svg

	img = qrcode.make(str(value), image_factory=qrcode.image.svg.SvgPathImage, box_size=box_size)
	buffer = io.BytesIO()
	img.save(buffer)
	svg = buffer.getvalue().decode("utf-8")
	return svg[svg.find("<svg"):]


def _wrap_html(body_html: str, doc) -> str:
	return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
@page {{ size: {doc.width_mm}mm {doc.height_mm}mm; margin: 0; }}
body {{ width: {doc.width_mm}mm; min-height: {doc.height_mm}mm; margin: 0;
       font-family: Arial, Helvetica, sans-serif; }}
{doc.css or ""}
</style></head><body>{body_html}</body></html>"""
