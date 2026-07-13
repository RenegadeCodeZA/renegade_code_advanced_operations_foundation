# Decision Log — Renegade Code Advanced Operations

A running record of every design decision and assumption made during the build that the
mission brief left open. Newest entries at the bottom. Each entry: context, decision,
reasoning, alternatives rejected.

Apps covered: `renegade_code_advanced_operations_foundation` (foundation) and
`renegade_code_depot` (depot). `renegade_code_forge` (manufacturing) is design-for-only.

---

## D-001 — New isolated Docker stack instead of reusing the stronghold environment

**Date:** 2026-07-10
**Context:** The workstation already runs two Frappe stacks: `frappe_dev` (ports
8000-8005) and `renegadecode_stronghold_south_africa` (ports 8010-8015, ERPNext v16.26.2 +
HRMS v16.12.0 + SA localization). The mission needs a dev bench for building foundation +
depot.

**Decision:** Stand up a third, fully isolated compose stack `renegadecode_advanced_operations`
on host ports 8020-8025 / 9020-9025 (container `RenegadeCode-Advanced-Operations`), modeled
on the proven stronghold compose pattern (frappe/bench image, MariaDB 11.8, dual redis,
named workspace volume).

**Reasoning:** (a) The stronghold stack is the active dev environment for a different
product; polluting its bench with two large new apps and heavy sample data risks breaking
that work. (b) An isolated stack mirrors the production deployment model — each client
gets their own bench + site. (c) The stronghold compose file is known to work on this
exact machine, so cloning the pattern is the lowest-risk path.

**Rejected:** Reusing the stronghold bench with a second site (couples two unrelated dev
efforts, shared bench app set means the SA app's `after_migrate` hooks run on every
migrate of my site — true coexistence testing is still achieved by installing the SA app
on the new bench).

## D-002 — Research performed against the stronghold bench's installed source

**Date:** 2026-07-10
**Context:** Phase 1 requires deep-diving the *installed* v16 code, but the new bench
takes ~30-60 min to build. The stronghold container already has frappe v16.25.0 /
erpnext v16.26.2 / hrms v16.12.0 installed.

**Decision:** Extract (read-only `tar` + `docker cp`) the frappe/erpnext/hrms Python +
doctype source from the stronghold container and run all Phase 1 research against that
copy in parallel with environment setup. Versions will be re-confirmed against the new
bench when it is up; any drift gets re-checked.

**Reasoning:** Same major versions, zero risk to the running stack, and it removes the
environment build from the critical path of research + planning.

## D-003 — SA localization app coexistence audit (my own inspection)

**Date:** 2026-07-10
**Context:** Mission requires personally inspecting `renegade_stronghold_south_africa`
for HRMS-related customizations before designing HRMS touchpoints.

**Findings (from `hooks.py` and `setup/*.py` on disk):**
- `doc_events`: Company (`before_validate`), Employee (`validate` — SA ID/SARS/bank
  validation), Salary Slip (`before_validate`, `validate` — SA tax patches), Sales
  Invoice (`validate`, `on_submit`), Purchase Invoice (`validate`).
- `override_whitelisted_methods`: 3 chart-of-accounts functions (accounts domain only).
- Custom fields: all prefixed `sa_*`, on Employee / Company / Salary Component / Income
  Tax Slab / Supplier / Customer; created programmatically in `after_install` /
  `after_migrate` (idempotent), **not** via fixtures.
- `doctype_js` on Employee; setup-wizard stages; SA payslip/tax-invoice print formats.
- **Zero** touchpoints on Stock, Warehouse, Item, Bin, or any WMS-relevant doctype. No
  scheduler_events, no permission hooks, no monkey-patching outside CoA resolution.

**Decision / consequences for our design:**
1. Foundation/depot add **no custom fields to Employee** (the performer link lives on our
   own Task doctype pointing *to* Employee) — no field collision surface with `sa_*`.
2. Any custom fields we do add to core doctypes are prefixed (`rcf_` foundation, `rcd_`
   depot) and delivered as fixtures, so both apps' field sets stay disjoint and auditable.
