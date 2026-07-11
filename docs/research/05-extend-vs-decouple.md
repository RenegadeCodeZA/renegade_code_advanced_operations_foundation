# 05 — Extend Core vs. Decoupled Apps: architecture analysis

Discussion memo (no implementation). Decides how tightly our foundation/depot apps should bind to ERPNext v16
core doctypes. Every mechanism claim cites `path:line` relative to the `v16-src` root
(`frappe/frappe/...`, `erpnext/erpnext/...`). Companion to memos 01–04.

## 0. The question

Two poles:

- **Embed into core** — make ERPNext's own documents the execution engine: add custom fields to
  `Stock Ledger Entry` / `Bin` / `Pick List` / `Purchase Receipt`, subclass core controllers to inject WMS
  behavior, and/or use **Inventory Dimension** so the core stock ledger itself becomes bin/zone-aware. We drive
  core Pick List / PR / DN directly.
- **Decouple (current design)** — our own doctypes own physical execution (Handling Units/LPN, Bin Location,
  ASN, Wave, Load, Count, Kitting, Task engine, Scan/Label), linked *by reference* to core (Item, Warehouse, PO,
  PR, DN, SO). Core documents are the commercial/ledger truth only. Zero core-table changes; thin hooks only.

The current apps are already firmly at the decoupled pole:
`renegade_code_advanced_operations_foundation` ships modules `handling_units/`, `storage_locations/`,
`operations_tasks/`, `scan_and_label/`, `operations_quality/`; `renegade_code_depot` ships `depot_inbound`
(ASN, Depot Receipt), `depot_outbound` (Wave, Load, Pack Station), `depot_inventory` (Count, Kitting),
`depot_returns`, `depot_storage` (Item Location Assignment), `depot_control` (Dock Door) — all *custom* doctypes
with their own tables. This memo evaluates whether that is right, and exactly which seams into core we should
(and should not) use.

---

## 1. The extension seams Frappe actually provides

All of these live entirely in the custom app's `hooks.py` / modules — **no core file is ever edited** — but each
binds to a core class, method name, field, or dotted-path *by string or inheritance*, so it is upgrade-*safe* at
the file level yet *contract-coupled* at the semantic level.

### 1.1 `override_doctype_class` — replace a controller (last-wins, must subclass)

`get_controller` → `import_controller` loads the standard class, then swaps in the app's subclass
(`frappe/frappe/model/base_document.py:82,110,116-127`):
```python
class_overrides = frappe.get_hooks("override_doctype_class")
if class_overrides and class_overrides.get(doctype):
    import_path = class_overrides[doctype][-1]          # LAST app wins
    custom_class_ = getattr(custom_module, custom_classname, None)
    if not issubclass(custom_class_, class_):           # MUST subclass standard controller
        frappe.throw("... must be a subclass of ...", title="Invalid Override")
    class_ = custom_class_
```
Two apps overriding the same doctype only **warn** (install: `installer.py:301-307`; migrate:
`migrate.py:126-134`) and silently resolve last-wins; overrides do not stack (each must subclass the *standard*
class, not another override). Fragile across upgrades: if core renames the class the `issubclass` check throws;
if core changes a method signature/field the subclass loads but breaks at runtime when it calls `super()`.

### 1.2 `extend_doctype_class` — additive mixins (v16, all apps stack) — the good seam

New in v16. Unlike override, *every* app's extension class is woven into the MRO ahead of the base controller
(`frappe/frappe/model/base_document.py:190-231`):
```python
extensions = frappe.get_hooks("extend_doctype_class", {}).get(doctype)
for extension_path in reversed(extensions):
    extension_classes.append(frappe.get_attr(extension_path))
return _create_extended_class((*extension_classes, base_class))
```
Multiple apps each contribute a mixin and all participate via normal `super()` — no single winner. This is the
cleanest way to react to a core controller's lifecycle from a mixin without owning the whole class. Still
contract-coupled (a mixin that overrides `validate` and calls `super().validate()` breaks if core changes that
method), but it composes with other apps where `override_doctype_class` does not.

### 1.3 `doc_events` — hook lifecycle methods (all apps run, ordered)

