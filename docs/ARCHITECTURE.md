# Architecture — Renegade Code Advanced Operations

Status: living document. Last updated: 2026-07-10 (initial draft; ERPNext-integration
sections finalized after the Phase 1 research memos in `docs/research/`).

## 1. Product shape

A reusable SaaS ERP product line deployed per-client (one bench + one site per client,
standard ERPNext multi-company inside the site), spanning many industries. Industry
behavior is achieved through **configuration and extension points, never hardcoding**.

Three apps:

| App | Role | Depends on |
|---|---|---|
| `renegade_code_advanced_operations_foundation` | Shared operational primitives | erpnext, hrms |
| `renegade_code_depot` | Advanced Warehousing (WMS) | foundation only |
| `renegade_code_forge` (future) | Advanced Manufacturing (MES, finite-capacity scheduling) | foundation only |

Hard rules:

- Depot and forge may run together on one site or independently. **No hard dependency
  in either direction between depot and forge.** Cross-app awareness is soft and
  feature-detected (`frappe.get_installed_apps()`) through foundation-defined extension
  points (hooks), never imports.
- Foundation never imports from depot or forge. Foundation defines the contracts;
  the vertical apps implement/consume them.
- ERPNext, HRMS and Frappe core are **never modified**. Extension is via custom
  doctypes, hooks, doc events, document class overrides, and custom fields delivered
  as fixtures. Monkey-patching only as a documented last resort recorded in the
  Decision Log.
- MariaDB only.

## 2. Layering (within and across apps)

```
┌────────────────────────────────────────────────────────────┐
│  Consumers: Desk UI / scan pages / dashboards / future     │
│  middleware / future external integrations                 │
├────────────────────────────────────────────────────────────┤
│  api/v1  — thin whitelisted wrappers: envelope, auth,      │
│            idempotency, error mapping. NO business logic.  │
├────────────────────────────────────────────────────────────┤
│  services/ — ALL business logic. Plain Python modules,     │
│              permission-checked, transaction-aware.        │
├────────────────────────────────────────────────────────────┤
│  doctypes  — thin controllers: schema, validation glue,    │
│              doc-event wiring into services/events.        │
├────────────────────────────────────────────────────────────┤
│  ERPNext/HRMS documents (Stock Entry, PR, DN, Pick List,   │
│  Employee, …) — commercial & ledger truth                  │
└────────────────────────────────────────────────────────────┘
```

- **Doctype controllers thin.** Controllers validate schema-level invariants and
  delegate to services. No flow logic in controllers, none in client scripts.
- **Services are the single implementation** of every operation. Desk UI, scan pages,
  and the future middleware call the same service through the same API.
- **api/v1 modules are wrappers**: deserialize/validate the request, enforce
  idempotency, call the service, wrap the response envelope, map exceptions to
  structured error codes.

## 3. Module map

### Foundation (`renegade_code_advanced_operations_foundation`)

| Frappe Module | Contents |
|---|---|
| Operations Foundation | event dispatcher, configuration framework, API/idempotency infrastructure, employee performer glue, shared utils |
| Storage Locations | physical location hierarchy (Storage Location, Storage Location Type, temperature/capacity attributes) |
| Handling Units | Handling Unit (LPN), HU types, contents, movement history, merge/split services |
| Operations Tasks | Operations Task, task types, assignment strategies, claim/confirm services, task queues |
| Scan and Label | scan-resolution service (GS1 + internal), label templates, label generation service, camera-scan UI components |
| Operations Quality | inspection-trigger + hold/release primitives shared by depot (receiving/returns) and forge (in-process, future) |

### Depot (`renegade_code_depot`)

| Frappe Module | Contents |
|---|---|
| Depot Inbound | ASN, receiving worksheets/services, GS1 receipt capture, quality-hold receiving, cross-dock inbound seam |
| Depot Storage | putaway strategies + tasks, slotting, replenishment rules + loops |
| Depot Outbound | waves, pick tasks (zone/batch/cluster), packing/cartonization, staging lanes, loads, shipping docs, cross-dock outbound |
| Depot Inventory | cycle count programs/plans/tasks, variance review + posting, kitting/de-kitting |
| Depot Returns | RMA receiving, disposition flows |
| Depot Control | supervisor dashboards (realtime), operational reports, depot settings |

## 4. Terminology mandate — the "Bin" problem

ERPNext's `Bin` doctype is an **item-warehouse balance record** (aggregate quantities
per item per warehouse), not a physical place. This product:

- introduces `Storage Location` (with `Storage Location Type` — zone / aisle / rack /
  level / position, configurable) as the physical model;
- **never** uses the word "Bin" for physical locations in doctype names, field labels,
  UI text, API names, or documentation;
- where ERPNext's Bin must be referenced (availability math), calls it the
  "item-warehouse balance (ERPNext `Bin`)".