3. Our doc_events on Employee (if ever needed) are additive — Frappe runs all apps' hooks
   in install order, so their Employee.validate coexists with anything we add.
4. Their `after_migrate` setup functions run on every migrate of our site once the SA app
   is installed; they are documented idempotent, acceptable.

**Assessment:** genuinely orthogonal; coexistence is low-risk. Verified live on the dev
site during Phase 0.

## D-004 — Development mount strategy for the new apps

**Date:** 2026-07-10
**Context:** App source must be editable with native Windows tooling (the build agent
runs on the host) while the bench runs in Docker. The stronghold pattern (Windows folder
mounted RO + git-pull deploy) forces a commit/pull cycle per change — too slow for a
build of this size.

**Decision:** Bind-mount the two Windows app folders read-write into the container and
link them into `frappe-bench/apps/` (symlink preferred, direct mount fallback), so host
edits are live in the bench immediately. Python/JS hot-reload; `bench migrate` picks up
schema JSON directly. Exact mechanism confirmed during Phase 0 and recorded in the
environment report (see D-00x follow-up once Phase 0 completes).

**Reasoning:** Removes the commit/pull cycle from the inner loop of a very large build.
Git history remains on the Windows side (one repo per app), satisfying the git
requirement without coupling deploys to commits.

**Rejected:** stronghold git-pull pattern (slow inner loop); editing inside the container
via docker exec (loses native tooling, slow).

## D-005 — Two-ledger model; side-table linkage instead of Inventory Dimension (v1)

**Date:** 2026-07-10
**Context:** Research memo 01 confirms v16 has no physical-location concept in stock;
Warehouse (nested-set, leaf-only stock) is the ledger boundary; `Bin` is a balance
cache. Two sanctioned bridges exist for carrying physical detail: (a) our own side
doctypes linked by `voucher_no`/`voucher_detail_no`, (b) ERPNext `Inventory Dimension`,
which auto-adds custom fields onto SLE + all stock vouchers and can enforce
per-dimension negative stock.

**Decision:** v1 uses the **side-table model**: foundation doctypes (Storage Location,
Handling Unit, contents/movements) are the physical truth; when a commercial posting
occurs, our documents store the ERPNext voucher references. No Inventory Dimension.

**Reasoning:** (1) HU/location micro-moves inside a warehouse post no SLEs at all, so a
dimension on SLE would hold only partial truth anyway. (2) Inventory Dimension adds
columns and write overhead to the hottest table (SLE) across ALL companies/flows even
where WMS is off. (3) Dimension reference_document restrictions and warehouse-coarse
reservation don't fit HU-level truth. Documented as a revisit option if a client needs
ledger-native per-location enforcement.

**Rejected:** modeling locations as Warehouses (lft/rgt rebalance on every insert,
Bin-row explosion, leaf-only rule — memo 01 §3/4); writing SLE/Bin directly (forbidden).

## D-006 — Allocation strategy: reuse Stock Reservation Entry at warehouse level, own soft-allocation beneath

**Date:** 2026-07-10
**Context:** v16 Stock Reservation Entry (SRE) is Sales-Order-only and
warehouse-granular, but is honored by the ledger's negative-stock guard.

**Decision:** Depot wave allocation creates/uses SRE for Sales-Order-driven demand so
ERPNext availability/promising stays correct, and maintains its own finer-grained
allocation (location + handling-unit + batch/serial) in depot doctypes, kept in sync
with the SRE lifecycle. Non-SO demand (transfers, production later) uses our
soft-allocation only.

**Reasoning:** Keeps core availability semantics intact for every other ERPNext
consumer while giving the WMS the granularity core lacks. Avoids forking or
generalizing SRE (core restricts voucher types at validation).

## D-007 — Posting discipline (from memo 01)

