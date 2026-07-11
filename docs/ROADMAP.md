# Implementation Roadmap — Renegade Code Advanced Operations

Status: living document. Each phase ends with: clean `bench migrate`, fixtures
installed, the phase's verification flow executed against the live dev site
(`advops.localhost`), docs updated, and a conventional commit in the owning repo.
No formal automated test suite in this pass (per mission) — verification is live
and scripted.

## Phase 0 — Environment (done when marked)

Docker stack `renegadecode_advanced_operations`, bench + site `advops.localhost`
with erpnext/hrms v16 (+ SA localization coexistence verified), dev-mount mechanism
for host-side editing, helper scripts. **Verify:** site loads, migrate clean,
workers + socketio running.

## Phase 1 — Research (done when marked)

Memos in `docs/research/01..04` covering stock ledger core, transaction flows,
Frappe framework mechanics, manufacturing/HRMS touchpoints. **Verify:** memos
cite installed v16 source; design consequences extracted.

## Phase 2 — Planning artifacts

Architecture, doctype spec + ERD, API contract, this roadmap, decision log — all
current before first foundation doctype is coded. **Verify:** docs reviewed against
research; no TBD in normative sections.

---

## Foundation build

### F1 — Platform kernel
API envelope + error registry + idempotency store/decorator; event dispatcher +
`Operations Event` log; configuration framework (`Operations Settings`,
`Company Operations Profile`, strategy registry hook); role fixtures.
**Verify:** app installs + migrates on site; smoke endpoint echoes envelope; same
idempotency key replays stored response (proven with two curl calls); event emit
writes log row and hits a test subscriber; config resolution order proven
(company → site → default).

### F2 — Storage Locations
`Storage Location Type`, `Storage Location` (tree, per-warehouse, barcode,
status, capacity/temperature attributes, pick sequence), services +
`api.v1.locations`.
**Verify:** scripted hierarchy build for two companies; barcode lookup via API;
company/warehouse integrity constraints enforced.

### F3 — Handling Units
`Handling Unit Type`, `Handling Unit` (SSCC-capable identity, nesting, status),
contents tracking, movement history, merge/split/nest services,
`api.v1.handling_units`.
**Verify:** scripted lifecycle — create → fill → nest → move → split → merge →
close — with movement history complete and idempotent replays safe.

### F4 — Task engine
`Operations Task Type`, `Operations Task`, atomic claim/confirm services,
assignment strategies (manual, queue-pull; rule-based binding point),
`api.v1.tasks`.
**Verify:** two concurrent claimers race one task — exactly one wins (proven via
parallel API calls); full state-machine walk incl. exception + release; queue
filters (type/warehouse/zone) honored.

### F5 — Scan framework + Label service
GS1-128/DataMatrix parser (AIs: SSCC 00, GTIN 01/02, batch 10, expiry 17,
serial 21, qty 30/37 at minimum; FNC1/GS handling), internal resolvers (location,
HU, task, ERPNext item barcode/batch/serial), `api.v1.scan.resolve`;
`Label Template` + render service (HTML/PDF now, renderer model ZPL-ready),
camera-scan desk component.
**Verify:** fixture set of real GS1 strings parses correctly (incl. variable-length
AIs with GS separators); ambiguous/unknown scans return structured
`FOUNDATION_SCAN_UNRESOLVED`; HU + location labels render; camera component loads
on a desk page.

### F6 — Quality primitives, genealogy, performer glue
`Operational Hold` (HU/location/lot scope, reason codes, block enforcement),
inspection trigger config, custody/genealogy event capture, employee-performer
resolution service.
**Verify:** hold on HU blocks move/pick services; trigger config demands
inspection on a scripted receipt; custody trail reconstructs an HU's history;
task claim resolves Employee from session user.

---

## Depot build

### D1 — Depot platform
Depot settings + per-warehouse operating profile (WMS-managed flag, zones,
staging/dock/quarantine location bindings), depot roles, workspace shells.
**Verify:** install/migrate on site; profile resolution across two companies.

