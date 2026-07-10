# 01 — Stock Ledger Core (ERPNext v16.26.2 / Frappe v16.25.0)

Pre-design research memo. Every claim cites the read source. Paths are relative to the
ERPNext app package root (i.e. `erpnext/…` maps to `.../v16-src/erpnext/erpnext/…`);
Frappe paths are `frappe/…`. Line numbers are from the read tarball (v16.26.2).

**Golden rule this memo confirms:** never INSERT/UPDATE `tabStock Ledger Entry` (SLE) or
`tabBin` directly. Post through submittable stock vouchers (Stock Entry, Stock
Reconciliation, Delivery Note, Purchase Receipt, …) which call the sanctioned
`make_sl_entries()` pipeline. Direct SLE writes bypass valuation, Bin, reservation and
repost machinery and will corrupt the ledger.

---

## 1. Stock Ledger Entry & the posting pipeline

### 1.1 How SLEs are created — `make_sl_entries()`
Entry point: `erpnext/stock/stock_ledger.py:59` `make_sl_entries(sl_entries, allow_negative_stock=False, via_landed_cost_voucher=False)`. Controllers build a list of plain dicts and hand them over; they never construct the doc themselves. Flow (`stock_ledger.py:72-118`):
1. If `sl_entries[0].is_cancelled` → `validate_cancellation()` + `set_as_cancel()` flip existing rows (`:75-76`).
2. `future_sle_exists(args, sl_entries)` pre-warms a per-request cache (`:78-79`).
3. For each dict: on cancel, `actual_qty` is negated and outgoing/incoming rate re-derived via `get_incoming_outgoing_rate_for_cancel` (`:82-95`).
4. `make_entry()` (`:199-211`) does `frappe.get_doc(args)` → `sle.flags.ignore_permissions=1` → `sle.submit()`. So **an SLE is a submitted (docstatus=1) child-like document** named by a 10-char hash for fast insert (`stock_ledger_entry.py:78-85`), renamed later by a scheduled job.
5. Per SLE, if the item `is_stock_item`: `get_or_make_bin()`, read `reserved_stock` from Bin, then `repost_current_voucher()` (recomputes valuation/qty for THIS voucher and forward) and `update_bin_qty()` (`stock_ledger.py:107-114`).

The controller wrapper is `erpnext/controllers/stock_controller.py:1313` `make_sl_entries()` which additionally calls `update_batch_qty()` and `validate_reserved_batches()`. Row dicts are shaped by `get_sl_entries()` at `stock_controller.py:1060-1095` — key fields: `item_code, warehouse, serial_and_batch_bundle, posting_date/time, voucher_type/no/detail_no, actual_qty = ±stock_qty, incoming_rate, company, project, is_cancelled`. Note `actual_qty` is in **stock UOM** (`stock_qty`), and `voucher_detail_no = child row .name`.

### 1.2 Immutability & is_cancelled semantics
- SLEs are **submitted and never individually cancelled**: `StockLedgerEntry.on_cancel` hard-throws "Individual Stock Ledger Entry cannot be cancelled" (`stock_ledger_entry.py:346-349`). You cancel the parent voucher.
- Cancellation does **not delete** rows. `set_as_cancel()` runs raw SQL `update tabStock Ledger Entry set is_cancelled=1 …` (`stock_ledger.py:190-196`), and a **new reversing SLE** with negated qty is inserted. Every read path filters `is_cancelled = 0` (e.g. `stock_ledger.py:1782, 1894, 2345`; `bin.py:310`).
- Post-submit mutations happen via `db_set`/`db_update`/raw SQL (e.g. reposting rewrites `qty_after_transaction`, `valuation_rate`, `stock_value`, `stock_queue` in place — `stock_ledger.py:966-997`). This is internal machinery, not a public edit surface.