**Date:** 2026-07-10
**Decision:** All stock effects post through standard submittable vouchers via
server-side `frappe.new_doc → insert → submit` (Stock Entry incl. two-leg transit
moves, Purchase Receipt, Delivery Note, Stock Reconciliation for counts); always
posted at "now" (no backdating — repost cost); corrections are forward-dated
adjustments; many lines batched per voucher; concurrency-aware (per item+warehouse
serialization point in stock_ledger); SBB via `SerialBatchCreation` (never legacy
serial_no/batch_no strings); Stock Settings gates (frozen dates, backdate roles)
respected by service accounts.

## D-008 — Performer pattern: Employee link + activity log rows (from memo 04)

**Date:** 2026-07-10
**Context:** Job Card (the core analog of directed work) records performers as Employee
links on time-log rows, not a header FK; Employee lives in ERPNext core (not HRMS);
HRMS shift lookup (`get_employee_shift`) is a pure query surface.

**Decision:** `Operations Task` carries a single claiming performer (Link → Employee,
resolved from `frappe.session.user`), plus an append-only activity/event trail capable
of holding per-performer records. Future shift-awareness/attendance gating are
query-time filters in assignment services (via HRMS APIs when installed); productivity
capture reads the activity trail. No schema change needed later; no custom fields on
Employee; multi-operator work lands as additional activity rows (Job Card pattern).

## D-009 — Forge integration contract: wrap, never duplicate

**Date:** 2026-07-10
**Context:** Memo 04 — Job Card already owns operation/workstation/time-logs/sequence
+ capacity checks; WO statuses are derived from submitted Stock Entries; the greedy
capacity slot-filler in core is the seam a future MES replaces.

**Decision (contract for forge, honored by foundation design now):**
1. Foundation Task references external work via polymorphic reference fields — forge
   tasks will point at Job Card / Work Order and drive core whitelisted APIs
   (start_timer / complete_job_card etc.); the Task engine never re-models operations.
2. Task status for wrapped work must be derivable/reconcilable from the wrapped
   document, mirroring how WO derives from Stock Entries — the engine exposes a
   sync-back hook per task type for this.
3. Material staging seam: staging tasks reference Work Order (Item) and emit Pick
   List / Stock Entry through the same posting services depot uses; our locations
   always reduce to an ERPNext Warehouse (line-side = location under WIP warehouse).
4. Unit-level genealogy is ours: core links consumption/production only at voucher
   level; foundation genealogy records row-level parentage keyed on
   (voucher, bundle row) — used by depot custody now, forge produced-from later.
5. Scan flows must tolerate serials pre-created as "Inactive" (WO submit) that
   activate at manufacture.

## D-010 — Outbound allocation: own allocation is authoritative; core Pick List as completion-time mirror; NO SRE in v1 (supersedes D-006)

**Date:** 2026-07-10
**Context:** Memo 02 hard facts: an SO with Stock Reservation Entries cannot be picked
(`validate_sales_order`, pick_list.py:244); a submitted Pick List with SREs becomes
immutable (`on_update_after_submit`, :343); Pick List posts no stock and holds no
reservation/lock (race windows are real); PL submit is what stamps SO
`picked_qty`/`per_picked`.

**Decision:** Depot's wave→pick→pack execution is protected exclusively by our own
allocation model (location + HU + batch/serial granularity). We do NOT create Stock
Reservation Entries in v1. At pick completion, depot creates and submits a core Pick
List as a ledger-side mirror (correct timing for SO picked-status, gives DN
`against_pick_list` linkage), then Delivery Note at ship confirmation.

**Reasoning:** SRE + Pick List are mutually hostile in core; SRE timing (only on
submitted PLs) offers no protection during the actual pick window anyway. Our
allocation must exist regardless (core has nothing at LPN/location grain).
**Consequence documented:** WMS-managed warehouses must be operated through depot;
availability defense against out-of-band ERPNext postings on those warehouses is the
negative-stock guard plus operational discipline (flagged in ARCHITECTURE §5).
**Revisit:** optional per-client SRE mode later if core relaxes the SO/PL restriction.

## D-011 — Core Putaway Rule stays unused and empty

