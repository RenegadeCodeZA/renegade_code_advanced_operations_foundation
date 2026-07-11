// Label Preview — pick a Label Template and a sample record, see the label
// rendered at its real physical size. Lets you tune templates without printing.

frappe.pages["label-preview"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Label Preview"),
		single_column: true,
	});
	new LabelPreview(page);
};

const LP_API = "renegade_code_advanced_operations_foundation.scan_and_label.page.label_preview.label_preview_api";

class LabelPreview {
	constructor(page) {
		this.page = page;
		this.templates = [];
		this.tpl_field = this.page.add_field({
			fieldtype: "Select", fieldname: "template", label: __("Label Template"),
			options: [{ value: "", label: __("Loading…") }],
			change: () => this.on_template_change(),
		});
		this.ref_field = this.page.add_field({
			fieldtype: "Dynamic Link", fieldname: "reference", label: __("Preview With Record"),
			get_options: () => this.current_ref_doctype(),
			change: () => this.render(),
		});
		this.page.set_primary_action(__("Print"), () => this.print());
		this.$body = $(`<div class="lp-wrap"></div>`).appendTo(this.page.body);
		this.inject_style();
		this.load_templates();
	}

	load_templates() {
		frappe.call(LP_API + ".list_templates").then((r) => {
			this.templates = r.message || [];
			if (!this.templates.length) {
				this.$body.html(`<div class="lp-empty">${__("No Label Templates found.")}</div>`);
				return;
			}
			this.tpl_field.df.options = this.templates.map((t) => ({
				value: t.name,
				label: `${t.name}  (${t.label_type}${t.is_default_for_type ? " · default" : ""})`,
			}));
			this.tpl_field.refresh();
			this.tpl_field.set_value(this.templates[0].name);
		});
	}

	current_template() {
		return this.templates.find((t) => t.name === this.tpl_field.get_value());
	}

	current_ref_doctype() {
		const t = this.current_template();
		if (!t) return null;
		return { "Handling Unit": "Handling Unit", "Storage Location": "Storage Location",
			Item: "Item" }[t.label_type] || null;
	}

	on_template_change() {
		const t = this.current_template();
		this.ref_field.df.hidden = !this.current_ref_doctype();
		this.ref_field.refresh();
		if (t && this.current_ref_doctype() && !this.ref_field.get_value()) {
			frappe.call(LP_API + ".sample_reference", { label_type: t.label_type }).then((r) => {
				if (r.message) this.ref_field.set_value(r.message);
				else this.render();
			});
		} else {
			this.render();
		}
	}

	render() {
		const template = this.tpl_field.get_value();
		if (!template) return;
		frappe.call({
			method: LP_API + ".render_preview",
			args: { template, reference: this.ref_field.get_value() || null },
			freeze: false,
		}).then((r) => {
			const d = r.message;
			if (!d) return;
			this.last = d;
			// render inside a sized iframe so the label's own CSS is isolated
			const mmToPx = 3.78; // 96dpi
			const w = Math.round((d.width_mm || 100) * mmToPx);
			const h = Math.round((d.height_mm || 60) * mmToPx);
			this.$body.html(`
				<div class="lp-stage">
					<div class="lp-meta">${d.width_mm} × ${d.height_mm} mm · ${d.label_type}</div>
					<div class="lp-paper" style="width:${w}px;height:${h}px;">
						<iframe class="lp-frame" style="width:${w}px;height:${h}px;"></iframe>
					</div>
				</div>`);
			const iframe = this.$body.find(".lp-frame")[0];
			const docu = iframe.contentDocument || iframe.contentWindow.document;
			docu.open();
			docu.write(d.html);
			docu.close();
		});
	}

	print() {
		if (!this.last) return;
		const w = window.open("", "_blank");
		w.document.write(this.last.html);
		w.document.close();
		w.focus();
		setTimeout(() => w.print(), 250);
	}

	inject_style() {
		if (document.getElementById("lp-style")) return;
		$(`<style id="lp-style">
		.lp-wrap{padding:24px 0}
		.lp-empty{padding:40px;text-align:center;color:var(--text-muted,#888)}
		.lp-stage{display:flex;flex-direction:column;align-items:center;gap:10px}
		.lp-meta{font-size:12px;color:var(--text-muted,#888);font-family:monospace}
		.lp-paper{background:#fff;box-shadow:0 2px 14px rgba(0,0,0,.18);border:1px solid #ddd;overflow:hidden}
		.lp-frame{border:0;background:#fff}
		</style>`).appendTo(document.head);
	}
}
