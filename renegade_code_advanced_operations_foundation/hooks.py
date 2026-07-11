app_name = "renegade_code_advanced_operations_foundation"
app_title = "Renegade Code Advanced Operations Foundation"
app_publisher = "Renegade Code"
app_description = (
	"Shared operational primitives for Renegade Code advanced operations apps: "
	"physical storage locations, handling units (LPN), directed-work task engine, "
	"scan resolution (GS1), label service, event dispatcher, API conventions and "
	"per-company operational configuration."
)
app_email = "dare.alastair@gmail.com"
app_license = "Proprietary"

required_apps = ["erpnext", "hrms"]

# Installation / migration
# ------------------------
after_install = ["renegade_code_advanced_operations_foundation.setup.install.after_install"]
after_migrate = ["renegade_code_advanced_operations_foundation.setup.install.after_migrate"]

# Desk includes
# -------------
app_include_js = "renegade_ops_scanner.bundle.js"

# Jinja methods for Print Formats / web templates
# ----------------------------------------------
jinja = {
	"methods": [
		"renegade_code_advanced_operations_foundation.jinja.rc_barcode_svg",
		"renegade_code_advanced_operations_foundation.jinja.rc_qr_svg",
	]
}

# Fixtures
# --------
fixtures = [
	{"dt": "Role", "filters": [["name", "in", ["Operations Operator", "Operations Supervisor", "Operations Manager"]]]},
]

# Scheduled Tasks
# ---------------
scheduler_events = {
	"daily": [
		"renegade_code_advanced_operations_foundation.services.idempotency.purge_expired_keys",
		"renegade_code_advanced_operations_foundation.services.events.purge_expired_events",
	],
}

# Extension hooks DEFINED by this app (consumed by depot / future forge):
#   renegade_ops_config_keys       — config-key registry {key: {type, default, description}}
#   renegade_ops_strategies        — strategy registry {domain: {name: "dotted.path"}}
#   renegade_ops_event_subscribers — event fan-out {topic_pattern: ["dotted.path", ...]}
#   renegade_ops_scan_resolvers    — additional scan-resolution steps (F5)
#   renegade_ops_label_context     — label render context providers (F5)
#   renegade_ops_task_types        — task-type seeds + sync-back handlers (F4)

# Foundation's own task types (depot/forge contribute their own via the same hook)
renegade_ops_task_types = [
	{
		"name": "adhoc_move",
		"title": "Ad-hoc Move",
		"category": "Inventory",
		"claim_mode": "Queue Pull",
		"default_priority": 60,
		"required_role": "Operations Operator",
		"requires_handling_unit": 1,
		"requires_location_confirm": 1,
		"description": "Directed movement of a handling unit between locations.",
	},
]

# Foundation's own config-key registrations
renegade_ops_config_keys = {
	"foundation.hu.nesting_max_depth": {
		"type": "int",
		"default": 3,
		"description": "Maximum handling-unit nesting depth (carton in pallet = 2).",
	},
}
