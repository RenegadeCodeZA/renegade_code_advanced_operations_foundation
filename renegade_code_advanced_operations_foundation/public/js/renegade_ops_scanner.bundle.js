// Reusable camera-scanning component for floor-facing desk pages.
// Wraps frappe.ui.Scanner (html5-qrcode, rear camera on Android) and routes
// every capture through the foundation scan-resolution service so all pages
// interpret barcodes identically.
//
// Usage on any desk page:
//   const scanner = new renegade_ops.OpsScanner({
//     on_resolved: (result) => { ... },        // normalized scan result
//     on_unresolved: (raw, error) => { ... },  // FOUNDATION_SCAN_UNRESOLVED etc.
//     context: () => ({item: cur_item}),       // optional resolution context
//   });
//   scanner.open();                            // camera dialog
//   scanner.resolve("HU-RTC-00000001");        // manual/wedge input path

frappe.provide("renegade_ops");

renegade_ops.OpsScanner = class OpsScanner {
	constructor(opts = {}) {
		this.opts = opts;
		this.busy = false;
	}

	open() {
		if (!frappe.ui.Scanner) {
			frappe.msgprint(__("Camera scanning is not available in this build."));
			return;
		}
		this.scanner = new frappe.ui.Scanner({
			dialog: true,
			multiple: this.opts.multiple || false,
			on_scan: (data) => {
				const raw = (data && (data.decodedText || data.result?.decodedText)) || data;
				if (raw) this.resolve(String(raw));
			},
		});
	}

	async resolve(raw) {
		if (this.busy) return;
		this.busy = true;
		try {
			const context =
				typeof this.opts.context === "function" ? this.opts.context() : this.opts.context;
			const r = await frappe.call({
				method: "renegade_code_advanced_operations_foundation.api.v1.scan.resolve",
				args: { raw: raw, company: this.opts.company || null, context: context || null },
			});
			const envelope = r.message;
			if (envelope && envelope.ok) {
				this.opts.on_resolved && this.opts.on_resolved(envelope.data, raw);
			} else {
				this._unresolved(raw, envelope && envelope.error);
			}
		} catch (e) {
			this._unresolved(raw, { code: "NETWORK", message: String(e) });
		} finally {
			this.busy = false;
		}
	}

	_unresolved(raw, error) {
		if (this.opts.on_unresolved) {
			this.opts.on_unresolved(raw, error);
		} else {
			frappe.show_alert({
				message: __("Unresolved scan: {0}", [frappe.utils.escape_html(raw)]),
				indicator: "orange",
			});
		}
	}
};
