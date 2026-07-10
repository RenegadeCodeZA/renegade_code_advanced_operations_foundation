# API Contract — Renegade Code Advanced Operations (v1)

Status: living document. Conventions below are **normative** for every endpoint in
`renegade_code_advanced_operations_foundation.api.v1` and
`renegade_code_depot.api.v1`. Endpoint catalogs are maintained in this file
(foundation) and mirrored per-flow in the depot repo docs.

## 1. Transport and naming

- All endpoints are Frappe whitelisted methods under a versioned namespace:
  - `POST /api/method/renegade_code_advanced_operations_foundation.api.v1.<module>.<operation>`
  - `POST /api/method/renegade_code_depot.api.v1.<module>.<operation>`
- Mutating operations are **POST only** (`@frappe.whitelist(methods=["POST"])`).
  Read operations are GET or POST.
- Request body: JSON (`Content-Type: application/json`).
- Breaking changes require a new namespace (`api.v2`); `v1` signatures are frozen
  once depot v1 ships. Additive optional fields are allowed.

## 2. Authentication

- Supported: Frappe token auth (`Authorization: token <api_key>:<api_secret>`) and
  desk session cookies. Endpoints never depend on desk-session state beyond the
  authenticated user.
- Every request runs as a real Frappe User; services resolve the acting Employee
  from the user where a performer is needed.
- Permission checks live in services (roles + company scoping), not in the UI and
  not only in the wrapper.

## 3. Response envelope (all endpoints)

Success:

```json
{
  "ok": true,
  "data": { ... },
  "meta": {
    "request_id": "r-...",
    "idempotency": "fresh | replay",
    "api_version": "v1"
  }
}
```

Failure (HTTP status conveys the class; body is always this shape, never a raw
traceback):

```json
{
  "ok": false,
  "error": {
    "code": "DEPOT_PICK_SHORT_NOT_ALLOWED",
    "message": "Human-readable, translated summary",
    "details": { "field": "...", "expected": "...", "actual": "..." }
  },
  "meta": { "request_id": "r-...", "api_version": "v1" }
}
```

Notes:
- Frappe's native `message` wrapper: our wrappers return the envelope as the method
  return value, so consumers read `response.message.ok` etc. The middleware contract
  documents this one unwrapping rule.
- `request_id` is generated per request and included in server logs for correlation.

## 4. Error codes

- Structure: `<APP>_<AREA>_<CONDITION>` in SCREAMING_SNAKE_CASE, e.g.
  `FOUNDATION_TASK_ALREADY_CLAIMED`, `DEPOT_WAVE_EMPTY`, `FOUNDATION_SCAN_UNRESOLVED`.
- Stable once published; codes are API surface. New conditions get new codes.
- Generic classes every client must handle:

| Code | HTTP | Meaning |
|---|---|---|
| `FOUNDATION_AUTH_REQUIRED` | 401 | not authenticated |
| `FOUNDATION_PERMISSION_DENIED` | 403 | authenticated, not allowed |
| `FOUNDATION_NOT_FOUND` | 404 | referenced entity missing |
| `FOUNDATION_VALIDATION_ERROR` | 417 | request shape/state invalid |
| `FOUNDATION_CONFLICT` | 409 | state changed underneath (retryable after refresh) |
| `FOUNDATION_IDEMPOTENCY_IN_FLIGHT` | 409 | same key currently processing (retry later) |
| `FOUNDATION_IDEMPOTENCY_MISMATCH` | 422 | same key, different payload |
| `FOUNDATION_INTERNAL_ERROR` | 500 | unexpected failure (logged; no details leaked) |

- Domain errors (task/HU/scan/wave/pick/...) are enumerated per endpoint in the
  catalogs and share the same envelope.

## 5. Idempotency (mutating endpoints)

- Every mutating endpoint accepts `idempotency_key` (string ≤ 120 chars, client
  generated, e.g. UUID). Strongly recommended for devices; **required** for endpoints
  marked `idem:required` in the catalog (all stock-affecting confirmations).
- Semantics:
  - First request with a key: executed; outcome (envelope + HTTP status) snapshotted.
  - Replay with same key **and same payload hash**: stored outcome returned,
    `meta.idempotency = "replay"`. Nothing re-executes.
  - Same key, different payload: `FOUNDATION_IDEMPOTENCY_MISMATCH` (422).
  - Key still executing (crash/slow first attempt): `FOUNDATION_IDEMPOTENCY_IN_FLIGHT`
    (409) — client retries with backoff.