## 5. Physical truth vs ledger truth

**ERPNext Warehouse remains the stock-ledger boundary.** Financial/commercial stock
truth (valuation, company ownership, order promising) lives in ERPNext's Stock Ledger
at warehouse granularity. Foundation adds two physical layers beneath it:

- `Storage Location` — *where* things are within a warehouse.
- `Handling Unit` (LPN) — *what container* things travel in, nestable
  (carton → pallet), with contents down to item + batch/serial + qty.

Consequences (full reasoning in Decision Log):

- A physical move **within** one warehouse (location→location, HU move, merge/split)
  touches only foundation doctypes — no ERPNext posting, no SLE volume, fast and
  lock-free at floor scale.
- A move **across** warehouses (or receipts, shipments, adjustments) posts the
  corresponding ERPNext document (Stock Entry / Purchase Receipt / Delivery Note /
  Stock Reconciliation) through public ERPNext creation paths — never hand-written
  SLEs — and carries the physical detail (locations, HUs) on our side, linked to the
  voucher.
- Invariant: per item/batch within a warehouse, the sum of quantities attributed to
  storage locations/HUs must reconcile to the ERPNext warehouse balance. Depot's cycle
  counting and an internal reconciliation report enforce/verify this.
- Allocation: depot's Wave Allocation table is the authoritative availability
  protection at location/HU grain (core Stock Reservation Entry is not used in v1 —
  it is mutually hostile with Pick List; see D-010). Consequence: **WMS-managed
  warehouses must be operated through depot** — out-of-band manual ERPNext postings
  against them are guarded only by the ledger's negative-stock rules and are surfaced
  by the reconciliation report as exceptions.
- Warehouse-granularity design per site is therefore a deployment decision (e.g. one
  ERPNext warehouse per building or per zone); the location model works under any
  granularity because it always nests within exactly one warehouse (and inherits its
  company).

## 6. API-first service layer and versioned public API

- Public surface: `/api/method/renegade_code_advanced_operations_foundation.api.v1.*`
  and `/api/method/renegade_code_depot.api.v1.*`.
- Envelope (all endpoints, success and failure), structured error codes, and
  idempotency-key semantics are specified normatively in `docs/API_CONTRACT.md`.
- Idempotency: every mutating endpoint accepts an idempotency key; replays return the
  original outcome (stored response snapshot), making retries safe on flaky Wi-Fi.
  Implemented once in foundation; depot reuses it.
- No endpoint relies on desk-session state; token auth and session auth both work.
  Explicit permission checks happen in services (roles enforced server-side).
- Errors are structured (`error.code`, `error.message`, `error.details`) — never raw
  tracebacks.

### Middleware-readiness

A middleware layer for mobile/edge devices arrives later and becomes the primary API
consumer. Design consequences honored now:

- Every floor operation a handheld would perform exists as a v1 endpoint (scan,
  claim/confirm task, HU ops, receive/pick/pack/count confirmations, …).
- Idempotency + stable error codes make the middleware a dumb retry/queue layer.
- Event stream (below) gives the middleware a change-feed seam (future webhook/queue
  subscriptions) without polling.
- Machine integration (PLC / OPC-UA / IoT) is future scope: the concept is a
  front-end-configurable **Connector** registry (per-site configuration of connector
  instances, each mapping external signals to foundation API calls / events, with
  per-connector auth). Documented here as a contract placeholder only; no
  implementation in v1.

## 7. Event architecture

One internal dispatcher in foundation (`operations_foundation.events`):

- `emit(topic, payload, *, company, reference_doctype, reference_name)` called from
  doc events and services at significant lifecycle points (task created/claimed/
  completed, HU created/moved/merged/split, receipt confirmed, pick confirmed, count
  completed, shipment staged, …).
- Dispatcher responsibilities: (a) append to `Operations Event` log (auditable,
  retention-managed), (b) fan out to in-process subscribers registered via the
  `renegade_ops_event_subscribers` hook (depot subscribes today; forge later — this is
  the soft depot↔forge integration seam), (c) publish realtime updates for supervisor
  dashboards, (d) future: webhook/queue delivery becomes configuration on top of the
  same log, not a refactor.
- Topics are namespaced strings (`foundation.task.completed`, `depot.wave.released`).
  Registry of topics lives in code constants + API contract doc.

## 8. Configuration framework

Per-site and per-company operational settings so industry behavior is configuration:

- `Operations Settings` (Single) — site-wide defaults and feature toggles.
- `Company Operations Profile` — per-company overrides (numbering, label formats,
  strategy selections, feature toggles). Resolution order: company profile → site
  settings → coded default.