### 1.3 Fields that matter (`stock_ledger_entry.py:45-76`, auto-typed)
`actual_qty` (signed movement, stock UOM) · `qty_after_transaction` (running balance for this item+warehouse) · `incoming_rate`/`outgoing_rate` · `valuation_rate` · `stock_value` / `stock_value_difference` · `stock_queue` (JSON `[[qty,rate],…]` for FIFO/LIFO) · `voucher_type`/`voucher_no` (DynamicLink)/`voucher_detail_no` · `serial_and_batch_bundle` (+ `auto_created_serial_and_batch_bundle`, `has_serial_no`, `has_batch_no`, legacy `serial_no`/`batch_no`) · `posting_date`/`posting_time`/**`posting_datetime`** (combined, the real sort key) · `company` · `is_cancelled` · `is_adjustment_entry` · `dependant_sle_voucher_detail_no` (links repack/manufacture co-entries) · `recalculate_rate`. Indexes (`stock_ledger_entry.py:352-354`): `(voucher_no, voucher_type)` and **`(item_code, warehouse, posting_datetime, creation)`** — the ordering tuple for all balance math.
- `posting_datetime = get_combine_datetime(posting_date, posting_time)` set in `validate()` (`stock_ledger_entry.py:102-105`); `get_combine_datetime` at `stock/utils.py:668`.
- Validations on submit: mandatory fields, batch expiry (`validate_batch` `:279-291`), disabled/group warehouse block, **stock-frozen date** (`check_stock_frozen_date` `:247-273`) and **backdated-transaction role gate** (`validate_with_last_transaction_posting_time` `:308-344`, driven by Stock Settings `role_allowed_to_create_edit_back_dated_transactions`).

### 1.4 Backdating → reposts (the expensive part)
Two triggers create a **Repost Item Valuation (RIV)** doc:
- Every posting: `repost_current_voucher()` calls `update_entries_after()` for the current voucher then `update_qty_in_future_sle()` (`stock_ledger.py:121-148`).
- After posting, the controller calls `repost_future_sle_and_gle()` (`stock_controller.py:1826-1850`): if `force or future_sle_exists(args) or repost_required_for_queue()`, it enqueues an RIV via `create_repost_item_valuation_entry()` (`stock_controller.py:2414-2432`) or item-wise entries (`:2435`). `future_sle_exists()` (`:2316-2356`) = "does any non-cancelled SLE with a later `posting_datetime` exist for the same item+warehouse?" i.e. **you posted before existing stock history → repost required.**

RIV lifecycle (`repost_item_valuation.py`): statuses `Queued/In Progress/Completed/Skipped/Failed/Cancelled` (`:55`). `based_on` ∈ {Transaction, Item and Warehouse}. Execution `repost()` (`:384-463`): sets In Progress, optionally recalculates valuation rate / recreates SLEs, then `repost_sl_entries()` → `repost_future_sle()` (`stock_ledger.py:214-263`), then `repost_gl_entries()`. Runs **synchronously only in tests**; in prod it is enqueued and drained by scheduler.

Scheduler wiring (`erpnext/hooks.py`): cron `0/30 * * * *` → `run_parallel_reposting` (`:434-436`) and `hourly_maintenance` → `repost_entries` (`:448-449`). Parallel vs serial chosen by Stock Reposting Settings `enable_parallel_reposting`; parallel enqueues up to `no_of_parallel_reposting` (default 4) `long`-queue jobs of 1800s (`repost_item_valuation.py:603-649`). A timeslot gate (`in_configured_timeslot`, `:701-721`) can restrict reposting to off-hours.

**Why reposts are expensive** (`update_entries_after` at `stock_ledger.py:448`):
- It re-reads and **rewrites every future SLE** for each affected item+warehouse from the posting point forward (`repost_stock_ledgers` `:640-670`; `process_sle` `db_update` `:997`), recomputing queue/moving-average, `qty_after_transaction`, `stock_value`.
- **Dependency fan-out**: repack/manufacture co-products (`dependant_sle_voucher_detail_no`) pull *other* item+warehouse chains into the same repost (`include_dependant_sle_in_reposting` `:681-703`).
- Cross item/warehouse edits queue **GL reposting of affected transactions** when perpetual inventory is on (`repost_affected_transaction`, `:1011-1015`).
- It commits every 2000 SLEs to survive timeouts (`:669-670, 753-755`), quadruples `MAX_WRITES_PER_TRANSACTION` (`repost_item_valuation.py:391`), and holds `SELECT … FOR UPDATE` locks on the SLE ranges (`get_future_entries_to_repost` `for_update=True` `:772`). Recoverable errors (deadlock/timeout) auto-retry by resetting status to In Progress (`:436-439`).

**Design takeaway:** backdated postings are O(future SLEs × dependent chains) and serialize behind locks. Avoid them: post moves at (or after) "now", never before existing history for that item+warehouse.

---

## 2. Valuation

- Method resolved per item+company by `get_valuation_method()` (`stock/utils.py:359`); global default in Stock Settings `valuation_method` (FIFO default). Item override via `Item.valuation_method`.
- **Moving Average**: `get_moving_average_values()` (`stock_ledger.py:1491-1528`) — weighted average on inward, keeps rate on outward; `valuation_rate = stock_value / qty_after_transaction` (`:939-949`).
- **FIFO/LIFO**: queue engine in `erpnext/stock/valuation.py`. `FIFOValuation`/`LIFOValuation` maintain `[[qty,rate],…]` bins; `add_stock` merges equal-rate bins (`valuation.py:78-100`), `remove_stock` pops FIFO from front / LIFO from end and **creates negative bins when stock runs out** (`:141-159, 245-250`). Driven by `update_queue_values()` (`stock_ledger.py:1530-1579`).
- **Outgoing rate**: for non-serial/batch it is derived from the queue/average, NOT stored on the voucher; `update_outgoing_rate_on_transaction()` writes the computed rate back onto the voucher row (`outgoing_rate = |stock_value_difference| / |actual_qty|`, `stock_ledger.py:1335-1355`) — e.g. Stock Entry `basic_rate`, Delivery Note `incoming_rate`.
- **Fallback** when no rate exists (negative stock): `get_valuation_rate()` (`stock_ledger.py:1921-2031`) → batch moving avg → last SLE rate → Item `valuation_rate`/`standard_rate`/buying Item Price → else throw (perpetual) .
- **Serial/Batch bundle valuation** overrides the above: if `sle.serial_and_batch_bundle` set, `calculate_valuation_for_serial_batch_bundle()` (`stock_ledger.py:1063-1094`) reads per-entry incoming rates from the bundle and sets warehouse `stock_value/qty/valuation_rate` from bundle totals. Batchwise valuation is gated by `Batch.use_batchwise_valuation` (`:904-910`).

---

## 3. Bin — item×warehouse balance cache (NOT a physical location)

`erpnext/stock/doctype/bin/bin.py`. **A Bin is a denormalized running balance for one `(item_code, warehouse)` pair** — enforced by unique index `unique_item_warehouse` (`bin.py:238-239`). It is emphatically **not** a shelf/slot/location.

Fields (`bin.py:21-36`): `actual_qty, reserved_qty, ordered_qty, indented_qty, planned_qty, projected_qty, reserved_qty_for_production, reserved_qty_for_sub_contract, reserved_qty_for_production_plan, reserved_stock, stock_value, valuation_rate, stock_uom`.
`projected_qty = actual + ordered + indented + planned − reserved − reserved_for_production − reserved_for_subcontract − reserved_for_production_plan` (`bin.py:66-76`, `:278-287`).

Update paths:
- `actual_qty`/`stock_value`/`valuation_rate` are written by the ledger via `update_bin()` / `update_bin_data()` using `frappe.db.set_value("Bin", …)` (`stock_ledger.py:1707-1731`). `update_qty()` (`bin.py:260-301`) recomputes derived qtys; when backdated or on cancel it re-reads truth via `get_actual_qty()` = last SLE `qty_after_transaction` (`bin.py:269-270, 304-321`).
- `reserved_stock` written by Stock Reservation Entry via `Bin.update_reserved_stock()` (`bin.py:226-235`).

**Safe to READ for availability?** Yes for **fast, approximate** item×warehouse availability (`actual_qty`, `projected_qty`, `reserved_stock`). It is eventually-consistent (backdated postings/reposts settle asynchronously) and it is coarse (no batch/serial/location granularity). For authoritative available qty use `get_stock_balance()` (`stock/utils.py:96`) or batch/serial queries (§8). Never WRITE Bin from our apps.

---

## 4. Warehouse — the ledger boundary (tree, multi-company)

`erpnext/stock/doctype/warehouse/warehouse.py`. `class Warehouse(NestedSet)` — a **nested-set tree** with `lft/rgt`, `parent_warehouse` (`nsm_parent_field`, `:52`), `is_group`. Fields (`:29-49`): `company` (mandatory), `account` (perpetual-inventory GL link), `disabled`, `warehouse_type` (link), `default_in_transit_warehouse`, `is_rejected_warehouse`, address fields, `customer`.
- **Naming**: `warehouse_name + " - " + company_abbr` (`:54-61`) → warehouses are company-suffixed; multi-company means parallel trees per company.
- **Group vs ledger**: only leaf (`is_group=0`) warehouses hold stock; SLEs against group warehouses are blocked (`block_transactions_against_group_warehouse` → `is_group_warehouse`, `stock_ledger_entry.py:303-306`). Convert group↔ledger only if no children/SLEs (`:145-161`).
- **Descendants**: `get_child_warehouses()` uses nested-set `get_descendants_of` (request-cached, `:207-212`); reports roll up children via `lft/rgt` BETWEEN (`apply_warehouse_filter` `:239-271`).
- **Disabled**: `validate_disabled_warehouse` blocks new SLEs (called in `stock_ledger_entry.validate` `:94`).
- **Deletion** blocked if any Bin qty or SLE exists (`on_trash` `:81-105`).
- **Nesting depth / performance**: nested-set supports arbitrary depth; reads are range scans (cheap) but **every insert/move rebalances `lft/rgt`** via `update_nsm` (`:75-79`) — expensive and lock-heavy under concurrent warehouse creation. Do NOT model high-churn physical locations as warehouses.
- **No "location" concept in v16 stock.** Confirmed: the only `Location` doctype is in **assets** (`erpnext/assets/doctype/location`), unrelated to stock. Stock's only sub-warehouse tracking mechanism is **Inventory Dimension** (§12) and `Putaway Rule`. This is the gap our WMS fills.

---

## 5. Stock Entry — the primary programmatic posting vehicle

`erpnext/stock/doctype/stock_entry/stock_entry.py` (4729 lines).
- **Purposes** (`purpose` Literal): Material Issue, Material Receipt, Material Transfer, Material Transfer for Manufacture, Manufacture, Repack, Send to Subcontractor, Material Consumption for Manufacture, Disassemble, plus subcontracting variants. Source/target mandatory rules in `validate_warehouse` (`:927-963`): issue-type needs `s_warehouse`, receipt-type needs `t_warehouse`, transfer needs both.
- **Posting**: `on_submit` (`:537-567`) → `update_stock_ledger()` (`:2063-2081`) builds source SLEs (`actual_qty = −transfer_qty`, `get_sle_for_source_warehouse` `:2104-2141`) and target SLEs (`actual_qty = +transfer_qty`, `recalculate_rate=1`, `:2165-2206`), then `make_sl_entries()`. Transfer rows link source→target via `dependant_sle_voucher_detail_no` (`:2119`) so valuation flows.
- **UOM** (§10): `set_transfer_qty()` requires `conversion_factor`, computes `transfer_qty = qty × conversion_factor` in stock UOM (`:716-723`); SLE `actual_qty` uses `transfer_qty`.
- **Serial/Batch bundles**: attached per row as `serial_and_batch_bundle`; on transfer a fresh **Inward** bundle is minted for the target via `make_package_for_transfer` (`:2186-2189`); outward bundle must be `type_of_transaction="Outward"` (validated `:2092-2102`).
- **Transit**: `Material Transfer` with `add_to_transit=1` posts into the source warehouse's `default_in_transit_warehouse`; the receiving leg is a second Stock Entry linked by `outgoing_stock_entry` that clears transit (`:562-565, 603-606`, transfer status `:3818`, `:4160`). Whitelisted helpers exist at `:4147+` (`make_stock_in_entry`) to build the inbound leg.
- **Programmatic creation pattern (server-side, safe):**
  ```python
  se = frappe.new_doc("Stock Entry")
  se.company = company
  se.purpose = "Material Transfer"        # or set_stock_entry_type()
  se.set_stock_entry_type()                # maps purpose→Stock Entry Type
  se.append("items", {"item_code": ic, "qty": q, "s_warehouse": src,
                      "t_warehouse": tgt, "conversion_factor": 1,
                      "serial_and_batch_bundle": bundle_id})  # bundle optional
  se.insert(ignore_permissions=True)
  se.submit()
  ```
  (`batch.py:329-345` `split_batch` is a canonical in-tree example of building+submitting a Repack Stock Entry with bundles.)
- **Performance**: each submit = validation + N source/target SLEs + Bin updates + bundle creation + GL entries (if perpetual) + possible RIV enqueue. Cost scales with row count and whether `future_sle_exists` forces a repost. Batch many lines into one Stock Entry rather than many single-line entries.

---

## 6. Stock Reconciliation — cycle-count / absolute-qty posting

`erpnext/stock/doctype/stock_reconciliation/stock_reconciliation.py`. `purpose` ∈ {"Opening Stock", "Stock Reconciliation"} (`:53`). It posts the **difference** between counted and current balance.
- `update_stock_ledger()` (`:749-816`): per row, for **non-serial/batch** items it fetches `get_previous_sle()` balance and, if counted qty/rate differ, emits one SLE whose `qty_after_transaction = counted qty` directly (`get_sle_for_items` sets `data.qty_after_transaction = row.qty` when no batch, `:882-883`) with `actual_qty=0` — a **balance-reset entry**, not a delta. Downstream `update_qty_in_future_sle` shifts later balances by the computed delta (`stock_ledger.py:2034-2108`, `get_stock_reco_qty_shift`).
- **Serial/Batch** rows (`get_sle_for_serialized_items` `:833-856`): emits an **outward** SLE for the current bundle (`current_serial_and_batch_bundle`, `actual_qty = −current_qty`) and an **inward** SLE for the new counted bundle (`serial_and_batch_bundle`, `actual_qty = +qty`). Current qty/bundle are fetched by `set_current_serial_and_batch_bundle()` (`:169`).
- Difference amount / GL uses a difference account (`get_difference_account` `:1407`). `make_adjustment_entry()` (`:818-831`) handles pure valuation adjustments (qty unchanged) via `is_adjustment_entry=1`.
- `recalculate_difference_amount_from_ledger()` (`:1011`) re-syncs the doc's per-row current qty/rate after reposts (called from `update_rate_on_stock_reconciliation`, `stock_ledger.py:1448-1455`).
- Helper `get_items_for_stock_reco(warehouse, company)` (`:1190`) enumerates items with balance for a warehouse — useful seed for cycle counts.
- **This is the mechanism for WMS cycle-count posting**: build a Stock Reconciliation with counted qtys (and bundles for serial/batch) per warehouse. Note `set_posting_time=1` on the reco lets it backdate (triggering reposts — avoid).

---

## 7. Stock Reservation Entry (SRE) — v16 soft allocation

`erpnext/stock/doctype/stock_reservation_entry/stock_reservation_entry.py` (submittable).
- **Gated by Stock Settings `enable_stock_reservation`**; `validate_stock_reservation_settings()` allows reservation **only against Sales Order** in core (`:669-684`). Related settings: `allow_partial_reservation`, `auto_reserve_stock_for_sales_order_on_purchase`, `auto_reserve_serial_and_batch`, `reserve_stock_on_sales_order_submission` (Selling).
- `reservation_based_on` ∈ {**Qty**, **Serial and Batch**} (`:48`); auto-set from item's has_serial/has_batch (`set_reservation_based_on` `:272-278`). Serial/batch reservation stores a child `sb_entries` table and can carry a bundle (`get_ssb_bundle_for_voucher` `:1039`).
- **Effect on availability**: on submit `update_reserved_stock_in_bin()` writes `Bin.reserved_stock` (`:97`, `bin.py:226-235`). The SLE negative-stock guard subtracts `reserved_stock` so **reserved qty cannot be consumed by other vouchers** — `update_entries_after.get_reserved_stock()` sums `reserved_qty − delivered − transferred − consumed` for SREs created ≤ posting datetime (`stock_ledger.py:505-522`), and `validate_negative_stock` uses `qty_after_transaction + actual_qty − reserved_stock` (`:1183-1201`). Serial/batch reservations are enforced by `validate_reserved_serial_nos/batch_nos` (`stock_ledger.py:2302-2344`).
- **Available-to-reserve**: `get_available_qty_to_reserve()` = `get_stock_balance − Σ open SRE` with `FOR UPDATE` (`:687-723`).
- **Fields tracking consumption**: `reserved_qty, delivered_qty, transferred_qty, consumed_qty, voucher_type/no/detail_no, from_voucher_*`, status ∈ Draft/Partially Reserved/Reserved/Partially Delivered/Delivered/Cancelled/Closed (`:29-74`).
- **APIs**: `create_stock_reservation_entries_for_so_items()` (`:1573`), `cancel_stock_reservation_entries()` (`:1780`), `StockReservation` helper class (`:1073`), `has_reserved_stock()` (`:1062`), `get_sre_reserved_qty_for_item_and_warehouse()` (`:780`).
- **Can we leverage it for wave/pick allocation?** Partially. Pros: it already integrates with Bin, negative-stock, serial/batch, and Delivery/Pick flows, and is honored by the ledger. Cons: **core restricts creation to Sales Order** (`:680-682`), warehouse-level only (no location/handling-unit granularity), and semantics are sales-delivery shaped. For **cross-source WMS soft-allocation at location/HU granularity we must build our own reservation model**, but we should keep SRE in sync (or reuse it) for SO-driven picks so ERPNext availability stays correct. Group warehouses can't be reserved (`:251-256`).

---

## 8. Serial and Batch Bundle (SBB) — the v16 serial/batch model

Bundle doctype `erpnext/stock/doctype/serial_and_batch_bundle/serial_and_batch_bundle.py` (submittable); util layer `erpnext/stock/serial_batch_bundle.py`. **In v16 the SBB replaces denormalized serial_no/batch_no strings**: a voucher row points at one `Serial and Batch Bundle` whose child `Serial and Batch Entry` rows carry `(serial_no|batch_no, qty, warehouse, incoming_rate, stock_value_difference, stock_queue)`.
- Bundle header: `voucher_type/no/detail_no`, `type_of_transaction` (Inward/Outward), `warehouse`, `item_code`, `posting_datetime`, `total_qty/avg_rate/total_amount`, `is_cancelled`. Linked from SLE via `serial_and_batch_bundle` (auto-created flag `auto_created_serial_and_batch_bundle`).
- **Creation (programmatic): `SerialBatchCreation`** (`serial_batch_bundle.py:1038-1167`). Build with a dict then `.make_serial_and_batch_bundle()`:
  ```python
  SerialBatchCreation({
    "item_code": ic, "warehouse": wh, "company": co,
    "posting_datetime": dt, "voucher_type": "Stock Entry",
    "qty": q, "type_of_transaction": "Outward",   # or "Inward"
    "batches": {batch_no: qty},                     # or "serial_nos": [...]
    "do_not_submit": True,
  }).make_serial_and_batch_bundle().name
  ```
  For **Outward** it auto-picks (`set_auto_serial_batch_entries_for_outward`); for **Inward** it can auto-create batches/serials. Canonical usages: `batch.py:350-379` (`make_batch_bundle`), `stock_entry` transfer packaging.
- **Availability queries**:
  - Batches: `get_auto_batch_nos(kwargs)` (`serial_and_batch_bundle.py:2928-2986`) → `get_available_batches()` (`:3104-3171`) which **joins SLE ⨝ Serial and Batch Entry ⨝ Batch**, groups `Sum(qty)` by `(batch_no, warehouse)`, filters `is_cancelled=0`, `posting_datetime ≤` cutoff, excludes expired unless `for_stock_levels`, orders by `Batch.creation` (FIFO) / `expiry_date` (Expiry) / desc (LIFO). Subtracts POS + SRE reservations and picked qtys (`:2947-2969`). Public wrapper `Batch.get_batch_qty()` (`batch.py:233-291`).
  - Serial nos: `get_available_serial_nos(kwargs)` (`serial_and_batch_bundle.py:2383`).
- **FIFO batch picking**: `get_qty_based_available_batches()` (`:3056-3086`) walks ordered batches consuming `qty` front-to-back. Selection order controlled by Stock Settings `pick_serial_and_batch_based_on` (FIFO/LIFO/Expiry).
- **Expiry enforcement points**: (a) available-batch query excludes `expiry_date < today` unless `for_stock_levels` (`:3129-3130`); (b) SLE `validate_batch()` throws if posting after batch `expiry_date` (for non-Stock-Entry outward) (`stock_ledger_entry.py:279-291`); (c) serial fetch left-joins Batch and filters `expiry_date >= posting_date` (`serial_no.py:284-290`). Expiry itself is set on the Batch (§9).
- Valuation classes `SerialNoValuation`/`BatchNoValuation` (`serial_batch_bundle.py:640, 805`) compute incoming/outgoing rates per serial/batch; `update_batch_qty()` (`:1518`) refreshes `Batch.batch_qty` after posting.

---

## 9. Batch & Serial No doctypes

**Batch** (`erpnext/stock/doctype/batch/batch.py`): named by `batch_id` (manual, `Item.batch_number_series`, Stock Settings naming series, or hash — `autoname` `:116-142`). Fields: `item` (link — batch is **item-scoped, not company-scoped**), `expiry_date`, `manufacturing_date`, `use_batchwise_valuation`, `disabled`, `parent_batch`, `batch_qty` (cached, recomputed via `recalculate_batch_qty` `:158-176`). **Expiry** auto-derived from `manufacturing_date + Item.shelf_life_in_days` (`set_expiry_date` `:193-219`); mandatory if `Item.has_expiry_date`. `use_batchwise_valuation` set on creation unless MA + Stock Settings `do_not_use_batchwise_valuation` (`:178-188`). Batch has **no lifecycle status field**; "available" is derived from ledger qty.

**Serial No** (`erpnext/stock/doctype/serial_no/serial_no.py`): `class SerialNo(StockController)`. **Company-scoped** (`company` mandatory `:42`). Fields: `item_code`, `warehouse` (current), `batch_no`, `purchase_rate`, `status` ∈ {Active, Inactive, Consumed, Delivered, Expired} (`:56`), maintenance/warranty/AMC dates, `asset`, `location` (asset location), `employee`. **Cannot be created directly with a warehouse** — warehouse is set only "by Stock Entry or Purchase Receipt" via `via_stock_ledger` (`:67-85`); item_code/warehouse immutable except through the ledger. Cannot delete a serial used in SLEs (`on_trash` `:103-121`). Index `(item_code, warehouse)` (`:309-310`). Serial status is largely informational; availability is again ledger-derived (bundle entries per warehouse).

---

## 10. UOM conversion

- Item has a **stock UOM**; transactions carry a transaction `uom` + `conversion_factor`. The ledger always stores **stock-UOM qty**: `SLE.actual_qty = ±stock_qty` (`stock_controller.py:1072`), and Stock Entry computes `transfer_qty = qty × conversion_factor` (`stock_entry.py:716-723`). Conversion factor is mandatory and non-zero (throws otherwise).
- `Item.stock_uom` is stamped onto Bin/SLE (`bin.py:62-63`; `get_sl_entries` `:1073`). Conversion detail table `UOM Conversion Detail` on Item; Stock Settings gates editing stock-UOM qty (`allow_to_edit_stock_uom_qty_for_*`) and `allow_uom_with_conversion_rate_defined_in_item`.
- **WMS implication**: always convert handling-unit/case quantities to stock UOM before building SLE rows; store both display UOM and stock qty in our task layer, but post in stock UOM.

---

## 11. Concurrency & locking

- **Serialization point is a `SELECT … FOR UPDATE` on the previous SLE** per `(item_code, warehouse)`: `get_previous_sle_of_current_voucher()` ends with `for update` (`stock_ledger.py:1776-1789`), and `get_stock_ledger_entries(..., for_update=True)` appends `for update` (`:1890-1902`). Concurrent postings to the **same item+warehouse** block each other until commit → correct balances but a hot row.
- Reposts take `FOR UPDATE` over future SLE ranges (`get_future_entries_to_repost` `:771-772`) — long reposts hold locks; deadlocks/timeouts are caught and retried (`repost_item_valuation.py:436-439`).
- **Bin** is updated via `frappe.db.set_value` (no explicit row lock of its own); it rides on the SLE lock ordering. Bin creation is race-safe via savepoint + UniqueValidationError catch (`stock/utils.py:232-245`).
- Reservation available-qty reads use `FOR UPDATE` (`stock_reservation_entry.py:712`).
- **Floor-worker implication**: many workers moving the **same SKU in the same warehouse** contend on one lock and serialize; throughput per item+warehouse is bounded by posting latency. Spreading distinct SKUs/warehouses parallelizes cleanly. Our task engine should (a) batch a worker's moves, (b) avoid backdating (repost locks), (c) consider posting async/queued to smooth spikes, and (d) not hold long transactions around `submit()`.

---

## 12. Extension surface (no core edits, no monkey-patch)

- **No `doc_events` on Stock Ledger Entry in core** (`erpnext/hooks.py:344-413` — only `Stock Entry` has stock-related events, `:354-357`). A custom app **may** register `doc_events["Stock Ledger Entry"]["on_submit"/"validate"]` in its own `hooks.py` to observe/annotate postings (SLE is a real submitted doc). Good hook point to fan out our physical-location/HU bookkeeping *after* a sanctioned posting.
- **Inventory Dimension** (`erpnext/stock/doctype/inventory_dimension/inventory_dimension.py`) is the **sanctioned, core-free way to add a custom tracking dimension to SLEs and stock vouchers.** It auto-creates Custom Fields on transaction rows + Stock Ledger Entry + Stock Closing Balance (`add_custom_fields` `:206-251`), flows the value into the SLE, and can enforce **per-dimension negative stock** (`validate_negative_stock` flag → `stock_ledger_entry.validate_inventory_dimension_negative_stock` `:107-142`). **Constraint**: `reference_document` cannot be Warehouse/Batch/Serial No/Item (`:131-133`) and must not be a child table. This is the strongest candidate for tracking our **zone / bin-location / handling-unit** as a native SLE dimension without forking core — evaluate carefully (it adds columns to the hot SLE table and its own negative-stock math).
- **`Putaway Rule`** (`erpnext/stock/doctype/putaway_rule`) exists as a native capacity/placement hint mechanism (referenced by Stock Entry `apply_putaway_rule`, `stock_entry.py:229`) — worth studying for inbound placement but warehouse-granular only.
- **Whitelisted method override**: `override_whitelisted_methods` hook exists (ERPNext uses it once, `hooks.py:58`); available to us but rarely needed. ERPNext does **not** use `override_doctype_class` for stock in its own hooks — but a custom app can, to subclass a stock controller if unavoidable (last resort).
- **Regional overrides**: ERPNext ships regional hook layers (e.g. `erpnext/regional/…` in doc_events `:379-401`) — a model for how a downstream app injects behavior via hooks rather than edits.
- **Scheduler**: our apps can register their own `scheduler_events`; reposting drain jobs are already scheduled by ERPNext (§1.4) — don't duplicate.

---

## Design consequences for foundation / depot

- **Warehouse stays the stock-ledger boundary.** Model physical zones/aisles/racks and handling units/LPNs in our own doctypes *beneath* leaf warehouses; do not create a warehouse per shelf (nested-set rebalancing + Bin explosion + lock churn). One leaf warehouse ≈ one ledger-relevant stock location; our layer maps HU/bin → warehouse.
- **Every stock movement posts through a sanctioned voucher** (Stock Entry for moves/transfers, Stock Reconciliation for cycle counts, Delivery/Purchase Receipt for edges). Our task engine orchestrates and records physical truth (which HU, which slot) but delegates ledger truth to ERPNext. Never write SLE/Bin/Serial No/Batch directly.
- **Two-ledger design**: ERPNext SLE = financial/qty truth per item×warehouse; our WMS = physical truth per location×HU. Reconcile via the voucher's `voucher_no`/`voucher_detail_no` and (optionally) an Inventory Dimension carrying our location/HU id onto the SLE.
- **Evaluate Inventory Dimension for location/HU** as the native bridge (auto custom fields on SLE + vouchers, optional per-dimension negative stock). Caveat: adds columns to the hot SLE table and cannot reference Warehouse/Batch/Serial No/Item. Decide per dimension whether native-dimension tracking or a side table is better; a side table linked by voucher keeps SLE lean.
- **Avoid backdating at all costs.** Backdated or before-history postings enqueue Repost Item Valuation, which rewrites all forward SLEs (plus dependent repack/manufacture chains and GL), under `FOR UPDATE` locks, draining via 30-min/hourly schedulers. Post moves at "now"; if a correction is needed, prefer a forward-dated adjustment.
- **Read Bin (and `get_stock_balance`) for fast availability**, but treat as eventually-consistent and warehouse-coarse. For batch/serial availability use `get_auto_batch_nos` / `get_available_serial_nos`. For authoritative "available to promise" subtract reservations.
- **Concurrency**: postings to the same item+warehouse serialize on one SLE row lock. Design the task engine to batch a worker's postings, parallelize across distinct SKUs/warehouses, keep transactions short around `submit()`, and consider queueing high-volume postings.
- **Serial/Batch = Serial and Batch Bundle.** Build bundles with `SerialBatchCreation` and attach to voucher rows; never populate legacy `serial_no`/`batch_no` strings. Honor FIFO/LIFO/Expiry via `pick_serial_and_batch_based_on`. Enforce expiry at pick time using the available-batch query (which already filters expired).
- **Reservation**: core SRE is Sales-Order-only and warehouse-granular but is honored by the ledger's negative-stock guard. Reuse SRE for SO-driven picks to keep ERPNext availability correct; build our own finer-grained (location/HU) soft-allocation for wave planning, keeping Bin/SRE in sync where an SO is involved.
- **UOM**: convert to stock UOM before posting; carry `conversion_factor` on every row.
- **Extension without forking**: use `doc_events` on Stock Ledger Entry / Stock Entry, Inventory Dimension, Putaway Rule, and our own scheduler events. Treat `override_doctype_class` as a last resort.
- **Frozen/auth roles**: respect Stock Settings `stock_frozen_upto[_days]`, `stock_auth_role`, and `role_allowed_to_create_edit_back_dated_transactions` — our service accounts posting moves need the right roles or postings will throw.
