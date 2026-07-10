# Doctype Specification + ERD — Foundation

Status: living document; kept current with implementation. Conventions:
- All doctypes below are **company-scoped** (explicit `company` Link) unless marked
  site-scoped. All hot lookups have explicit indexes.
- Naming: operational documents use series (`format:`/naming series per memo 03);
  configuration doctypes use `field:` or prompt naming.
- No custom fields on Employee or any HR doctype (D-003/D-008). Custom fields on core
  doctypes are fixtures, prefixed `rcf_`.
- Doc-event → service → event-dispatcher wiring only; no business logic in controllers.

## ERD (foundation)

```
Company ─┬─< Company Operations Profile (1:1)
         ├─< Operations Config Value (scope=Company)
         └─< Operations Event / API Idempotency Key / Operational Hold ... (all company-scoped)

Warehouse (ERPNext, leaf) ─┬─< Storage Location (tree, per-warehouse)
                           │        │ parent_storage_location (same warehouse)
                           │        └─< Handling Unit (current_location)
                           └─< Item Location data lives in DEPOT spec

Handling Unit ─┬─< Handling Unit (parent_handling_unit nesting)
               ├─< Handling Unit Content >── Item / Batch / Serial No (ERPNext)
               └─< Handling Unit Movement (append-only)

Operations Task Type ──< Operations Task ──< Operations Task Activity (append-only)
Operations Task >── Employee (claimed_by/assigned_to)  [Link only]
Operations Task >── polymorphic refs (source doc, HU, locations, item/batch)

Label Template  (referenced by HU Type, config values)
Operational Hold >── scope refs (HU | Storage Location | Batch | Item+Warehouse)
Hold Reason ──< Operational Hold
Inspection Trigger Rule  (evaluated by services; may create ERPNext Quality Inspection)
Item Genealogy Edge >── (item,batch,serial) parent/child + voucher refs
```

---

## Module: Operations Foundation

### 1. Operations Settings — Single, site-scoped
| Field | Type | Notes |
|---|---|---|
| enable_event_log | Check (default 1) | master switch for event persistence |
| event_retention_days | Int (default 180) | scheduled purge |
| idempotency_ttl_hours | Int (default 48) | key expiry |
| default_label_renderer | Select: HTML | renderer registry key (ZPL later) |
| scan_fallback_to_core | Check (default 1) | fall back to erpnext scan_barcode for bare tokens |
| task_claim_limit | Int (default 3) | max concurrently claimed tasks per employee (0 = unlimited) |

### 2. Company Operations Profile
Naming: autoname `field:company` (one per company). Fields: `company` (Link Company,
unique, reqd); `gs1_company_prefix` (Data, for SSCC/GTIN generation); `sscc_extension_digit`
(Select 0-9, default 0); `hu_id_mode` (Select: Internal Series / SSCC); label template
overrides (`hu_label_template`, `location_label_template` — Link Label Template);
`timezone_note` (read-only info). Sparse by design — most tuning lives in
Operations Config Value.

### 3. Operations Config Value — scoped key/value store
The configurable-strategy backbone (ARCHITECTURE §8).
| Field | Type | Notes |
|---|---|---|
| config_key | Data, reqd, indexed | registered via `renegade_ops_config_keys` hook (code owns keys+defaults+validation) |
| scope | Select: Site / Company / Warehouse | |
| company | Link Company (reqd when scope≠Site) | |
| warehouse | Link Warehouse (reqd when scope=Warehouse) | |
| value | JSON | validated against the key's declared type |
Unique index: (config_key, scope, company, warehouse). Resolution service:
`get_config(key, company=None, warehouse=None)` → Warehouse → Company → Site → coded
default. Values cached (frappe.cache, invalidated on save).

### 4. Operations Event — append-only event log
Naming: `format:OPE-{YYYY}-{########}`.
| Field | Type | Notes |
|---|---|---|
| topic | Data, reqd, indexed | e.g. `foundation.task.completed` |
| payload | JSON | compact delta payload |
| company | Link Company, indexed | |
| reference_doctype / reference_name | Data / Data, composite index | |
| actor_user / actor_employee | Link User / Link Employee | |
| occurred_at | Datetime, indexed | |
| delivery_state | Select: Logged / Dispatched | future webhook cursor seam |
No amend/cancel; `track_changes` off; heavy-insert table — minimal columns.
Dispatcher API: `emit(topic, payload, *, company, reference=None, actor=None)`;
in-process fan-out to `renegade_ops_event_subscribers` hook (topic-pattern → callable),
`frappe.publish_realtime` mirror (after_commit), log row insert. Emission is
after-commit safe: subscribers never break the emitting transaction (errors logged).