Every `validate`/`on_submit`/`on_cancel`/`on_update`/`before_*`/`after_insert` goes through `run_method` →
`Document.hook` (`frappe/frappe/model/document.py:1207-1227,1594-1622`). The core method runs **first**, then each
app's handler runs in app order (doctype-specific before `"*"` wildcard):
```python
def runner(self, method, *args, **kwargs):
    add_to_return_value(self, fn(self, *args, **kwargs))   # core method first
    for f in hooks:
        add_to_return_value(self, f(self, method, *args, **kwargs))  # then each app
```
Hook table built by `get_doc_hooks` (`frappe/frappe/__init__.py:929-943`), supports tuple keys and `"*"`. This is
the lightest seam: declare `doc_events = {"Purchase Receipt": {"on_submit": "myapp.x.fn"}}` in `hooks.py`.
Breakage is silent — if core stops calling `run_method("that_stage")`, the handler simply never fires.

### 1.4 `override_whitelisted_methods` — replace a server endpoint (last-wins, string-keyed)

`execute_cmd` swaps the dotted path before dispatch (`frappe/frappe/__init__.py:1561-1564`;
`frappe/frappe/handler.py:65-86`). Keyed by the *original method's dotted string*; if core moves/renames that
method the key stops matching and the original resolution raises (`handler.py:75`).

### 1.5 Custom Field + Property Setter — schema/property overlays (survive upgrades, fail soft)

A **Custom Field** is a *row* in `tabCustom Field` (`dt` → target doctype), merged into the in-memory `Meta` at
load (`frappe/frappe/model/meta.py:404-420,175-178`) and materialized as a **real column via `ALTER TABLE` on the
core table** (`custom_field.py:208-218`; DDL `frappe/frappe/database/mariadb/schema.py:70-161`). Bulk util
`create_custom_fields({...})` is idempotent — safe to re-run every migrate (`custom_field.py:318-384`). The core
`{doctype}.json` is never touched, so custom fields ride through ERPNext upgrades.
A **Property Setter** is a pure meta overlay (make a core field `reqd`/`hidden` etc.) with no core edit
(`property_setter.py:74-100`; applied `meta.py:422-462`).

**Failure mode is soft and silent.** If core renames/removes the field a custom field's `insert_after` points at,
the field is just appended to the end of the form (`meta.py:1022-1025`) — the strict `validate_insert_after`
exists but is never called (`custom_field.py:245-255`). If core removes a field a Property Setter targets, the
override is a no-op (`meta.py:440-444`). No migrate error — the customization quietly stops behaving.

### 1.6 Inventory Dimension — the sanctioned way to make the *ledger* dimension-aware

`erpnext/erpnext/stock/doctype/inventory_dimension/inventory_dimension.py`. This is the closest core comes to
bin/zone-level stock. Configure a dimension (e.g. "Storage Bin", `reference_document` = some doctype) and on save
`add_custom_fields()` auto-creates Link custom fields on **every stock transaction child row** (Stock Entry
Detail, DN/SI Item, PR/PI Item) *and* on **`Stock Ledger Entry`** and **`Stock Closing Balance`**
(`inventory_dimension.py:206-251`, target loop `:221`). The value then flows into the SLE:
`StockController.update_inventory_dimensions` writes `sl_dict[target_fieldname]` from the row
(`stock_controller.py:1226-1275`, called `:1084`), and `stock_ledger.py:885-890` detects dimensioned SLEs
(`has_dimensions`) to branch valuation. Optional `validate_negative_stock` enforces non-negative balance per
dimension value. Server-side mandatory enforcement via `validate_inventory_dimension_mandatory`
(`stock_controller.py:1182-1195`).

Hard constraints that matter for us:
- **It ALTERs `Stock Ledger Entry`** (the hottest table in the system) plus every stock document — see §1.7.
- **The reference document cannot be Warehouse, Batch, Serial No, or Item** (`inventory_dimension.py:131-133`) —
  fine for a "Bin"/"Zone" custom doctype, but it means a dimension can't just re-point at Warehouse.
- **Config freezes once stock exists**: `do_not_update_document` throws `DoNotChangeError` if you change almost
  any field after any SLE references the dimension (`inventory_dimension.py:72-91`). Only `condition`,
  `type_of_transaction`, `fetch_from_parent`, `validate_negative_stock` stay editable. You cannot evolve the
  dimension model after go-live.
- **It does NOT make `Bin` dimension-aware.** The custom fields land on SLE and Stock Closing Balance only, never
  on `Bin` (loop is exactly `["Stock Ledger Entry", "Stock Closing Balance"]`, `:221`). `Bin` stays keyed by
  `(item_code, warehouse)`, so **projected/reserved/ordered/actual qty aggregation remains warehouse-level**. You
  get a dimension-tagged *ledger* and per-dimension negative-stock validation, but **not** bin-level availability,
  reservation, or reorder. That availability engine is still ours to build regardless.