- **Strategy registry**: pluggable behaviors (putaway, replenishment, carton
  suggestion, count selection, task assignment, pick-path sequencing) are named
  implementations registered through a foundation hook
  (`renegade_ops_strategies`); apps contribute implementations, configuration selects
  by name (per company, and where relevant per warehouse/zone). Adding an
  industry-specific behavior = new registered strategy + config row, no core edits.

## 9. Task engine (foundation)

Generic directed-work queue consumed by depot now, forge later:

- `Operations Task Type` (config: category, default priority, claim rules, required
  capabilities/role, strategy bindings).
- `Operations Task` — the unit of directed work: state machine
  (Open → Ready → Claimed → In Progress → Completed / Cancelled / Failed-with-exception),
  priority, company/warehouse scoping, performer (Employee), polymorphic operational
  references (source document, HU, locations, item/batch), and device-friendly
  claim/confirm/exception APIs (atomic claim under concurrency).
- Assignment strategies: manual assign, queue-pull (claim next by filters/zone),
  rule-based auto-assign — pluggable via the strategy registry. Interleaving (e.g.
  putaway + replenishment in one travel path) is a sequencing concern layered on
  queue-pull, not a schema concern.
- Forge-readiness: task types for job dispatch / material staging / machine-side work
  are additive config + new services; finite-capacity scheduling later becomes a
  producer that emits/sequences tasks — the engine deliberately knows nothing about
  *why* a task exists (references are polymorphic).
- HRMS-light performer pattern: tasks reference Employee (resolved from
  `frappe.session.user`); shift-awareness/attendance gating/productivity land later as
  query-time filters and read models — no schema surgery required (see research memo
  04 and Decision Log).

## 10. Realtime supervisor views

Dashboards (task board, wave progress, dock/staging status, exception queue) are desk
pages fed by (a) initial REST load and (b) socketio events published by the event
dispatcher. Event payloads carry deltas small enough to update boards without refetch;
throttling/rollup guidance in the API contract doc.

## 11. Scanning and labels

- **Scan resolution (foundation service)**: input = raw scan string (+ context);
  output = normalized `{scan_type, entities}` (GS1 AIs — SSCC, GTIN, lot, expiry, qty,
  serial — plus internal formats: location barcodes, HU IDs, task IDs, ERPNext item
  barcodes). All workflows consume this one service; industry label quirks are added
  as parsers, not flow forks.
- **Camera scanning UI**: reusable desk-page component using HTML5 camera capture on
  standard Android phones. Dedicated scanner hardware arrives with the middleware
  (out of scope).
- **Label service (foundation)**: template-driven label generation (HU/pallet,
  location, item labels). Templates are data (per-company selection via config).
  Initial output target: rendered HTML/PDF via Frappe printing; the template model
  keeps a raw-text rendering path so ZPL becomes a new renderer + template type later,
  not a redesign.

## 12. Batch/serial/expiry genealogy

Foundation-level primitive serving warehousing traceability now and manufacturing
genealogy (consumed-into / produced-from) later. It builds on ERPNext's Batch /
Serial No / Serial and Batch Bundle model (research memo 01) and records
operational custody events (which HU, which location, which task touched a lot) —
final doctype shape in `docs/DOCTYPE_SPEC.md`.

## 13. Quality primitives (foundation)

Shared infrastructure only: inspection triggers (configurable "what requires
inspection when"), operational holds (hold/release on HU / location / lot with reason
codes), and disposition outcomes that depot maps to restock/scrap/return flows and
forge will map to in-process inspection. ERPNext `Quality Inspection` remains the
inspection record where it fits; our primitives orchestrate *when* one is demanded and
*what is blocked* until release.

## 14. Security model

Foundation ships roles (fixtures): floor operator, supervisor, operations
administrator (final names in DOCTYPE_SPEC). Services enforce permissions explicitly
(`frappe.has_permission` + role checks) — the UI is never the security boundary.
Multi-company isolation: all foundation/depot doctypes carry `company`; queries and
services filter by permitted companies (ERPNext User Permission on Company applies).

## 15. Performance posture

- Hot paths (scan resolution, task claim, HU lookup) hit indexed unique keys only.
- Floor-scale operations (location/HU moves) avoid ERPNext posting entirely
  (Section 5), so SLE volume tracks commercial events, not physical micro-moves.
- Bulk operations (wave release, count generation, mass task creation) run as
  background jobs with progress events.
- Postings avoid backdating (repost cost — research memo 01); cancellations are
  exception flows, not operational flows.
- No N+1 in list/board queries; realtime deltas instead of poll-refetch.

## 16. Environment & deployment notes

Local dev: Docker stack `renegadecode_advanced_operations` (see Phase 0 environment
report in Decision Log context), bench with frappe/erpnext/hrms v16 + SA localization
app (coexistence verified). Production: cloud-hosted later; nothing in the apps
assumes a specific cloud, container layout, or hostname.