### 5. API Idempotency Key
| Field | Type | Notes |
|---|---|---|
| idempotency_key | Data, reqd | client-supplied |
| user | Link User, reqd | scope component |
| method | Data, reqd | dotted endpoint path |
| payload_hash | Data (sha256) | request canonical hash |
| status | Select: In Flight / Completed / Failed | |
| response_json | LongText | stored envelope |
| http_status | Int | |
| expires_at | Datetime, indexed | purge job |
Unique index: (idempotency_key, user, method). Decorator `@idempotent` wraps api.v1
mutators: INSERT (unique-violation ⇒ replay/in-flight branch) → execute → snapshot.
Replay compares payload_hash (mismatch ⇒ `FOUNDATION_IDEMPOTENCY_MISMATCH`).

### 6. Roles (fixtures)
`Operations Operator` (floor: claim/execute tasks, scan flows), `Operations Supervisor`
(boards, exception handling, releases, holds), `Operations Manager` (configuration,
strategies, programs). Depot adds no new roles in v1 (reuses these; revisit if depot
needs finer split). Services enforce via `frappe.has_permission` + role checks; desk
permissions mirror the same matrix.

---

## Module: Storage Locations

### 7. Storage Location Type
Naming: prompt (name = type name, e.g. Zone/Aisle/Rack/Level/Position/Staging Lane/
Dock/Quarantine — seeded, extensible). Fields: `depth_hint` (Int, ordering aid),
`holds_stock` (Check — only stock-holding types may carry HUs/contents),
`is_staging` / `is_dock` / `is_quarantine` (Check flags used by depot flow bindings),
`default_label_template` (Link Label Template).

### 8. Storage Location — tree, physical truth
Naming: `format:SL-{##########}`; `title_field: location_code`; tree (NestedSet).
| Field | Type | Notes |
|---|---|---|
| location_code | Data, reqd | human code "A-01-02-3"; **unique per warehouse** (composite unique idx with warehouse) |
| warehouse | Link Warehouse, reqd, indexed | must be leaf (is_group=0); immutable after creation |
| company | Link Company, fetched from warehouse, indexed | |
| location_type | Link Storage Location Type, reqd | |
| parent_storage_location | Link (tree) | same warehouse enforced |
| is_group | Check | only leaf + holds_stock type can hold HUs |
| status | Select: Active / Blocked / Maintenance | Blocked/Maintenance rejects new putaway/picks via services |
| barcode | Data, unique, indexed | auto = name (SL-…) unless overridden; label encodes it |
| pick_sequence | Int, indexed | pick-path ordering within warehouse |
| max_handling_units / max_weight_kg / max_volume_m3 | Int/Float/Float | capacity (0 = unlimited) |
| temperature_zone | Link Temperature Zone | optional |
| notes | Small Text | |
Constraints: parent chain warehouse-consistent; deletion blocked while HUs/contents
present; status change emits `foundation.location.status_changed`.

### 9. Temperature Zone
Trivial config doctype: name (prompt), `min_c`, `max_c`, description.

---

## Module: Handling Units

### 10. Handling Unit Type
Naming: prompt (Pallet, Carton, Tote…). Fields: `default_tare_kg`, `default_max_weight_kg`,
`length_cm/width_cm/height_cm`, `allow_nesting` (Check), `allowed_parent_types`
(Table MultiSelect → HU Type), `label_template` (Link Label Template), `is_shippable`
(Check — carton/pallet vs internal tote).

### 11. Handling Unit (LPN)
Naming: service-assigned at creation: internal series with company-embedded prefix
(e.g. `HU-{company_abbr}-########` — per-company `tabSeries` counter row, D-016)
**or** SSCC-18 (mode per Company Operations Profile; SSCC = extension digit + GS1
prefix + serial + check digit, per-company counter). `name` **is** the scannable LPN.
| Field | Type | Notes |
|---|---|---|
| hu_type | Link Handling Unit Type, reqd | |
| company | Link Company, reqd, indexed | |
| warehouse | Link Warehouse, reqd, indexed | current ledger warehouse |
| storage_location | Link Storage Location, indexed | current position when at rest (null in transit/shipped) |
| parent_handling_unit | Link Handling Unit, indexed | nesting; parent must be Open, same warehouse; cycle-checked |
| status | Select: Open / Closed / In Transit / Staged / Shipped / Consumed / Void | service-managed state machine |
| sscc | Data, unique-if-set | when external SSCC captured at receiving (supplier pallet) |
| gross_weight_kg / net_weight_kg | Float | maintained by services |
| sealed | Check | pack verification |
| reference_doctype / reference_name | Dynamic-ref (Data+Data), indexed | e.g. the Depot Receipt / Load that created/holds it |
Rules: contents only while Open (except system merges); location must belong to
warehouse; nesting depth ≤ 3 (config); every mutation via services which append
Handling Unit Movement + emit events. Movement across warehouses only through posting
services (D-014).