### 1.7 Migration order & DDL cost at WMS scale

`bench migrate` runs: pre-model patches → **core `{doctype}.json` sync** (`sync.py:47-143`) → post-model patches →
`sync_fixtures` (delete+reinsert, `fixtures.py:12-44`, `import_file.py:229-238`) → `sync_customizations`
(upsert of app `custom/*.json`, `modules/utils.py:125-239`) → each app's `after_migrate` (`migrate.py:275-283,
136-203`). So app-shipped custom fields are re-asserted every migrate and self-heal.

But every custom field on a hot table is an `ALTER TABLE` liability. On MariaDB/InnoDB a nullable `ADD COLUMN` is
usually instant, but a `NOT NULL` back-fill, a type `MODIFY`, or adding a `UNIQUE`/index forces a **full table
copy + metadata lock** (`mariadb/schema.py:70-161`). Migrate deliberately caps the lock wait at 5 min and kills
idle connections to survive it (`migrate.py:220-258`). At WMS volume (`Stock Ledger Entry`, `Bin` at tens of
millions of rows) an embed-into-core approach turns routine schema changes into blocking rebuilds on the busiest
tables. A decoupled app that keeps data in its *own* tables never ALTERs core hot tables — it trades a join for
zero DDL contention.

---

## 2. What "embedding into core" would buy — and cost

| WMS need | Embed-into-core path | Verdict |
|---|---|---|
| Bin/zone-level stock | Inventory Dimension on SLE (+ custom Bin doctype as ref) | Partial: ledger becomes bin-tagged, but `Bin`/availability stays warehouse-level (§1.6); config freezes after go-live; ALTERs SLE. |
| LPN / Handling Unit | Custom fields on SLE/Serial-Batch + subclass controllers | Poor fit: LPN is a nested, mutable, cross-document aggregate — not a scalar column; would need many custom fields on hot tables. |
| Directed putaway / wave / zone picking | Subclass `PurchaseReceipt`/`PickList`, `doc_events` | Fights core: Pick List is single-warehouse, single-picker, no reservation (memo 02); we'd be overriding more than we reuse. |
| Task engine | n/a in core | Must be ours regardless. |
| Cross-links (our exec doc ↔ core ledger doc) | A few custom link fields on PR/DN/SO/Pick List | Cheap, low-risk — the one place embedding is clearly worth it. |
| React to core submit/cancel (sync/validate) | `doc_events`, `extend_doctype_class` mixin | Cheap, low-risk, composes with other apps. |

Costs of leaning on embedding for the *core execution model*: (a) DDL/lock risk on SLE/Bin (§1.7); (b) silent
soft-failures after ERPNext upgrades rename fields (§1.5); (c) `override_doctype_class` last-wins conflicts with
any client app that also overrides (§1.1); (d) Inventory Dimension config freeze kills schema evolution (§1.6);
(e) we still have to build availability/reservation/tasks anyway, so we pay the coupling without escaping the
build.

---

## 3. What the decoupled design buys — and costs

Buys: zero core `.json` edits and zero ALTER on core hot tables; upgrade-robust (our tables are ours); free schema
evolution (no `DoNotChangeError` freeze); no override-precedence collisions with client apps; independent test/CI;
clean multi-company (our doctypes carry their own `company` and reference core per company); we model LPN/bin/wave
exactly to spec instead of bending scalar columns.

Costs: (a) **dual bookkeeping** — our bin/LPN balances must reconcile to core's warehouse-level `Bin`/SLE; a
reconciliation/repost discipline is required (see memo 01/02 on repost storms). (b) **Join cost** — availability
views join our tables to core `Bin`. (c) We must *emit* core documents at commercial-truth points and keep them
coherent (DN `against_pick_list`, SO `picked_qty`, PR `received_qty`) rather than getting those rollups for free.
(d) Some core UI (core stock reports) won't see our bins without our own reports — already being addressed by
depot reports like `depot_location_utilization`.

---

## 4. Recommendation matrix

Scoring each approach 1 (poor) – 5 (excellent) against the criteria that matter for a multi-company, high-volume,
upgrade-sensitive WMS.

| Criterion | A. Full embed (core docs = engine) | B. Inventory Dimension for bins | C. Decoupled (current) | D. Decoupled + targeted seams |
|---|:--:|:--:|:--:|:--:|
| Upgrade safety (survive ERPNext bumps) | 2 | 3 | 5 | 4 |
| Migration/DDL cost on hot tables (SLE/Bin) | 1 | 2 | 5 | 5 |
| Data-model fit (LPN, bin, wave, tasks) | 2 | 2 | 5 | 5 |
| Coupling / silent-breakage risk | 2 | 3 | 5 | 4 |
| Schema evolution after go-live | 3 | 1 (freeze §1.6) | 5 | 5 |
| Bin-level availability & reservation | 2 | 2 | 5 | 5 |
| Coherence with ERPNext ledger/reports out-of-box | 5 | 4 | 3 | 4 |
| Multi-company cleanliness | 3 | 3 | 5 | 5 |
| Conflict-safety with other client apps | 2 (last-wins §1.1) | 4 | 5 | 4 |
| Dev velocity / testability | 3 | 3 | 4 | 4 |
| **Total (of 50)** | **27** | **27** | **47** | **45** |

C (pure decoupled) and D (decoupled + a few disciplined seams) are far ahead. D edges the ledger-coherence and
out-of-box-report criteria by adding *minimal* seams; C scores marginally higher on raw isolation but leaves
cross-document coherence entirely to application code.

---

## 5. Recommendation

**Keep the decoupled architecture as the backbone (C), operated as D: decoupled execution + a small, explicit,
well-guarded set of seams into core.** Concretely:

1. **Own the execution model.** LPN/Handling Unit, Bin Location, Wave, Load, Pick/Putaway tasks, Count, Kitting,
   Scan/Label stay in our doctypes/tables. This is non-negotiable given §1.6 (Inventory Dimension can't give
   bin-level availability, freezes after go-live) and §1.7 (DDL/lock risk on SLE/Bin).

2. **Emit core documents only at commercial-truth points** (receipt, transfer, delivery, return) — as memo 02
   concluded. Core stays the ledger; we never make core Pick List / PR / DN our primary execution surface.

3. **Allowed seams (low-risk, high-value):**
   - **A few custom link fields** on core docs for back-reference (e.g. our exec-doc link on PR/DN/SO/Pick List),
     shipped via app `custom/*.json` (`sync_customizations`, self-healing on migrate). Keep them on *header* or
     low-volume rows; **avoid custom fields on `Stock Ledger Entry` and `Bin`** to dodge the hot-table ALTER (§1.7).
   - **`doc_events` hooks** on core `on_submit`/`on_cancel`/`validate` to sync/validate against our execution docs
     (§1.3) — the lightest, most upgrade-tolerant seam; all apps co-exist.
   - **`extend_doctype_class` mixins** (v16) *only* where we must alter a core controller's behavior and a hook
     isn't enough — preferred over `override_doctype_class` because it composes with client apps instead of
     last-wins clobbering (§1.1 vs §1.2).

4. **Avoid:** `override_doctype_class` on stock controllers (conflict + fragility); Inventory Dimension as the
   bin-tracking mechanism (freeze + SLE ALTER + no bin-level `Bin`); any custom field on `Stock Ledger Entry` /
   `Bin`; and driving core Pick List as the picking engine.

5. **Pay the decoupling tax deliberately:** build and test the reconciliation between our bin/LPN balances and
   core warehouse-level `Bin`/SLE (memo 01/02), and own the rollup fields on core docs we emit (`received_qty`,
   `picked_qty`, `per_delivered`). This is the real cost of C/D and must be a first-class part of the design.

6. **Guardrails for whatever seams we do keep:** because every seam is contract-coupled and fails *silently* after
   a core rename (§1.5, §1.3), add upgrade smoke-tests that assert each custom field's `insert_after` target,
   each hooked method still fires, and each override subclass still subclasses the current core class — so an
   ERPNext bump surfaces breakage in CI, not in production.

### Bottom line

The instinct behind the current design is correct and the source backs it: core offers real, file-safe extension
seams, but they are semantically coupled and — for stock specifically — either too coarse (Inventory Dimension has
no bin-level `Bin`, freezes after go-live) or too costly (custom fields ALTER the hottest tables). Stay decoupled;
use only thin `doc_events`/`extend_doctype_class`/back-reference-field seams; never make core stock documents the
execution engine; and invest the saved coupling budget into ledger reconciliation and CI upgrade-smoke-tests.
