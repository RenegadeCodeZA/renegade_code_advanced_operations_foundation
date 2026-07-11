# 05 — Extend Core vs Decouple (ERPNext v16.26.2 / Frappe v16.25.0)

Analysis memo. The question: **should the WMS EMBED into core ERPNext doctypes (extend/override classes,
Inventory Dimension, custom fields, drive core Pick List) instead of running parallel new doctypes?**
This is analysis only — nothing here changes code. Every mechanism claim cites read source.

Citation convention (matches memos 01/03): `frappe/…` = `.../v16-src/frappe/frappe/…`,
`erpnext/…` = `.../v16-src/erpnext/erpnext/…`. Line numbers are exact for the read tarball
(ERPNext 16.26.2, Frappe 16.25.0).

Prior decisions this memo re-examines: **D-005** (rejected Inventory Dimension in favour of side-tables),
**D-010** (built Wave Allocation instead of Stock Reservation Entry). See also memo 01 §4 (Warehouse),
§7 (SRE), §12 (extension surface), and memo 03 §4.4 (extend vs override).

---

## 1. `extend_doctype_class` vs `override_doctype_class` — exact semantics

Both hooks are resolved inside a single function: `import_controller(doctype)`
(`frappe/model/base_document.py:97-140`), called once per doctype per site and cached in
`frappe.controllers[site]` by `get_controller` (`base_document.py:90-94`). The resolution order inside
`import_controller` is: load the standard class → **apply `override_doctype_class`** → **apply
`extend_doctype_class`** → return. So an override and an extension can both apply to the same doctype;
the extension mixes on top of whatever the override produced (`base_document.py:110-140`).

### 1.1 `override_doctype_class` — REPLACE, last-app-wins, must subclass
```python
# base_document.py:110-127
class_overrides = frappe.get_hooks("override_doctype_class")
...
if class_overrides and class_overrides.get(doctype):
    import_path = class_overrides[doctype][-1]          # <-- [-1] = LAST app wins
    ...
    if not issubclass(custom_class_, class_):
        frappe.throw(f"{doctype}: {import_path} must be a subclass of {original_class_path}",
                     title=_("Invalid Override"))        # <-- hard requirement
    class_ = custom_class_
```
- **Last-wins**: `class_overrides[doctype][-1]` takes only the last entry. `get_hooks` merges all apps'
  values into one list in installed-apps order, so **the last-installed app that overrides the doctype
  wins and every earlier override is silently dropped** (`base_document.py:117`).
- **Must be a subclass** of the standard controller or Frappe throws `Invalid Override`
  (`base_document.py:121-126`).
- **Two apps overriding the same doctype is a real conflict**: `install_app` emits only a yellow warning,
  it does *not* block — `"App {name} overrides a doctype that is already overridden by another app."`
  (`frappe/installer.py:301-307`). The loser's behaviour just disappears. There is no composition.
- Used in practice by first-party apps: **HRMS overrides Employee, Timesheet, Payment Entry, Project**
  (`hrms/hooks.py:151-156`). So if we override, say, `Delivery Note`, and a future HRMS/regional/other app
  also overrides it, whoever installs last wins — a live risk on a multi-app bench.

### 1.2 `extend_doctype_class` — MIX, composes across ALL apps (MRO)
```python
# base_document.py:179-208  (_get_extended_class)
extensions = frappe.get_hooks("extend_doctype_class", {}).get(doctype)
if not extensions:
    return base_class
extension_classes = []
for extension_path in reversed(extensions):            # <-- REVERSED
    extension_classes.append(frappe.get_attr(extension_path))
return _create_extended_class((*extension_classes, base_class))   # extensions first, base last
```
`_create_extended_class` builds `type(f"Extended{name}", (ext…, base), {...})` and is `@functools.cache`d
(`base_document.py:211-231`).
- **Composes, does NOT replace.** Every app that lists an extension for the doctype contributes a class;
  they are ALL mixed into the MRO (extensions first, standard controller last). This is **cooperative
  multiple inheritance** — methods can call `super()` to chain through every app's extension and finally
  the base. **Two (or ten) apps can all extend the same doctype** with no single-winner conflict.