### 12. Handling Unit Content — standalone rows (not child) for cross-HU queries
| Field | Type | Notes |
|---|---|---|
| handling_unit | Link, reqd, indexed | |
| item_code | Link Item, reqd, indexed | |
| qty | Float, reqd | in stock UOM, > 0 |
| uom | Link UOM (stock uom, denormalized) | |
| batch_no | Link Batch, indexed (composite item+batch) | reqd if item batched |
| serial_no | Link Serial No, unique-if-set | reqd if item serialized; then qty == 1 |
| expiry_date | Date | denormalized from Batch for fast FEFO |
| owner_company | Link Company | = HU company (guard) |
| source_voucher_type / source_voucher_no | Data/Data | last commercial voucher touching this content |
Unique: (handling_unit, item_code, batch_no, serial_no). All mutations via HU services
(add/remove/transfer between HUs) — never direct writes from flows.

### 13. Handling Unit Movement — append-only audit
`format:HUM-{YYYY}-{##########}`. Fields: handling_unit (idx), movement_type (Select:
Create/Move/Nest/Unnest/Merge/Split/Content In/Content Out/Status Change/Stage/Ship/
Consume/Void), from_warehouse/to_warehouse, from_location/to_location,
from_parent/to_parent, summary (JSON qty deltas), task (Link Operations Task),
voucher_type/voucher_no (ERPNext posting refs when applicable), employee, occurred_at.
Insert-only; `track_changes` off.

---

## Module: Operations Tasks

### 14. Operations Task Type
Naming: prompt (code-like: `putaway`, `pick`, `replenish`, `count`, `receive_putaway`…
depot seeds its set via fixtures; forge adds later).
| Field | Type | Notes |
|---|---|---|
| title | Data | display |
| category | Select: Inbound / Outbound / Inventory / Quality / Manufacturing / Generic | coarse grouping for boards |
| claim_mode | Select: Queue Pull / Manual Assign / Auto Assign | default; strategies may override |
| default_priority | Int (default 50) | lower = more urgent |
| required_role | Link Role (default Operations Operator) | enforced at claim |
| allow_interleave | Check | eligible for interleaved queue-pull |
| sla_minutes | Int | aging boards |
| execution_route | Data | desk page route executing this type (scan UI) |
| sync_back_handler | Data | dotted path — status reconciliation for wrapped docs (D-009) |
| requires_handling_unit / requires_location_confirm | Check | UI/validation hints |

### 15. Operations Task — the unit of directed work
Naming: `format:TASK-{YYYY}-{##########}`. `track_changes` off (activity log instead).
| Field | Type | Notes |
|---|---|---|
| task_type | Link, reqd, indexed | |
| state | Select: Open / Ready / Claimed / In Progress / Completed / Cancelled / Failed | indexed; transitions service-enforced |
| priority | Int, indexed | |
| company / warehouse | Links, reqd, indexed | |
| zone | Link Storage Location | queue filtering (a zone-level location) |
| group_key | Data, indexed | wave/cluster/trip grouping |
| sequence | Int | pick-path / execution order within group |
| assigned_to | Link Employee, indexed | manual/auto assignment target |
| claimed_by | Link Employee, indexed | queue-pull winner; single claimer (D-008) |
| claimed_at / started_at / completed_at / due_at | Datetime | |
| source_doctype / source_name | Data/Data, composite idx | why the task exists (Wave, Depot Receipt, Count Cycle, later Job Card) |
| item_code / qty / uom | Link/Float/Link | operational payload (single-line task; clusters = group_key) |
| batch_no / serial_no | Links | when directed at lot/serial level |
| handling_unit / target_handling_unit | Link HU | e.g. pick-to-LPN target |
| from_location / to_location | Link Storage Location | directed move endpoints |
| suggested_to_location | Link | strategy suggestion when override allowed |
| instructions | Small Text | |
| exception_code / exception_note | Data / Small Text | Failed-state detail |
| completion_payload | JSON | confirm data snapshot (qty confirmed, actual location…) |
State machine (service `tasks.transition`): Open→Ready (releases), Ready→Claimed
(atomic: single UPDATE … WHERE state='Ready' AND claimed_by IS NULL guard),
Claimed→In Progress→Completed; Claimed→Ready (release/timeout); any→Cancelled
(supervisor); In Progress→Failed (exception; supervisor requeues as new task or
resolves). Claim also enforces role, company/warehouse permission, claim_limit.

### 16. Operations Task Activity — append-only
`format:TA-{YYYY}-{##########}`: task (idx), action (Created/Ready/Assigned/Claimed/
Released/Started/Confirmed/Completed/Exception/Cancelled/Requeued/Synced), employee,
data (JSON), occurred_at. Multi-performer future = more rows (D-008).

---

## Module: Scan and Label