### D2 — Inbound
ASN doctype + lines; receiving services (against PO, inter-company receipt, ASN),
GS1 capture → receive-to-LPN, quality-hold receiving (inspect/release/reject via
foundation primitives), Purchase Receipt posting, receiving tasks + scan page.
**Verify:** e2e on both companies — PO → ASN → scan-receive to LPN → PR posted,
HU/location/lot truth correct; hold path blocks putaway until release; idempotent
receive confirmations.

### D3 — Directed putaway + slotting
Putaway strategy implementations (fixed location, capacity-based, velocity/ABC,
zone rules) behind the strategy registry; putaway task generation from receipts;
scan-confirmed putaway moves.
**Verify:** same receipt produces correct-but-different putaway tasks as company
config switches strategies; confirms update HU/location truth; cross-warehouse
putaway posts Stock Entry, intra-warehouse posts none.

### D4 — Replenishment
Min/max rules per pick location, demand-driven triggers (wave shortfall),
replenishment task loop; forge line-side seam documented.
**Verify:** draining a pick location below min generates the task; completion
refills; demand trigger fires from a wave with insufficient pick-face stock.

### D5 — Waves + picking
Wave planning/release (background job), allocation against available stock,
pick task generation (zone / batch / cluster strategies), pick-path sequencing,
pick-to-LPN, short-pick + exception handling, operator scan flow.
**Verify:** SOs → wave → release → claim → pick-by-scan → done, across zones;
short pick raises exception + replen demand; allocation respects holds and
company boundaries; wave progress events stream.

### D6 — Packing + shipping
Pack stations, carton suggestion strategy, scan pack-verification; staging lanes,
load building, shipping confirmation → Delivery Note posting; manifest + shipping
document prints; carrier extension points documented (no integrations).
**Verify:** picked LPNs → pack → cartons verified → staged to lane → load →
ship-confirm posts DN(s) and renders documents; e2e across both companies.

### D7 — Cycle counting
ABC count programs, count plan/task generation (background), blind + verified
counts, variance review, approval, posting via Stock Reconciliation;
location-truth reconciliation report.
**Verify:** program generates tasks by class; blind count with variance →
review → post → ERPNext balance and location truth both correct.

### D8 — Returns, kitting, cross-docking
RMA receiving + disposition (restock/hold/scrap) on quality primitives;
kit/de-kit warehouse operations (Repack-based posting); planned + opportunistic
cross-dock from receiving to outbound staging.
**Verify:** return → inspect → each disposition path e2e; kit build/break posts
correctly and moves HU truth; cross-dock receipt bypasses putaway to staging with
full traceability.

### D9 — Supervisor experience
Realtime dashboards: task board, wave progress, receiving dock status, exception
queue; reports: throughput, pick accuracy, order aging, location utilization;
workspaces wired.
**Verify:** dashboards update live (socketio) while a scripted flow runs;
reports return sane numbers from demo data.

### D10 — Demo data + final verification
Demo/sample data scripts (two companies, items incl. batch/serial/expiry SKUs,
locations, HUs, orders), operator walkthrough doc, full end-to-end mission flows:
receive → putaway → replenish → wave → pick → pack → ship; return → inspect →
restock; count → variance → post — across at least two companies on one site.
Docs currency audit; both git histories clean.

---

## Standing rules per phase

- Conventional commit(s) at phase completion minimum.
- Decision Log updated whenever a choice is made that the mission left open.
- Fixtures for schema-adjacent config (roles, custom fields, workspaces);
  patches for data migrations.
- Bulk/heavy operations always land as background jobs from day one.
- Every new endpoint enters the API contract catalog in the same phase.

---

## Status (2026-07-11)

Every phase above is COMPLETE and live-verified on `advops.localhost`:
Phase 0 (environment), Phase 1 (research memos 01-04), Phase 2 (planning docs),
F1-F6 (foundation: kernel, locations, handling units, task engine, scan+label,
quality+genealogy), D1-D10 (depot: platform, inbound, putaway, replenishment,
waves/picking, packing/shipping, counting, returns/kitting/cross-dock, supervisor
experience, demo data + two-company e2e). Verification evidence lives in the
per-phase commit messages and `renegade_code_depot/scripts/verify_*.py`.