- **MRO order**: extensions are applied `reversed()`, so within the merged hook list the **later-listed
  (later-installed app) extension ends up FIRST in the MRO** and wins method resolution, while `super()`
  still reaches the earlier apps and the base. Confirmed by the framework's own test: extensions `[A, B]`
  produce MRO `ExtendedToDo → B → A → ToDo`, asserting `idx(B) < idx(A) < idx(ToDo)`
  (`frappe/tests/test_base_document.py:78-89`); an extension can override a base method (e.g. `validate`)
  and still be reached via MRO (`test_base_document.py:91-124`).
- **No subclass requirement** — an extension is any class; it is mixed, not required to inherit the base.
- An invalid extension path raises `ImportError` naming the path (`base_document.py:199-202`;
  test `test_base_document.py:126-145`). Instances remain picklable via a generated `__reduce__`
  (`base_document.py:76-79, 228`).
- Used in practice: **ERPNext extends `Address`** → `erpnext.accounts.custom.address.ERPNextAddress`
  (`erpnext/hooks.py:56`).

### 1.3 The one-line takeaway for topic 1
`extend_doctype_class` is the **multi-app-safe** embedding mechanism (composition via MRO, cooperative
`super()`), whereas `override_doctype_class` is **last-wins and mutually exclusive** across apps. If we
ever must inject controller behaviour into a core stock doctype, `extend_doctype_class` is strictly safer
than override. **But both weld us to the base controller's internal method names and call order** — see §6.

---

## 2. Inventory Dimension — the sanctioned "add a tracking dimension to the ledger" mechanism

Source: `erpnext/stock/doctype/inventory_dimension/inventory_dimension.py` (516 lines, read in full).
This is the **only** core-supported way to push a custom value (e.g. our Storage Location or Handling Unit)
onto the Stock Ledger Entry and the stock vouchers without forking core.