### 17. Label Template
Naming: prompt. Fields: label_type (Select: Handling Unit / Storage Location / Item /
Document / Generic), renderer (Select: HTML — registry-extensible; ZPL later),
body (Code/Jinja — context documented per label_type), width_mm/height_mm, css
(Code, HTML renderer), is_default_for_type (Check). Render service:
`labels.render(template, context) → {mime, content}`; HTML→PDF via frappe print
utilities; renderer registry keyed by `renderer` so ZPL is a new entry, not a redesign.

### 18. Scan resolution service (no doctype)
`scan.resolve(raw, context=None)` pipeline: (1) GS1 parse (FNC1/GS-aware, AI table:
00 SSCC, 01/02 GTIN, 10 batch, 11/13/15/17 dates, 21 serial, 30/37 qty, 310n net
weight, 240/241 internal, 91-99 passthrough) → normalized AIs + GTIN→Item resolution
(Item Barcode table), SSCC→Handling Unit (name/sscc field); (2) internal formats:
`SL-…` location barcode, `HU…`/SSCC LPN, `TASK-…` task; (3) ERPNext entities: item
barcode exact, batch (item+context), serial; (4) optional fallback to core
`erpnext.stock.utils.scan_barcode`; unresolved → `FOUNDATION_SCAN_UNRESOLVED`.
Returns `{scan_type, entities: {item, batch, serial, handling_unit, location, task,
gtin, qty, expiry, raw_ais}, source}`. Camera UI: reusable desk component wrapping
frappe's barcode scanner control (html5 camera) feeding this endpoint.

---

## Module: Operations Quality

### 19. Hold Reason
Prompt naming. Fields: description, default_blocks (JSON of flags), requires_note
(Check), release_role (Link Role, default Operations Supervisor).

### 20. Operational Hold
`format:HOLD-{YYYY}-{########}`.
| Field | Type | Notes |
|---|---|---|
| hold_scope | Select: Handling Unit / Storage Location / Batch / Item-Warehouse | |
| handling_unit / storage_location / batch_no / item_code / warehouse | Links (per scope), indexed | |
| company | Link, reqd, indexed | |
| reason | Link Hold Reason, reqd | |
| status | Select: Active / Released, indexed | |
| block_move / block_pick / block_ship / block_receive_putaway | Check | enforcement flags (seeded from reason) |
| placed_by / placed_at / released_by / released_at / release_note | | |
| reference_doctype / reference_name | Data/Data | e.g. QI, Return Order |
Service `quality.assert_not_held(scope…, action)` consulted by HU/task/posting
services (indexed existence check). Place/release emit events; release enforces
`release_role`.

### 21. Inspection Trigger Rule
Prompt naming. Fields: company (optional=all), warehouse (optional), trigger_event
(Select: Receiving / Return Receiving / Putaway Complete / Ad Hoc — extensible),
match: item_code / item_group / supplier (all optional AND-combined), sampling_mode
(Select: All / Percent / Every Nth), sampling_value (Float), action (Select: Place
Hold / Create Quality Inspection / Both), hold_reason (Link), qi_template (Link
Quality Inspection Template), active (Check). Evaluated by
`quality.evaluate_triggers(event, context)` from depot receiving/returns services;
core QI records created programmatically when demanded (memo 02 §7); returns rely
wholly on this (core QI exempts returns — D-012).

### 22. Item Genealogy Edge
`format:GEN-{YYYY}-{##########}`. Append-only transformation edges (D-009 #4):
edge_type (Select: Consumed Into / Produced From / Repack / Split / Merge),
parent_item/parent_batch/parent_serial, child_item/child_batch/child_serial,
qty, uom, voucher_type/voucher_no/voucher_detail (idx), handling_unit refs,
company, occurred_at. Custody trail = Handling Unit Movement + Task Activity;
edges only record transformations (kitting now; manufacture later).

---

## Custom fields on core doctypes (fixtures, `rcf_` prefix)

Deliberately minimal in v1: **none at install**. Candidates documented but deferred:
`rcf_` marker on Warehouse ("WMS-managed") lives in depot's Warehouse Operating
Profile instead (no core field needed). This section updated if any land.

## Hooks surface exposed by foundation (consumed by depot/forge)

- `renegade_ops_config_keys` — declare config keys: `{key: {type, default, description}}`
- `renegade_ops_strategies` — `{domain: {strategy_name: "dotted.path"}}` (domains:
  task_assignment, putaway, replenishment, carton_suggestion, count_selection,
  pick_path, …)
- `renegade_ops_event_subscribers` — `{topic_pattern: ["dotted.path", …]}`
- `renegade_ops_scan_resolvers` — ordered extra resolvers for the scan pipeline
- `renegade_ops_label_context` — extra context providers per label_type
- `renegade_ops_task_types` — task-type fixture contributions + sync_back handlers