- Scope: key is unique per (site, user, method). TTL: 48h (configurable in
  Operations Settings); expired keys are purged by a scheduled job.
- Implementation: foundation-owned store + decorator; depot endpoints get it by
  declaration, not reimplementation.

## 6. Concurrency and conflicts

- Claim-type operations (task claim, HU lock) are atomic; losing racers get
  `FOUNDATION_CONFLICT`-class codes with details naming the winner state.
- Confirmation endpoints verify current state before posting (e.g. task must be
  Claimed by caller); stale devices get a 409-class domain code and refetch.

## 7. Pagination, filtering, shapes

- List endpoints: `limit` (default 50, max 200) + `cursor` (opaque). Responses include
  `meta.next_cursor` when more data exists.
- Timestamps: ISO-8601 with timezone (site timezone on output).
- Quantities: JSON numbers with explicit `uom` fields alongside.
- Entity references: `{"doctype": ..., "name": ...}` pairs where polymorphic.

## 8. Realtime events (supervisor surfaces)

- Socketio events published by the foundation event dispatcher; event names mirror
  topic strings (`foundation.task.completed`, `depot.wave.progress`).
- Realtime is a *notification* channel: payloads are compact deltas; authoritative
  state is always refetchable via v1 endpoints. Consumers must tolerate missed events.

## 9. Endpoint catalog — foundation (maintained with implementation)

> Populated per roadmap phase; each entry documents: purpose, auth/roles, request,
> response `data`, domain error codes, idempotency class.

### 9.1 Scan
- `api.v1.scan.resolve` — resolve any barcode/GS1 scan to normalized entities.

### 9.2 Tasks
- `api.v1.tasks.claim_next` — claim next eligible task (filters: type/zone/warehouse).
- `api.v1.tasks.claim` — claim a specific task.
- `api.v1.tasks.start` / `complete` / `report_exception` / `release`.
- `api.v1.tasks.my_queue` — device work list.

### 9.3 Handling units
- `api.v1.handling_units.create` / `get` / `move` / `merge` / `split` /
  `nest` / `unnest` / `close` / `print_label`.

### 9.4 Locations
- `api.v1.locations.get` / `lookup_by_barcode` / `contents` / `set_status`.

### 9.5 Labels
- `api.v1.labels.render` — render a label from template + context.

### 9.6 Quality
- `api.v1.quality.holds.place` / `release` / `list_active`.

## 10. Endpoint catalog — depot (maintained with implementation)

> Same conventions. Planned surface (request/response schemas land with each phase):

### 10.1 `receiving`
`start_receipt`, `get_receipt`, `record_line` (scan-driven, idem:required),
`assign_to_handling_unit`, `confirm_receipt` (posts voucher, idem:required),
`list_expected` (ASNs/POs due).

### 10.2 `putaway`
`suggest_location` (strategy output), `confirm_putaway` (idem:required),
`override_location` (permission-gated).

### 10.3 `replenishment`
`demand_summary`, `confirm_replenishment` (idem:required).

### 10.4 `waves`
`plan_preview`, `create_wave`, `release_wave` (background, idem:required),
`wave_status`, `cancel_wave`.

### 10.5 `picking`
`confirm_pick` (idem:required, supports short-pick payload), `report_short`,
`skip_and_requeue`.

### 10.6 `packing`
`open_carton`, `verify_item` (scan), `close_carton` (idem:required),
`suggest_cartons`.

### 10.7 `shipping`
`stage_handling_unit` (idem:required), `create_load`, `add_to_load`,
`confirm_load` / `ship_confirm` (posts DNs, idem:required), `load_documents`.

### 10.8 `counting`
`next_count`, `submit_count` (blind-safe, idem:required), `approve_variance`,
`post_cycle` (background, idem:required).

### 10.9 `returns`
`start_return_receipt`, `record_return_line` (idem:required),
`set_disposition` (idem:required).

### 10.10 `crossdock`
`match_opportunities`, `confirm_crossdock_move` (idem:required).

### 10.11 `kitting`
`start_kitting`, `confirm_build` (posts Repack, idem:required), `confirm_dekit`.

## 11. Forward-compatibility notes (middleware & connectors)

- The middleware will consume exactly this surface; nothing session-bound, nothing
  desk-only, idempotent mutations, structured errors — already guaranteed above.
- Future machine connectors (PLC/OPC-UA/IoT) will be configured per site and will
  translate signals into these same endpoints/events; a connector registry concept is
  described in ARCHITECTURE.md §6. No connector implementation exists in v1.