**Date:** 2026-07-10
**Context:** `validate_putaway_capacity` activates globally the moment ONE Putaway
Rule record exists and rejects rows on (item, warehouse) capacity math it alone
understands (memo 02 §1) — it would fight depot's directed putaway.

**Decision:** Depot never creates Putaway Rule records; `apply_putaway_rule` stays
off; D1 ships a pre-flight check that raises a supervisor exception if any Putaway
Rule records exist on the site (with a report listing them).

## D-012 — Quality: quarantine locations + our holds orchestrate; core QI optional per config; RMA inspection is ours

**Date:** 2026-07-10
**Context:** Memo 02 §7-10: QI is programmatically creatable for 7 voucher types and
can hard-block submits (`action_if_quality_inspection_is_rejected="Stop"`), but has no
hold/disposition workflow; **returns bypass core QI entirely** (`validate_inspection`
skips `is_return`); rejected receipt stock values at ZERO unless Buying Settings flag
set; sales returns default into `Company.default_warehouse_for_sales_return`.

**Decision:** Foundation quality primitives (holds + triggers + disposition) are the
workflow; physical quarantine is a Storage Location/zone (optionally a dedicated
warehouse per deployment config); core QI records are created/required when
configuration says so (leveraging the Stop gate for PR-time enforcement). Depot RMA
inspection runs entirely on our primitives since core exempts returns. Receiving uses
accepted-warehouse + our quarantine locations rather than ERPNext `rejected_warehouse`
by default (zero-valuation trap); reject-disposition posts explicit moves/write-offs.

## D-013 — Physical kitting via Stock Entry Repack; Product Bundle only for sales-side packing

**Date:** 2026-07-10 — per memo 02 §11: Product Bundle parents are forced non-stock
and move no inventory; Repack is the valued physical mechanism. De-kit = reverse
Repack. Depot kitting services post Repack entries; Product Bundle explosion (Packed
Items) is respected in picking/packing when clients use it for sales kits.

## D-014 — Transfer posting map (fixed vocabulary for depot services)

**Date:** 2026-07-10 — per memos 01 §9 / 02 §15:
- Intra-warehouse physical moves: foundation-only (no ERPNext posting).
- Cross-warehouse same-company: Stock Entry Material Transfer; two-leg
  (`add_to_transit` → `make_stock_in_entry`) when transit visibility is needed.
- Intra-company "sales-like" moves: internal DN with per-item `target_warehouse`.
- Cross-company: internal DN → `make_inter_company_purchase_receipt`.
- Receiving against these = depot receiving flows on the inbound leg.

## D-015 — Shipping model is ours; link out to core at the edges

**Date:** 2026-07-10 — per memo 02 §16: core has no staging/load/manifest/dock and
Shipment parcels don't reference items/DN lines. Depot owns Staging Lane (locations),
Load, Manifest + parcel↔LPN↔DN-line mapping; posts DNs at ship-confirm and optionally
creates core Shipment records for carrier/tracking metadata. Carrier APIs stay out of
scope (extension point documented).

## D-016 — Naming: series with embedded scope; never append_number_if_name_exists

**Date:** 2026-07-10 — per memo 03: `getseries` row-locks `tabSeries` per resolved
prefix, so per-company counters = company embedded in the prefix. Foundation naming
service resolves configurable prefixes (Company Operations Profile / config values)
and calls `make_autoname`; HU internal IDs and SSCC serial counters use per-company
series rows. `append_number_if_name_exists` is banned (unlocked, races under
concurrent scan traffic).

## D-017 — Idempotency implementation mechanics

**Date:** 2026-07-10 — per memo 03: one implicit transaction per request (commit on
POST, rollback on exception). The `@idempotent` decorator INSERTs the key row first;
a concurrent duplicate blocks on the uncommitted unique index, then either hits
duplicate-key (⇒ replay/in-flight path via `for_update` read) or proceeds (first
attempt rolled back). Business failure rolls the key row back too ⇒ retry re-executes,
which is the intended failure semantic. Response snapshot written in the same txn as
the business effect ⇒ replay is always consistent. InnoDB lock-wait timeout (~50s)
bounds pathological concurrent retries; documented in API contract notes.

