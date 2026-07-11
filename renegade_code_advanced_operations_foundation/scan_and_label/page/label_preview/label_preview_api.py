"""Backend for the Label Preview page."""

import frappe

from renegade_code_advanced_operations_foundation.services import labels


@frappe.whitelist()
def list_templates():
	return frappe.get_all(
		"Label Template",
		fields=["name", "label_type", "renderer", "width_mm", "height_mm", "is_default_for_type"],
		order_by="label_type, name",
	)


@frappe.whitelist()
def sample_reference(label_type):
	"""A recent real record to preview against, so the page works out of the box."""
	dt = {"Handling Unit": "Handling Unit", "Storage Location": "Storage Location",
		  "Item": "Item"}.get(label_type)
	if not dt:
		return None
	name = frappe.db.get_value(dt, {}, "name", order_by="modified desc")
	return name


@frappe.whitelist()
def render_preview(template, reference=None):
	"""Render a Label Template to HTML for on-screen preview. reference is the
	record name whose type matches the template's label_type."""
	tpl = frappe.db.get_value(
		"Label Template", template, ["label_type", "width_mm", "height_mm"], as_dict=True
	)
	if not tpl:
		frappe.throw(frappe._("Label Template {0} not found.").format(template))
	context = {}
	if reference:
		key = {"Handling Unit": "handling_unit", "Storage Location": "location",
			   "Item": "item"}.get(tpl.label_type)
		if key:
			context[key] = reference

	previewable = tpl.label_type in ("Handling Unit", "Storage Location", "Item", "Generic")
	try:
		result = labels.render(template, context, fmt="html")
		html = result["content"]
	except Exception:
		frappe.clear_last_message()
		if not previewable:
			html = _placeholder(
				frappe._("This is a {0} label. It renders against a specific document — "
						 "preview it from that document's Print view.").format(tpl.label_type)
			)
		elif not reference:
			html = _placeholder(frappe._("Pick a record above to preview this label."))
		else:
			html = _placeholder(frappe._("This template could not render with the selected record."))
	return {
		"html": html,
		"width_mm": tpl.width_mm,
		"height_mm": tpl.height_mm,
		"label_type": tpl.label_type,
	}


def _placeholder(message):
	return (
		"<div style='font-family:Arial;display:flex;align-items:center;justify-content:center;"
		"height:100%;padding:16px;text-align:center;color:#888;font-size:13px'>"
		f"{frappe.utils.escape_html(message)}</div>"
	)