### 2.1 What it does — auto-creates Custom Fields, flows the value into the SLE
- On `on_update` it calls `add_custom_fields()` (`inventory_dimension.py:142-143`). That method builds a
  Link field (options = the dimension's `reference_document`) and injects it via the idempotent
  `create_custom_fields` (`inventory_dimension.py:206-251`, `frappe.custom...create_custom_fields` import
  at `:6`).
- Targets: the transaction **child rows** (Stock Entry Detail, Delivery Note Item, Sales Invoice Item,
  Purchase Receipt Item, Purchase Invoice Item, and — with `apply_to_all_doctypes` — every stock document
  from `get_inventory_documents`), **plus `Stock Ledger Entry` and `Stock Closing Balance`**
  (`inventory_dimension.py:221-229`). The SLE field is a **copy of the source Link field, which carries
  `search_index=1`** (`inventory_dimension.py:181-189`, copied at `:227-229`) — i.e. **one nullable Link
  column + one secondary index is added to `tabStock Ledger Entry` per dimension, globally.**
- The value flows child-row → SLE at posting time in `StockController.update_inventory_dimensions`
  (`erpnext/controllers/stock_controller.py:1226-1310`), called from `get_sl_entries`
  (`stock_controller.py:1084`): it copies `row.get(source_fieldname)` into
  `sl_dict[target_fieldname]`, with transfer-field handling for internal transfers
  (`stock_controller.py:1271-1294`).

### 2.2 Per-dimension negative stock — optional, but it is an ad-hoc aggregate, not a maintained balance
If the dimension's `validate_negative_stock` flag is set, each outgoing SLE runs
`validate_inventory_dimension_negative_stock` at submit
(`erpnext/stock/doctype/stock_ledger_entry/stock_ledger_entry.py:100, 107-142`):
```python
# stock_ledger_entry.py:122-142  (get_available_qty_after_prev_transaction)
frappe.qb.from_(sle).select(Sum(sle.actual_qty)).where(
    (sle.item_code == self.item_code) & (sle.warehouse == self.warehouse)
    & (sle.posting_datetime < self.posting_datetime)
    & (sle.company == self.company) & (sle.is_cancelled == 0)
)
# ...then for each dimension: .where(sle[dimension] == dimension_value)
```
This is a **fresh `SUM(actual_qty)` scan of prior SLEs filtered by item+warehouse+company+dimension on
every outgoing posting** — it is **not** a maintained running balance. Two consequences:
1. **There is no per-dimension `Bin`.** The maintained balance cache (`update_entries_after`,
   `qty_after_transaction`, `Bin.actual_qty`) is keyed on **(item_code, warehouse) only**; the dimension
   never partitions the balance chain. In `update_entries_after`, `has_dimensions` merely disables the
   Stock-Reconciliation qty-reset shortcut (`erpnext/stock/stock_ledger.py:885-917`) — it does not create
   a dimension-keyed balance.
2. **Availability "by dimension" therefore costs an aggregate SUM query every time**, and every negative-
   stock-guarded outgoing posting pays that SUM. The `search_index` on the SLE column keeps it from being a
   full scan, but it is still O(matching history) per posting, on the hot table.

### 2.3 Hard limits
- **`reference_document` cannot be a child table, and cannot be Batch, Serial No, Warehouse, or Item**
  (`inventory_dimension.py:126-133`). It **can** be a normal custom doctype — so **our `Storage Location`
  and `Handling Unit` doctypes are legal dimension targets.** (Warehouse being illegal is aligned with our
  design anyway — Warehouse stays the ledger boundary, memo 01 §4.)
- **Pick List Item is explicitly excluded** from getting a dimension field, along with Serial and Batch
  Bundle/Entry and Maintenance Visit Purpose (`inventory_dimension.py:232-237`). So Inventory Dimension
  **cannot** carry location/HU onto a Pick List row — it does not integrate with the pick document at all.
- **Config freezes once stock exists**: after any non-cancelled SLE carries the dimension,
  `do_not_update_document` blocks editing everything except a whitelist
  (`fetch_from_parent`, `type_of_transaction`, `condition`, `validate_negative_stock`)
  (`inventory_dimension.py:72-91`). You cannot repoint or rename a live dimension.
- One dimension = **one flat Link value per SLE**. It cannot express an HU that *contains* multiple
  item/batches, HU nesting, HU lifecycle/status, location capacity/attributes, or zone/aisle/path. It is a
  tag, not a model.

### 2.4 Could it let us DROP side-tables? Cost quantified
- It could carry **Storage Location** and/or **Handling Unit** as a native SLE dimension and give
  **optional per-dimension negative-stock enforcement** — that is genuinely more than a pure side-table
  gives, because the ledger itself would refuse to over-issue a specific bin/LPN.
- **But it cannot replace the side-tables**, because the side-tables model things the dimension cannot: HU
  contents/nesting/status, location capacity/zone/path, and a maintained per-location balance (the
  dimension gives none — every by-location availability is an aggregate SUM). It also **cannot touch Pick
  List** (§2.3), which is where much of our execution truth lives.
- **Global cost if adopted for both**: **2 nullable indexed Link columns on `tabStock Ledger Entry`**
  (the hottest, most write-locked table in the system — memo 01 §11) applied to *every* SLE row on the
  site including non-WMS stock, **plus** a `SUM` scan per guarded outgoing posting. On a site posting
  thousands of SLEs/day this is a permanent tax on the write path and index size for a capability we only
  partially need.

**Verdict preview**: Inventory Dimension is *adoptable-partially* — as an **optional native enforcement
layer for Handling-Unit-level negative stock on hot SKUs**, not as a replacement for the side-tables. It
does not let us drop Storage Location / Handling Unit / Wave Allocation.

---

## 3. Custom Fields on core stock doctypes — cheap, safe, and well-defined propagation

### 3.1 What core does with extra fields on child rows through the mappers
The `make_*` document builders (`create_delivery_note`, `make_stock_entry`, etc.) all run through
`frappe.model.mapper.get_mapped_doc` → `map_doc` → `map_fields` (`frappe/model/mapper.py:50-235`). The
field-copy loop is **target-driven, same-fieldname**:
```python
# mapper.py:197-202
for df in target_doc.meta.get("fields"):
    if df.fieldname not in no_copy_fields:
        val = source_doc.get(df.fieldname)
        if val not in (None, ""):
            target_doc.set(df.fieldname, val)
```
`no_copy_fields` excludes fields with `no_copy=1`, table fields, `default_fields`, `child_table_fields`,
and `field_no_map` (`mapper.py:184-195`). Therefore:

> **A custom field is copied automatically through any `get_mapped_doc` mapper if and only if a field of
> the same name exists on the *target* child doctype and it is not marked `no_copy`.** A custom field
> present only on the source is NOT copied (the loop iterates target fields).

Custom fields default to `no_copy = 0`, so a plain `storage_location`/`handling_unit` custom field added to
**both** `Pick List Item` and `Delivery Note Item` (and `Stock Entry Detail`, `Purchase Receipt Item`, …)
**propagates for free** through `create_delivery_note`/`create_stock_entry`. This is the exact substrate the
hybrid in the final section relies on.

### 3.2 Through submit, and through the SLE / bundle
- **Through submit**: a custom field on a child row is just a column on the child table; it is persisted on
  insert and preserved across `submit`/`on_update_after_submit` like any field. Nothing special needed.
- **To the SLE**: a **plain** custom field does **not** reach the Stock Ledger Entry. `get_sl_entries`
  only stamps the known SLE fields (memo 01 §1.1) plus registered **Inventory Dimensions** (§2.1). So if
  we want the value *on the ledger row*, that is the Inventory-Dimension path (§2), with its costs. If we
  only want it *on the voucher* (which is enough to answer "which bin/LPN did this DN ship from?"), a plain
  custom field on the voucher child row suffices and is free.
- **Through the Serial and Batch Bundle**: the bundle is built from explicit `SerialBatchCreation` kwargs
  (memo 01 §8), so a custom voucher-row field is **not** auto-carried into the bundle — irrelevant for
  traceability since the voucher row already holds it.

### 3.3 Cost
Near zero. `create_custom_fields` is idempotent (skip/upsert) and reviewable in an install/after-migrate
hook (memo 03 §10.2, `frappe/custom/doctype/custom_field/custom_field.py:297-384`); each field is one
nullable column on a child table (not the SLE), no controller coupling, no negative-stock math, no repost
interaction. This is the cheapest and most upgrade-safe embedding of all the options.

---

## 4. "Make the core Pick List BE our pick task" — read of `pick_list.py` (1780 lines)

`class PickList(TransactionBase)` is submittable (`erpnext/stock/doctype/pick_list/pick_list.py:46`); its
`locations` child (Pick List Item) carries `item_code, warehouse, qty, stock_qty, picked_qty, batch_no,
serial_no, sales_order/sales_order_item, material_request_item, serial_and_batch_bundle`. It already knows
how to compute locations, hold picked_qty, update the SO, and map to a Delivery Note / Stock Entry. On the
surface it looks like our pick task. What breaks when you try to make it the driver:

### 4.1 The SO-reserved-stock exclusion is a HARD BLOCK, not a soft subtraction
```python
# pick_list.py:244-262  (validate_sales_order, called from before_submit :240-241)
if self.purpose != "Delivery": return
for so in so_list:
    for item in frappe.get_doc("Sales Order", so).items:
        if item.stock_reserved_qty > 0:
            frappe.throw("Cannot create a pick list for Sales Order {0} because it has reserved stock. "
                         "Please unreserve the stock ... to create a pick list.")
```
**Core refuses to submit a Delivery Pick List for any Sales Order that has Stock Reservation Entries.**
Pick List and SRE are mutually exclusive by design. This collides directly with **D-010**: our Wave
Allocation *is* our reservation. If we drove core Pick List for SO-backed picks and also wanted SRE-style
availability protection, we would have to choose one — and core forbids having both on the same SO.

### 4.2 Availability is warehouse-granular, Bin-based, and has no zone/cluster/path
The non-serial/batch location query reads **`Bin.actual_qty > 0` ordered by `Bin.creation`**
(`pick_list.py:1259-1285`), filtered only by warehouse membership and rejected-warehouse exclusion. There
is **one warehouse per location row** (validated in `validate_warehouses`, `pick_list.py:169-192`) and
**no zone, cluster, aisle, bin-sequence, or pick-path field anywhere** on Pick List Item. Pick order is
"warehouse creation order", not a route. Everything our WMS exists to add — sub-warehouse location, HU,
path optimisation — is absent and cannot be expressed on the row without custom fields, and even then core
does nothing with them.

### 4.3 Post-submit immutability when reserved; fragile re-derivation otherwise
`on_update_after_submit` throws if the Pick List has its own SREs
(`pick_list.py:343-348`). A submitted Pick List *without* SREs can be edited, but re-running
`set_item_locations` on update-after-submit resets rows and has special "empty table" handling with a red
"Out of Stock" msgprint (`pick_list.py:552-637`). Driving live pick progress through repeated
update-after-submit against this reset logic is brittle.

### 4.4 Parallel-pick race window
Availability is read from `Bin.actual_qty` **without `FOR UPDATE`** (`pick_list.py:1266-1283`). The only
cross-pick-list adjustment is `_get_pick_list_items`, which subtracts qty from **submitted** pick lists
with `picked_qty > 0` (`pick_list.py:724-834`, esp. `:795-834`); two *draft* pick lists being generated
concurrently for the same Bin each read the same `actual_qty` and neither sees the other. The `"Other Pick
Lists exist"` message is informational only (`pick_list.py:1082-1087`). **The over-allocation only
surfaces at Delivery Note submit via the SLE negative-stock guard** — i.e. late, at post time, not at pick
planning. Our wave engine needs a hard soft-allocation ledger (Wave Allocation, D-010); core Pick List
does not provide one.

### 4.5 Is there a middle path? "Pick List as the record, our engine as the driver"
Yes, and it is worth noting: Pick List is a fine **output/mirror** document. Our task engine can *produce*
a Pick List (its `create_delivery`/`create_delivery_note`/`create_stock_entry` mappers,
`pick_list.py:1288-1341`, are convenient DN/SE builders), and custom fields on Pick List Item (§3) can
record which location/HU each line came from. What it **cannot** be is the *source of truth for execution*:
it lacks zone/path/HU modelling (§4.2), it blocks reserved SOs (§4.1), it has no hard parallel-pick
allocation (§4.4), and its post-submit surface is immutable-when-reserved / fragile-otherwise (§4.3).
**Keep Operations Task + Wave Allocation as the driver; optionally emit a Pick List as a mirror** (this is
already the current design's "auto-created Pick List mirror").

---

## 5. Extending Warehouse to be the location tree — re-verified, with write-amplification quantified

Warehouse is `class Warehouse(NestedSet)` with `lft/rgt`, `parent_warehouse`, company-suffixed naming, and
leaf-only stock (memo 01 §4, `erpnext/stock/doctype/warehouse/warehouse.py`). Modelling shelves/slots as
warehouses fails on four counted grounds:

1. **Nested-set insert is O(N) write-amplified and lock-heavy.** Creating one leaf under a parent runs, in
   `frappe/utils/nestedset.py:67-97`:
   ```python
   left, right = frappe.db.get_value(doctype, {"name": parent}, ["lft","rgt"], for_update=True)  # :77 LOCK parent
   frappe.qb.update(Table).set(Table.rgt, Table.rgt + 2).where(Table.rgt >= right).run()          # :90
   frappe.qb.update(Table).set(Table.lft, Table.lft + 2).where(Table.lft >= right).run()          # :91
   ```
   Every node to the "right" of the insertion point — on average **~N/2 of all warehouse rows** — is
   UPDATEd for a single shelf insert, while the parent row is held `FOR UPDATE`. Provisioning a warehouse
   with S shelves is therefore **O(S²) total row writes** and serialises all concurrent shelf creation on
   the ancestor lock. Re-parenting a subtree is worse (double-negate-and-shift, `nestedset.py:100-165`).
2. **Bin explosion.** `Bin` is unique per `(item_code, warehouse)` (memo 01 §3). If S shelves are
   warehouses and I items can occupy any shelf, the Bin table trends toward **I × S rows per company**, and
   every posting still takes the per-`(item,warehouse)` SLE row lock (memo 01 §11) — now fragmented across
   thousands of tiny shelf-warehouses.
3. **Leaf-only stock rule** means a rack that is both a location *and* a parent of slots cannot hold stock
   (group warehouses are blocked from SLEs, memo 01 §4). Physical racks are routinely both.
4. **Company-scoping**: warehouses are named `<name> - <abbr>` and are per-company (memo 01 §4), so a shared
   physical shelf serving two companies needs two warehouse rows and two Bin lineages.

**Confirmed: Warehouse stays the ledger boundary; physical locations live in our side doctypes beneath a
leaf warehouse.** (No change to memo 01 §4 / the current design.)

---

## 6. Upgrade fragility per embedding option (16.26 → 16.27 blast radius)

The question is *what does a core minor bump touch, and does it touch what we welded to.*

| Option | What it couples to | Blast radius on a minor bump | Rating |
|---|---|---|---|
| **`override_doctype_class`** on a stock controller | The base controller's **internal method names, signatures, and call order**, via subclassing + `super()` | Any core refactor of a private/validate/submit method silently changes or breaks our subclass; also last-wins conflict with any other app that overrides the same doctype (`installer.py:301-307`). Highest coupling. | **Low** |
| **`extend_doctype_class`** on a stock controller | Same internal methods via MRO/`super()`; multi-app-safe but still internal | Same signature/order fragility as override (MRO can't save you if core renames the method you override), but no cross-app winner-loser. | **Low–Med** |
| **Inventory Dimension** | A **public, documented doctype API** (custom fields + `update_inventory_dimensions` + a negative-stock hook) | Additive schema; core maintains the mechanism itself. Risk is behavioural (valuation/negative-stock edge cases around dimensions) and the frozen-once-stock-exists rule (`inventory_dimension.py:72-91`). No controller subclassing. | **High** |
| **Custom fields on core child rows** | Field names only; propagation is generic (`mapper.py:197-202`) | Purely additive columns; idempotent sync on migrate (memo 03 §10.2). Only breaks if core deletes/renames the *host* child doctype — rare in a minor. | **High** |
| **Drive core Pick List** | Pick List's `validate_sales_order`, `set_item_locations`, `on_update_after_submit`, status_updater, and mappers | These are frequently-touched controller internals (the reserved-stock block, the locations reset logic). A minor that adjusts pick behaviour lands directly on our critical path. | **Low–Med** |
| **Fully decoupled side-tables + post via sanctioned vouchers** | The **public posting API** (Stock Entry / DN / PR / Stock Reconciliation) and read APIs (Bin, `get_stock_balance`) | Core keeps these stable across minors by contract (memo 01/02). Our schema is ours. | **High** |

**Rule of thumb**: schema-additive embeddings (custom fields, Inventory Dimension) ride public surfaces and
survive minor bumps; class-level embeddings (override/extend controllers, driving Pick List internals) weld
us to internals and are the ones that break on refactors.

---

## 7. Forge impact — would core Pick List / Job Card serve both depot and forge?

Our Operations Task engine is deliberately generic so **forge** (future manufacturing app) can reuse it.
Replacing it with a core doctype loses that generality:

- **Job Card is welded to manufacturing.** `class JobCard(Document)`
  (`erpnext/manufacturing/doctype/job_card/job_card.py:60`) is defined in terms of `operation`,
  `workstation`/`workstation_type`, `bom_no`, `production_item`, `work_order` (`for_operation`,
  `operation_id`, `sequence_id`), WIP-warehouse material transfer (`skip_material_transfer`,
  `backflush_from_wip_warehouse`), time logs (`JobCardTimeLog`), overlap/sequence validation
  (`OverlapError`, `OperationSequenceError` `:40-49`), and quality inspection
  (`job_card.py:26-37, 79-140`). To use it as a depot pick task you would have to model a pick as a
  manufacturing operation against a BOM/Work Order — a category error.
- **Pick List is welded to picking/selling** (§4): SO/MR references, Bin availability, delivery mappers,
  the reserved-stock block. To use it as a forge shop-floor task you would fight its delivery semantics.
- **Neither is a generic task.** A core-doctype-driven approach would force one domain into the other's
  data model. Our own Operations Task (status, assignee, target, evidence, generic references) is the thing
  that lets **one engine serve both depot picking and forge operations**. Keeping it is the reason forge can
  reuse the foundation at all. Core Pick List / Job Card can each be *emitted as a mirror* from the generic
  task where an ERPNext-native document is wanted, but should not *be* the engine.

---

## 8. Migration / brownfield onboarding — does EMBED help or hurt?

Scenario: an existing ERPNext site adopts the WMS later, with live stock history, open Pick Lists, and
possibly SO Stock Reservations.

- **Custom fields on core (embed-lite): easier.** Additive nullable columns, idempotent
  `create_custom_fields` on install (memo 03 §10.2). Historical rows simply have NULL; no backfill needed
  to start; no interaction with existing documents. Lowest-friction embed.
- **Inventory Dimension: mixed.** Adding a dimension to a site with SLE history stamps the new column NULL
  on **all historical SLEs** — so **by-location/HU availability is impossible for pre-existing stock**
  until it is physically moved/recounted through a dimensioned voucher. And once any dimensioned SLE
  exists, the dimension config is frozen (`inventory_dimension.py:72-91`) — you cannot repoint it. It also
  imposes its SLE column + negative-stock scan on the incumbent's existing high-volume postings from day
  one.
- **Driving core Pick List: hardest.** The reserved-stock block (§4.1) means any site already using SO
  Stock Reservation cannot have the WMS drive Pick Lists for those SOs without first unreserving — a
  disruptive change to the incumbent's flow. Open Pick Lists created before onboarding would not carry our
  location/HU data.
- **Decoupled side-tables: cleanest brownfield story.** Our doctypes are new tables; they touch nothing
  the incumbent already has. We onboard by *reading* existing Bin/SLE for opening balances and *posting*
  future moves through sanctioned vouchers. Existing open Pick Lists / SREs keep working untouched; we
  layer physical truth on top incrementally. Nothing to backfill, nothing to freeze.

**Net**: for brownfield, **thin custom fields help** (cheap, additive), **Inventory Dimension and driving
Pick List hurt** (historical blind spots, frozen config, reserved-SO collision), and the **decoupled
side-tables remain the smoothest** because they are purely additive to the incumbent.

---

## Recommendation matrix

| Option | Verdict | Single strongest reason | Upgrade-safety |
|---|---|---|---|
| **Full embed via `extend_doctype_class`** (mix behaviour into core stock controllers) | **Reject** | Welds us to core controllers' internal method names/order; every stock refactor in a minor can break us, for no capability we can't get additively. (`base_document.py:179-208`; §6) | **Low–Med** |
| **Inventory Dimension for Location/HU** | **Adopt-partially** | Only native way to get **per-HU/-location negative-stock enforcement on the ledger itself**, but gives no maintained per-location balance and can't touch Pick List, so it can't replace side-tables — worth it *only* as an optional enforcement layer on hot SKUs, at the cost of indexed columns on `tabStock Ledger Entry`. (`inventory_dimension.py:126-251`; `stock_ledger_entry.py:107-142`; §2) | **High** (schema-additive) |
| **Custom-fields-on-core for traceability only** | **Adopt** | One nullable child-row column that **auto-propagates through every `make_*` mapper** (source Pick List Item → Delivery Note Item → …) with zero controller coupling, so core documents can show which bin/LPN they came from. (`mapper.py:197-202`; §3) | **High** |
| **Drive core Pick List as our pick task** | **Reject** (keep it only as an emitted mirror) | Core hard-blocks Pick Lists for reserved SOs (collides with D-010 Wave Allocation), and it has no zone/path/HU, no hard parallel-pick allocation, and fragile post-submit editing. (`pick_list.py:244-262, 343-348, 1259-1285`; §4) | **Low–Med** |
| **Keep fully decoupled** (current design) | **Adopt / keep** | Rides only public posting + read APIs that core keeps stable by contract; our schema is ours; cleanest brownfield and upgrade story. (§6, §8; memo 01 §12) | **High** |

---

## Is there a hybrid worth adopting?

**Yes — and it is the recommended change to the current design.** Keep the execution doctypes (Operations
Task, Wave Allocation, Storage Location, Handling Unit) **fully decoupled** as they are, **but add thin,
`no_copy=0` custom fields** — `storage_location` and `handling_unit` — **on the core stock child rows we
already post to**: `Stock Entry Detail`, `Purchase Receipt Item`, `Delivery Note Item`, and `Pick List
Item` (and the auto-created Pick List mirror). Because `get_mapped_doc` copies any target field of the same
name that isn't `no_copy` (`mapper.py:197-202`), the value **rides through the make-mappers automatically**,
so a core **Delivery Note shows exactly which bin/LPN it shipped from** with no controller changes, no
Inventory Dimension, no SLE columns, and no upgrade coupling. This is a pure denormalised **breadcrumb from
our truth onto the core document** — one-directional, additive, and reversible.

Two bounded escalations, only if a concrete need appears:
1. **If we ever need the ledger to *enforce* HU-level availability** (not just record it), promote
   `handling_unit` specifically to an **Inventory Dimension with `validate_negative_stock`** — accepting
   the indexed SLE column and the per-posting SUM scan (§2) — while everything else stays custom-field-only.
2. **Keep emitting the core Pick List as a mirror** (never as the driver), carrying the same breadcrumb
   fields, so ERPNext-native reports and the SO `picked_qty` status stay correct.

What we explicitly do **not** do: no `override_doctype_class`/`extend_doctype_class` on stock controllers,
no Warehouse-as-location-tree, no Job Card / Pick List as the task engine, no wholesale move of physical
truth into Inventory Dimension. Those weld us to internals or lose the generality forge needs, for
capabilities the decoupled-plus-breadcrumb hybrid already delivers.

This upgrades D-005: **D-005 rejected Inventory Dimension as the *primary* location model — still correct;
the hybrid keeps side-tables primary and adds a thin custom-field breadcrumb (not the dimension) as the
default, reserving the dimension for optional HU negative-stock enforcement only.**

---

## Second independent review — reconciliation

A second analyst reviewed the same question independently (originally written to
`05-extend-vs-decouple.md`, now folded in here). It **converged on the same core
verdict** — reject full embed / Inventory-Dimension-as-primary / driving core Pick
List; keep the decoupled design — scoring the options /50: Full-embed 27,
Inventory-Dimension 27, Decoupled 47, Decoupled+targeted-seams 45.

It added three findings that **sharpen the caveats on the custom-field breadcrumb
hybrid** and are adopted into the recommendation:

1. **Custom fields are real DDL on the core table.** A custom field on a core child
   doctype is an `ALTER TABLE` on that core table (custom_field.py:208-218). On the
   transaction *line* tables (Purchase Receipt Item, Delivery Note Item, Stock Entry
   Detail, Pick List Item) this is acceptable — they grow with documents, not with
   ledger volume. It is **not** acceptable on `Stock Ledger Entry` or `Bin` (the hot
   ledger tables): both memos agree the breadcrumb must never target SLE/Bin. (Only an
   Inventory Dimension touches SLE, and only for optional HU negative-stock
   enforcement — the reserved escalation.)

2. **The real upgrade risk is silent drift, not breakage.** Custom fields and property
   setters survive upgrades (core JSON is never edited), but if a future ERPNext
   release renames or removes a field we anchor to (`insert_after`) or target with a
   property setter, it fails **soft and silent** — the field is appended at the end,
   the property setter becomes a no-op, and migrate throws no error
   (meta.py:1022-1025, 440-444). Mitigation, now part of the policy: ship the fields
   via `custom/<doctype>.json` (self-healing each migrate) **and** add an upgrade
   smoke-test asserting each anchor field still exists, each hooked method still fires,
   and each mixin still subclasses current core — so an ERPNext bump breaks CI, not
   production.

3. **The decoupling tax we already pay (and must keep paying):** reconcile our
   bin/LPN balances to core warehouse-level Bin/SLE (the Location-Ledger
   Reconciliation report already does this), and own the rollup fields on the core
   documents we emit (received_qty, picked_qty, per_delivered). This is a feature of
   the design, not a defect — it's the price of upgrade safety.

**Reconciled recommendation (unchanged in direction, tightened in caveats):** keep the
decoupled design; if/when we want core Delivery Notes to show the shipping bin/LPN,
add the thin `storage_location` + `handling_unit` breadcrumb fields **on transaction
line doctypes only, never SLE/Bin**, delivered via `custom/*.json`, guarded by an
upgrade smoke-test. Reserve an Inventory Dimension on `handling_unit` alone for the
single case of ledger-enforced HU availability. Both independent reviews agree the
current `hooks.py` (doc_events, strategy/config/task-type registries, event
subscribers, idempotent install, `doctype_js`) is the correct seam set and is already
in place.