## D-018 — Realtime: coalesced doctype-room events, after_commit only

**Date:** 2026-07-10 — per memo 03: supervisor boards subscribe to doctype-level
rooms; the event dispatcher publishes coalesced delta payloads with
`after_commit=True`; never per-row emits in bulk operations (socket storms). Doc-room
permission gating is core-enforced server-side.

## D-019 — Labels: HTML/PDF renderer first; ZPL later via raw-printing path; we own barcode imagery

**Date:** 2026-07-10 — per memo 03: core has raw_printing Jinja→ZPL rendering but no
server-side raw-socket delivery and no barcode image generation. v1 ships the HTML/PDF
renderer with barcode/QR images generated by `python-barcode` + `qrcode` (pip deps of
foundation, declared in pyproject). The Label Template renderer registry gains a ZPL
renderer later (plus TCP:9100 delivery in middleware/connector scope — out of v1).

## Phase 1 closure note

All four research memos delivered (01 stock ledger core, 02 transaction flows,
03 frappe framework, 04 manufacturing/HRMS) — fully cited against the installed
v16.25.0/v16.26.2/v16.12.0 source. Doctype specs and architecture reconciled against
them (D-005…D-019).

## D-020 — MariaDB snapshot isolation: conditional updates must treat error 1020 as "lost the race"

**Date:** 2026-07-10
**Context:** MariaDB ≥ 11.6 defaults `innodb_snapshot_isolation=ON`. Discovered live
during F4 verification: when two transactions race a compare-and-set UPDATE on the
same task row, the loser's UPDATE aborts with error 1020 ("Record has changed since
last read", mapped by frappe to `QueryDeadlockError`) and MariaDB **implicitly rolls
back the loser's entire transaction — savepoints included** (deadlock semantics),
instead of the traditional lock-wait-then-match-zero-rows behavior.

**Decision:** The task engine's `_conditional_update` catches `QueryDeadlockError`
and returns False (= lost the race); callers then re-read in a fresh transaction and
raise the domain conflict code. Any future compare-and-set in these apps must follow
the same pattern; never assume savepoints survive a 1020/1213.

**Verified:** concurrent HTTP claim race — winner `ok:true`, loser
`FOUNDATION_TASK_ALREADY_CLAIMED` (409), no internal errors.

## D-021 — Dev-loop caveat: web workers don't hot-reload through the Windows bind-mount

**Date:** 2026-07-10 — werkzeug's inotify watcher can't see file changes on the
bind-mounted Windows folders, so WEB-request code keeps running stale modules until
`stop-bench + start-bench`. `bench execute`/`console`/`migrate` spawn fresh processes
and always see current code. Recorded in ENVIRONMENT.md; not a production concern
(production deploys restart workers).

## D-022 — Receipt serial/batch posting via `use_serial_batch_fields`

**Date:** 2026-07-10
**Context:** v16 vouchers accept serial/batch either as a pre-built Serial and Batch
Bundle or via `use_serial_batch_fields=1` + batch_no/serial_no on the item row, which
core converts into a bundle on submit (official compatibility path, visible in the UI).
Building bundles directly with `SerialBatchCreation` pre-insert requires voucher
back-linking gymnastics.

**Decision:** Depot receiving creates Batch docs explicitly at confirm time (so HU
contents can reference them), then posts Purchase Receipts with
`use_serial_batch_fields=1` and the batch/serial values on the rows — core builds the
inward bundles on submit. Outbound DNs at ship-confirm use the same mechanism with the
exact batch/serial from Wave Allocations. Revisit to direct SBB construction only if a
profiling need appears; the ledger outcome (bundles, SLEs) is identical.

## D-023 — Cross-dock ↔ wave seam (v1 boundary)

**Date:** 2026-07-11
**Context:** Opportunistic cross-dock claims receipt HUs for open SO demand and moves
them to staging; wave allocation deliberately excludes staging locations. During the
two-company e2e this interplay starved a wave when cross-dock was left enabled on a
warehouse whose demo scenario expected pick-from-stock.

**Decision:** v1 keeps the two paths disjoint and explicit: stock claimed by a
cross-dock directive ships via its directive/load path; wave allocation never sees
staging. The opportunistic matcher additionally skips ship-blocked (held) HUs. The
config key `depot.crossdock.opportunistic` defaults to false and is a deliberate
per-warehouse opt-in. Documented in the operator walkthrough; a future enhancement can
teach wave allocation to consume matched directives (directive-aware allocation) —
schema already carries everything needed (directive links SO + HU).

## D-024 — e2e verification outcomes (mission gate)

**Date:** 2026-07-11 — the full flow (receive incl. batch+expiry+serials, QA
hold/release via trigger rules, directed putaway, min/max replenishment, wave →
pick-to-LPN, pack verification, staging, load, ship-confirm with DN + Pick List
mirror + manifest, RMA restock, blind count → variance → Stock Reconciliation)
ran green on BOTH companies of one site (scripts: demo_data, verify_e2e,
rtc_flow_only). Location-vs-ledger reconciliation reported zero mismatches for the
demo items in both warehouses. Two defects found & fixed on the way: `set_config`
missed warehouse-scoped rows (company normalization) and a MariaDB reserved-word
alias in the pick-accuracy report.

## Mission closure note

All roadmap phases F1-F6 and D1-D10 are implemented, live-verified, and committed.
Out-of-scope items per mission (forge, middleware, carrier APIs, PLC/IoT, HRMS
shift/attendance, offline sync, automated test suite) remain documented extension
points only. This log holds every open decision made during the build.

## D-025 — Extend vs decouple: keep decoupled; breadcrumb hybrid approved (not yet built)

**Date:** 2026-07-11
**Context:** Deep re-analysis of whether to embed into ERPNext core rather than run
parallel doctypes (two independent source-cited reviews — memo 05). Prompted by a
preference to avoid parallel processes and by the "Bin" terminology work.

**Decision:**
1. **Keep the current decoupled design** as primary (own execution/physical doctypes;
   post to core through public documents). Both reviews scored it decisively highest on
   upgrade-safety, DDL cost, data-model fit, and bin-level availability.
2. **Reject** full embed via `extend_doctype_class`/`override_doctype_class` on stock
   controllers, driving core Pick List as the engine, and Warehouse-as-location-tree —
   all weld us to internals or lose the generality forge needs.
3. **Approved but NOT yet implemented — optional breadcrumb hybrid:** thin
   `storage_location` + `handling_unit` custom Link fields on transaction *line*
   doctypes only (Purchase Receipt Item, Delivery Note Item, Stock Entry Detail, Pick
   List Item) — **never on Stock Ledger Entry or Bin**. They auto-propagate through
   `get_mapped_doc` (mapper.py:197-202), letting a core Delivery Note show which
   bin/LPN it shipped from with zero controller coupling. Must ship via `custom/*.json`
   and be guarded by an upgrade smoke-test (custom fields fail *silently* if core
   renames an anchor field — meta.py:1022-1025/440-444). Awaiting user go-ahead.
4. **Reserved escalation:** promote `handling_unit` alone to an ERPNext Inventory
   Dimension with `validate_negative_stock` *only* if ledger-enforced HU-level
   availability is ever required — accepting indexed columns on SLE. This refines
   **D-005** (which rejected Inventory Dimension as the *primary* location model — still
   correct): side-tables stay primary; the default bridge is the custom-field
   breadcrumb, not the dimension.

**Guardrail policy (adopted regardless):** keep reconciling bin/LPN truth to core Bin/
SLE (Location-Ledger Reconciliation report), keep owning rollup fields on emitted core
docs, and add CI upgrade smoke-tests for every core seam (hooked methods, custom-field
anchors, mixins) so an ERPNext bump fails CI, not production.

**Full analysis:** `docs/research/05-extend-vs-decouple-analysis.md`.

## D-026 — Forge owns scheduling by disabling core capacity planning (not forking it)

**Date:** 2026-07-13
**Context:** Building renegade_code_forge (MES). ERPNext has no finite-capacity
scheduler — only greedy forward slot-filling inside `Work Order.create_job_card`,
gated by Manufacturing Settings `disable_capacity_planning` / `capacity_planning_for_days`
(memo 04 §A3, memo 06). Forge must own scheduling without forking the Work Order or
Job Card controllers.

**Decision:** On install/enable, forge sets Manufacturing Settings
`disable_capacity_planning = 1` (guarded by a Forge Settings toggle
`manage_capacity_planning`). Core then creates Job Cards at WO submit **without**
greedy time-slotting; forge's scheduler writes the schedule onto those Job Cards
(workstation, expected start/end, scheduled_time_logs) and onto Work Order Operation
rows. This replaces core scheduling behaviour purely through a sanctioned setting —
zero controller fork. Scheduling itself is a foundation-registered strategy
(`finite_capacity` | `priority_dispatch`), configurable per site/company/work-center.

**Rejected:** overriding `create_job_card` (welds to controller internals — cf. D-025
extend analysis); letting core greedy-schedule then re-scheduling (double work + fights
core's own overlap checks).

## D-027 — Forge wraps Work Order + Job Card; Production Run / Scheduled Operation are coordinators, not copies

**Date:** 2026-07-13
**Context:** D-009 contract. Work Order status is derived from Stock Entries; Job Card
status from time logs; both refuse hand-set status.

**Decision:** Forge adds NO doctype that duplicates Work Order or Job Card fields.
`Production Run` is a thin per-Work-Order cockpit that references the WO for all real
data and holds only forge-side execution state (staging status, manufacture entry ref,
operation rollup). `Scheduled Operation` holds the schedule/dispatch placement and
links to the Work Order Operation row and the Job Card. Execution drives the Job Card's
own whitelisted API (`make_time_log` / `complete_job_card`); a foundation task
sync-back handler keeps the forge Task and the Job Card in lockstep, both derivable
from the same events (preserves core's derived-status discipline, D-009 #2).

## D-028 — Forge↔Depot integration is soft and feature-detected (staging + FG putaway)

**Date:** 2026-07-13
**Context:** Platform law: no hard dependency in either direction between depot and
forge. Both may run together or independently.

**Decision:** Forge depends on foundation only. It detects depot via
`frappe.get_installed_apps()` / guarded import (memo 06 §8). When depot is present,
material staging routes through depot's directed move/pick services and finished goods
flow into depot putaway; the forge↔depot line-side replenishment seam (foundation
ARCHITECTURE §7) activates. When depot is absent, forge stages with a plain Stock Entry
(`Material Transfer for Manufacture`) or a Pick List from the Work Order, and produces
FG into the FG warehouse directly. Staging strategy `Auto` resolves to `depot_directed`
if depot is installed, else `direct_transfer`. Verified both modes in F7.

## D-029 — Manufacture posting via core make_stock_entry; unit-level genealogy is ours

**Date:** 2026-07-13
**Context:** Memo 04 §A5 / memo 06 §6-7: one Manufacture Stock Entry carries consumed
(`is_finished_item=0`) + produced (`is_finished_item=1`) rows, each with its own Serial
and Batch Bundle; core keeps only voucher-level genealogy (Serial No.work_order,
Batch.reference_name) — no unit-to-unit edges.

**Decision:** Forge posts manufacture through the core module function
`make_stock_entry(work_order, "Manufacture", qty)` → insert → submit (respecting
backflush policy, skip_transfer, pre-created Inactive serials). Immediately after
submit, forge reads the consumed and produced bundle rows off the Stock Entry and writes
foundation `Item Genealogy Edge` rows for the exact unit-level consumed-into /
produced-from parentage — additive, keyed on (Stock Entry, bundle row), never a fork.
