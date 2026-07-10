# 02 — Transaction Document Flows (ERPNext v16.26.2 / Frappe v16.25.0)

Pre-design research memo. Every claim cites `path:line` relative to the `v16-src` root
(e.g. `erpnext/erpnext/stock/doctype/pick_list/pick_list.py:277`). All facts verified against actual
source, not memory. Companion to `01-stock-ledger-core.md`.

Controller class chain (explains where inherited methods live):
`PurchaseReceipt → BuyingController` (`erpnext/erpnext/controllers/buying_controller.py:33`)
`→ SubcontractingController` (`erpnext/erpnext/controllers/subcontracting_controller.py:27`)
`→ StockController` (`erpnext/erpnext/controllers/stock_controller.py:86`) `→ AccountsController`.
Selling docs: `DeliveryNote/SalesOrder → SellingController → StockController`.

---

## 1. Purchase Order → Purchase Receipt

**PR→PO linkage.** `Purchase Receipt Item` carries `purchase_order` (Link, read_only/no_copy, old fieldname
`prevdoc_docname`) at `erpnext/erpnext/stock/doctype/purchase_receipt_item/purchase_receipt_item.json:550-561`,
and `purchase_order_item` — **a Data field, not a Link** — storing the PO Item child row `name`
(`purchase_receipt_item.json:612-625`). Same pattern for `material_request`/`sales_order`/`purchase_invoice`.
Reverse-doc validation config: `purchase_receipt.py:306-318` (`ref_dn_field: "purchase_order_item"`,
`compare_fields` project/uom/item_code, `is_child_table: True`, `allow_duplicate_prev_row_id: True`).
Rate consistency only enforced when `Buying Settings.maintain_same_rate` and not return/internal
(`purchase_receipt.py:322-329`). `po_required` throw if Buying Settings demands a PO (`purchase_receipt.py:331-338`).

**Partial receipts / received-qty rollup.** `status_updater` config at `purchase_receipt.py:160-177` rolls
`Purchase Receipt Item.received_qty` up to `Purchase Order Item.received_qty` and computes `per_received`
on the PO (`overflow_type: "receipt"`). A **stock-updating Purchase Invoice** (`update_stock=1`) also
increments PO `received_qty` via `po_detail` join (`purchase_receipt.py:170-176`). PO recomputes
`per_received` with `min(received_qty, qty)` per line so over-receipt on one line cannot push PO% past
ordered (`erpnext/erpnext/buying/doctype/purchase_order/purchase_order.py:641-649`). Return updaters
(`per_returned`) added only when `is_return` (`purchase_receipt.py:214-243`).

**Over-receipt tolerance.** Enforced generically in `status_updater.py`, not inline. `check_overflow_with_allowance`
(`erpnext/erpnext/controllers/status_updater.py:417-464`) computes overflow%, and blocks unless a privileged
role bypasses (with warning). Allowance resolution order (`get_allowance_for`, `status_updater.py:752-818`):
**item-level** `Item.over_delivery_receipt_allowance` first, else **global** `Stock Settings.over_delivery_receipt_allowance`
(`status_updater.py:794-803`). Bypass roles: `Stock Settings.role_allowed_to_over_deliver_receive` (qty),
`Accounts Settings.role_allowed_to_over_bill` (amount) (`status_updater.py:447-451`). Settings fields at
`stock_settings.json:141,264`. Two *separate* over-receipt checks also exist: **inter-company** transfer
(`stock_controller.py:1665-1687`) and **putaway capacity** (`stock_controller.py:1758-1812`, see §2).

**Accepted vs rejected split.** Identity enforced: `qty (accepted) + rejected_qty == received_qty`
(`buying_controller.py:765`, back-fills `received_qty` if blank at `:769-770`). `rejected_warehouse` mandatory
when `rejected_qty` set and must differ from accepted `warehouse` (`subcontracting_controller.py:112-127`).
Ledger split in `update_stock_ledger` (`buying_controller.py:795`): accepted qty → SLE into `d.warehouse` at
`d.valuation_rate`; rejected qty → separate SLE into `d.rejected_warehouse`. **Critical: rejected stock is
valued at 0 by default** — it only gets a real valuation rate if `Buying Settings.set_valuation_rate_for_rejected_materials`
is on (`buying_controller.py:910-928`). GL mirrors this (`purchase_receipt.py:561-565,704-708`).

**QI gating on receipt.** Item flag `inspection_required_before_purchase` (`erpnext/erpnext/stock/doctype/item/item.json:780`).
Gate is `StockController.validate_inspection` (`stock_controller.py:1491`), called from `StockController.validate`
**only when not a return** (`stock_controller.py:94-95`). Doctype→fieldname map at `stock_controller.py:1493-1499`.
If `Stock Settings.allow_to_make_quality_inspection_after_purchase_or_delivery` is set, the gate is skipped
(`stock_controller.py:1522-1531`). Otherwise on submit it throws `QualityInspectionRequiredError` if the row's
`quality_inspection` link is missing (`validate_qi_presence`, `:1538-1547`), plus submission/rejection actions
gated by Stock Settings (`:1549-1577`). Separately `purchase_receipt.py:340` validates any linked QI actually
references this PR/item. **Returns bypass QI entirely.** See §7.

**Programmatic PR from PO.** `make_purchase_receipt` at `purchase_order.py:760`. Header field_map only
`{"supplier_warehouse": "supplier_warehouse"}`, validation `docstatus==1`. Item field_map
(`purchase_order.py:797-806`) carries `name→purchase_order_item`, `parent→purchase_order`, bom, material_request(_item),
sales_order(_item). `postprocess=update_item` sets `target.qty = obj.qty - obj.received_qty` (remaining)
(`purchase_order.py:771-777`). Row `condition`: include only if `abs(received_qty) < abs(qty)` and
`delivered_by_supplier != 1`, plus optional `select_item` for selective receipt (`purchase_order.py:808-812`).
Final `set_missing_values`+`calculate_taxes_and_totals`+`set_use_serial_batch_fields` (`purchase_order.py:753-756`).

**apply_putaway_rule on PR.** Header check `apply_putaway_rule` (`purchase_receipt.py:54`), invoked in
`before_validate` — **never on returns** (`purchase_receipt.py:245-249`). Engine splits one input line into
multiple warehouse rows (see §2).

**Serial/Batch bundle creation on receipt.** Fields `serial_and_batch_bundle` + `rejected_serial_and_batch_bundle`
(Links) on PR item, plus `use_serial_batch_fields` (`purchase_receipt_item.json:1008-1114`). Two paths:
(A) bundle provided by UI → `set_serial_and_batch_bundle` binds it in `validate()` (`stock_controller.py:1028`);
(B) legacy `serial_no`/`batch_no` text → `make_bundle_using_old_serial_batch_fields` in `on_submit`
(`purchase_receipt.py:390` → `stock_controller.py:371`) builds bundles for accepted and rejected qty separately
(`:431-435`), via `SerialBatchCreation(...).make_serial_and_batch_bundle()`
(`erpnext/erpnext/stock/serial_batch_bundle.py:1125`). Receipt direction is Inward. On cancel, bundles marked
`is_cancelled` and `delete_auto_created_batches()` runs (`purchase_receipt.py:468-474`).

---

## 2. Putaway Rule — algorithm, and whether it fights our directed putaway

Doctype: one rule per (item_code, warehouse) — duplicate throw (`putaway_rule.py:47-57`). Fields:
`capacity`, `conversion_factor`, `stock_capacity = conversion_factor * capacity` (`putaway_rule.py:88-89`),
`priority` (>=1, `:59-61`), `disable`. Capacity validated against current stock balance on save (`:73-86`).

**Algorithm** `apply_putaway_rule(doctype, items, company, purpose)` (`putaway_rule.py:103`):
1. `get_ordered_putaway_rules(item_code, company, source_warehouse)` (`:243`) fetches non-disabled rules
   `order_by "priority asc, capacity desc"`, computes `free_space = stock_capacity - current_balance` per rule,
   keeps only `free_space > 0`, re-sorts by `(priority, -free_space)` (`:249-274`). Returns `(at_capacity, rules)`.
2. For each input line, walk rules; allocate `min(pending_stock_qty, rule.free_space)`, floor to whole number if
   the UOM `must_be_whole_number` (`:170-172`), and **emit a new row per rule via `add_row`** stamping the
   `putaway_rule` link (`:163-183`). Decrement `rule.free_space` across lines so multiple lines share capacity.
3. Overflow beyond all rules → `items_not_accomodated` → `show_unassigned_items_message` (blocking msgprint, `:304`).
`add_row` writes `t_warehouse`+`transfer_qty` for Stock Entry Detail, else `warehouse`+`stock_qty`+`received_qty`
and resets `rejected_qty=0`, `serial_and_batch_bundle=""` (`putaway_rule.py:277-301`).

**Independent capacity guard (fires even with the flag OFF).** `StockController.validate_putaway_capacity`
(`stock_controller.py:1758`) runs in `validate` for Purchase Receipt / Stock Entry / Purchase Invoice(update_stock)
/ Stock Reconciliation. **If ANY Putaway Rule row exists at all** (`frappe.get_all("Putaway Rule", limit=1)`,
`:1770`), it sums put qty per matching rule and throws "Over Receipt" if it exceeds available capacity
(`:1809-1812`). This is the collision risk below.

**Does it fight our directed putaway?** Partially, yes. Consequences:
- It operates strictly *at the warehouse level* — capacity per (item, warehouse), FIFO by priority/free-space.
  No bin/zone/aisle/LPN concept; no item mix rules, no dimensional/weight capacity. Too coarse for real directed putaway.
- The `apply_putaway_rule` *checkbox* is opt-in and never runs on returns — easy to leave OFF.
- **But `validate_putaway_capacity` is NOT opt-in**: the mere existence of one Putaway Rule doctype record makes
  every PR/SE/PI/Stock-Recon validate against it. To bypass cleanly, our depot must **not create any Putaway Rule
  records** (keep the table empty) so the guard returns early at `:1770`. If a client uses core Putaway Rules for
  some items, our directed-putaway rows could be rejected by the capacity guard — design assumption: we own putaway,
  Putaway Rule table stays empty.

---

## 3. Inter-company & inter-warehouse transfers

**Material Transfer with transit.** Two fields drive it: `add_to_transit` (Check, fetched from Stock Entry Type,
`stock_entry.py:106`, `stock_entry.json:618-620`) on the outbound leg landing stock in a `warehouse_type=="Transit"`
warehouse, and `outgoing_stock_entry` (Link) on the inbound leg pointing back (`stock_entry.py:128`). "End Transit"
button shows on a submitted `add_to_transit` entry with `per_transferred < 100`
(`erpnext/erpnext/stock/doctype/stock_entry/stock_entry.js:361-373`) and calls `make_stock_in_entry`
(`stock_entry.py:4148-4195`): sets `outgoing_stock_entry` link, `s_warehouse = source.t_warehouse` (pull FROM transit),
`qty = source.qty - source.transferred_qty`; if the row carried a `material_request_item`, inbound `t_warehouse`
comes from the MR Item's final `warehouse` (`:4159-4168`). `set_items_for_stock_in` (`:2619-2634`) throws if already
100% received. Transfer-status lifecycle: outbound submit → MR "In Transit", inbound submit → "Completed"
(`stock_entry.py:562-565`), reverted on cancel (`:603-606`). `per_transferred` rollup only when `outgoing_stock_entry`
set (`update_transferred_qty`, `:3885-3955`). Legacy purposes "Send/Receive at Warehouse" still exist (`:683-693`)
but `add_to_transit` is the live path.

**Material Request types.** Options `Purchase | Material Transfer | Material Issue | Manufacture | Subcontracting |
Customer Provided` (`erpnext/erpnext/stock/doctype/material_request/material_request.json:85`;
`material_request.py:48-54`). Downstream: Purchase→`make_purchase_order` (`:500`); Material Transfer / Material Issue /
Customer Provided→`make_stock_entry` (`:720-809`, warehouse mapping at `:731-757` — Transfer & Customer Provided fill
`t_warehouse`, Material Issue fills only source); Manufacture→`raise_work_orders` (`:812`). Transit shortcut
`make_in_transit_stock_entry(source, in_transit_warehouse)` (`:922-931`). MR status map incl. "Transferred"/"Issued"
plus separate `transfer_status` (Not Started/In Transit/Completed) at `material_request.json:311`.

**Inter-company DN→PR (separate legal entities).** `make_inter_company_purchase_receipt` (`delivery_note.py:1152`)
→ `make_inter_company_transaction("Delivery Note", ...)` (`:1156-1330`). Key remap (`:1165-1174`): DN item's
`target_warehouse` → PR item's `from_warehouse` (PR then receives into its own `warehouse`). Target PR gets
`is_internal_supplier=1`, `inter_company_reference`, supplier/company/price-list from `get_inter_company_details`
(`:1208-1214`). Party resolution: finds `Supplier` with `is_internal_supplier=1, represents_company=doc.company`
(`erpnext/erpnext/accounts/doctype/sales_invoice/sales_invoice.py:2556-2614`); `validate_inter_company_transaction`
requires buying+selling price lists (unless internal transfer) and matching currencies (`:2617-2640`). Qty guard:
`target.qty = qty + returned_qty - received_qty`, skip fully-received lines (`delivery_note.py:1292-1294,1322`).

**Single-document internal transfer (intra-company).** A DN with `is_internal_customer` and per-item
`target_warehouse` posts **both** SLEs itself (outward at `warehouse`, inward at `target_warehouse`) via
`get_sle_for_source_warehouse`/`get_sle_for_target_warehouse` (`erpnext/erpnext/controllers/selling_controller.py:682-748`).
`is_internal_transfer()` = internal-party flag AND `represents_company==company`
(`erpnext/erpnext/controllers/accounts_controller.py:2839-2854`).

---

## 4. Pick List — deep dive (the doc we most build around)

Base class `TransactionBase`, not a StockController — **a Pick List posts NO stock ledger entries itself**
(`pick_list.py:46`). Naming `STO-PICK-.YYYY.-`. Purpose is one of `Material Transfer for Manufacture | Material Transfer
| Delivery` (`pick_list.py:73`). Status options `Draft/Open/Partly Delivered/Completed/Cancelled`
(`pick_list.json:193`); status is a hidden derived field. `delivery_status` (Not Delivered/Fully/Partly, `:233`)
and `per_delivered` (`:239`) track downstream DN progress.

**Creation.** From Sales Order: `create_pick_list` (`erpnext/erpnext/selling/doctype/sales_order/sales_order.py:1896-1974`),
`get_mapped_doc` maps SO→Pick List (`set_warehouse→parent_warehouse`), SO Item→Pick List Item
(`name→sales_order_item`), **Packed Item→Pick List Item** (`name→product_bundle_item`), sets `purpose="Delivery"`,
then calls `set_item_locations()`. `should_pick_order_item` skips fully-delivered, drop-ship, and product-bundle
parent rows (`:1931-1936`). Also creatable from Material Request and Work Order (`set_item_locations` branches on
`self.work_order`/`self.material_request`, `pick_list.py:532-550,1560-1565`).

**Auto-fill location logic** (`set_item_locations`, `pick_list.py:521-640`): aggregate desired qty per
(item, uom, warehouse, batch, so/mr ref) (`aggregate_item_qty`, `:642-673`), then per item call
`get_available_item_locations(...)` (`:995`). Source warehouse scoping: `parent_warehouse` (+ all descendants via
`get_descendants_of`) or the Work Order root/source warehouse (`:528-574`). Item-type branches (`:1007-1038`):
- serialized → `get_available_item_locations_for_serialized_item`, ordered by `Serial No.creation` (oldest first, `:1175`);
- batched → `get_available_item_locations_for_batched_item` via `get_auto_batch_nos`, honoring
  `Stock Settings.pick_serial_and_batch_based_on` (FIFO/FEFO config, `pick_list.py:1226`);
- serial+batch → batches FIFO then serials within batch (`:1124-1161`);
- plain → `Bin.actual_qty > 0` ordered by `Bin.creation` (`:1259-1285`).
`get_locations_based_on_required_qty` honors optional `priority_warehouses` first (WO source warehouse), then
walks locations consuming required qty (`:1052-1069`). `get_items_with_location_and_quantity` splits the demand
across locations, flooring for whole-number UOMs (`:940-992`).

**Pick List Item fields** (`erpnext/erpnext/stock/doctype/pick_list_item/pick_list_item.json`): `qty`, `picked_qty`(:55),
`warehouse`(:61), `serial_no`, `batch_no`, `stock_qty`, `sales_order`/`sales_order_item`, `material_request`/
`material_request_item`, `product_bundle_item`(:200), `serial_and_batch_bundle`(:208), `stock_reserved_qty`(:224),
`use_serial_batch_fields`, `delivered_qty`(:250), `actual_qty`. **No `location`/`bin`/`zone` field** — warehouse only.

**Parallel pick-list conflict handling.** There is **NO reservation/lock and NO `considered_selected` field**
(verified: `considered_selected` returns zero hits in erpnext). Conflict avoidance is *best-effort at build time*:
`get_picked_items_details` → `_get_pick_list_items` (`pick_list.py:795-831`) queries OTHER pick lists' Pick List Items
where `status not in (Completed, Cancelled)` and `docstatus != 2`, sums their `picked_qty`(submitted) or `stock_qty`(draft),
and `filter_locations_by_picked_materials` (`:1097-1121`) subtracts that already-claimed qty from available locations.
`validate_stock_qty` on save re-checks `picked_qty <= Bin.actual_qty` / batch qty (`:126-167`). **Race window exists**:
two simultaneously-editing pick lists can both pass and over-allocate; only insufficient *actual* stock at DN post
would ultimately fail. This is exactly where our own reservation/allocation layer must sit.

**What "picked" does.** On submit (`on_submit`, `pick_list.py:277-284`): builds/submits serial-batch bundles,
`update_status`, `update_bundle_picked_qty`, `update_reference_qty`, `update_sales_order_picking_status`,
`update_prevdoc_status`. It **writes `picked_qty` back onto Sales Order Item / Packed Item** via bulk_update
(`update_sales_order_item_qty`, `:449-458`) and recomputes SO `per_picked` (`update_picking_status`,
`sales_order.py:701-727`; over-pick guarded by `Stock Settings.over_picking_allowance`, `:716-725`).
Picking does **NOT create a Stock Reservation Entry automatically** — but a submitted Pick List *can* create SREs on
demand via the whitelisted `create_stock_reservation_entries` (`pick_list.py:469-494`). Conversely you **cannot pick a
Sales Order that already has reserved stock** (`validate_sales_order`, `:244-261`; same guard in `create_pick_list`,
`sales_order.py:1900-1908`). Bundle picking computes whole bundles pickable from components
(`_compute_picked_qty_for_bundle`, `:859-871`).

**Scan mode.** Fields `scan_barcode` (Data, options "Barcode", `pick_list.json:155`), `scan_mode` (Check —
"picked qty won't automatically be fulfilled on submit", `:167`), `prompt_qty` (`:173`). With `scan_mode` OFF and
`picked_qty==0`, submit auto-sets `picked_qty = stock_qty` (`validate_picked_items`, `pick_list.py:273-275`); with
`scan_mode` ON, submit throws if any row under-picked (`:265-271`). Client uses the shared BarcodeScanner (see §10).

**DN/SI/SE creation from Pick List.** `create_delivery`/`create_delivery_note` (`pick_list.py:1288-1342`) groups
locations by (customer, addresses), builds a DN per group **via the Sales Order's own `make_delivery_note`**
(`create_delivery_from_so`, `:1438-1476`) then overlays each mapped item with `against_pick_list`, `pick_list_item`,
`warehouse`, `qty = picked_qty - delivered_qty`, batch/serial (`map_pl_locations`, `:1479-1516`). Product bundle parents
re-added dynamically (`add_product_bundles_to_target`, `:1524-1543`). Locations without SO → `create_delivery_wo_so`
(`:1348-1368`). Multi-pick-list consolidation into one DN: `create_dn_for_pick_lists` (`:1371-1407`). For Material
Transfer/Manufacture purposes → `create_stock_entry` (`:1546-1569`), mapping locations to `s_warehouse` from the pick.

**Immutability caveat.** `on_update_after_submit` throws if the Pick List has Stock Reservation Entries
(`pick_list.py:343-348`) — a submitted+reserved pick list cannot be edited. Cancel delinks/cancels bundles and reverses
SO picked_qty (`on_cancel`, `:350-362`).

**Limitations to design around for wave/zone/cluster picking:**
- One-warehouse-per-line, no bin/zone/aisle granularity; no wave, no cluster/multi-order cart, no pick path/sequence,
  no zone routing, no task assignment to pickers. Core Pick List is a flat single-picker document.
- No hard reservation at pick time (race window above); no partial-pick task loop — it's fulfil-on-submit.
- Batch/serial selection is FIFO/FEFO by global Stock Settings, not per-strategy or per-customer.
- Our depot's wave/zone/batch picking + task engine must sit ABOVE Pick List (or replace its allocation), then emit a
  Pick List (or directly a DN) as the ledger artifact. The `against_pick_list`/`pick_list_item` DN fields and SO
  `picked_qty`/`per_picked` are the integration seams to keep ERPNext's commercial views coherent.

---

## 5. Sales Order fulfillment surface

Per-item: `delivery_date`(:187), `warehouse`(:536), `target_warehouse`(:548), `delivered_qty`(:674),
`ordered_qty`, `picked_qty`(:841), `returned_qty`, `stock_reserved_qty`(:905), `reserve_stock`(:896), `billed_amt`,
inter-transfer `purchase_order`(_item) (`erpnext/erpnext/selling/doctype/sales_order_item/sales_order_item.json`).
**There is no per-line `reserved_qty` field** — reservation lives in `stock_reserved_qty` (SRE-based) and the Bin.
Parent `per_delivered` (Percent) rolls up from DN via `status_updater`; drop-ship path in `update_delivery_status`
(`sales_order.py:681-699`). Status map (`status_updater.py:42-67`): To Deliver and Bill / To Bill / To Deliver /
Completed / Closed / On Hold. Two reservation systems coexist: Bin `reserved_qty` (`update_reserved_qty`,
`sales_order.py:628-651`, explodes bundles) and **Stock Reservation Entries** (item `reserve_stock`, auto if
`Stock Settings.auto_reserve_stock`; created on submit `:517-518`, cancelled on cancel `:551`). Closing:
`update_status`/`close_or_unclose_sales_orders` (`:602-613,980-998`) — a **Closed SO cannot be cancelled** (`:539-540`).

---

## 6. Delivery Note, Packing Slip, Shipment

**make_delivery_note from SO** (`sales_order.py:1150-1310`): DN header map + taxes(reset)/sales-team; `set_missing_values`
calls **`make_packing_list(target)`** to explode bundles (`:1211`); item map `name→so_detail`, `parent→against_sales_order`,
`update_item` nets `delivered_qty` (`:1230-1257`). Serial/batch on DN via `serial_and_batch_bundle`/`serial_no`/`batch_no`
(`delivery_note_item.json:863-903`); from pick list via `set_serial_and_batch_bundle_from_pick_list` (`delivery_note.py:298`).

**Product Bundle explosion** (`erpnext/erpnext/stock/doctype/packed_item/packed_item.py:69-109`): for each item whose
code `is_product_bundle` (`:112-113`), append a `Packed Item` per component with `qty = bundle_item.qty * main.stock_qty`
(`:228-239`) and `warehouse = main.warehouse` (`:242-258`). **The bundle parent is non-stock and moves no inventory;
only components post to the ledger.** Pick-list overrides via `update_packed_item_with_pick_list_info` (`:261-280`).

**Per-item QI on DN.** DN Item `quality_inspection` link (`delivery_note_item.json:511`); gated by Item flag
`inspection_required_before_delivery` through the same `StockController.validate_inspection` (`stock_controller.py:1498`).

**Packing Slip** (`erpnext/erpnext/stock/doctype/packing_slip/packing_slip.py`): header links `delivery_note` (reqd),
`from_case_no`/`to_case_no` (Int), net/gross weights; child `items` reference `dn_detail` (DN Item) OR `pi_detail`
(Packed Item) (`:126-132`). **Draft-DN only** — throws if DN docstatus != 0 (`:79-85`), so packing happens *before* DN
submit. Multiple slips/DN via non-overlapping case-number ranges (`validate_case_nos`, `:87-119`; next case =
`MAX(to_case_no)+1`, `:172-184`). Qty guard `qty <= remaining (qty - packed_qty)` (`:121-156`). Rolls `packed_qty` back
to DN Item/Packed Item (`:39-58`). Created via `make_packing_slip` (`delivery_note.py:1003-1054`) — packs bundle
*components*, excludes bundle parents.

**Shipment** (`erpnext/erpnext/stock/doctype/shipment/shipment.py`): pickup/delivery party+address+contact blocks,
`pickup_date`, `pickup_from`/`pickup_to` time window, free-text `carrier`, `carrier_service`, `awb_number`,
`tracking_url`, `tracking_status`, `incoterm`, `value_of_goods`, `total_weight`. Children: `shipment_parcel`
(**pure dimensions L/W/H/weight/count — no item/DN/warehouse link**, `shipment_parcel.json:16-46`) and
`shipment_delivery_note` (only `delivery_note` Link + `grand_total`, `shipment_delivery_note.json:7-27` — links whole
DNs at header level). Created via `make_shipment` (`delivery_note.py:1057-1135`); note the DN-Item→Shipment-DN map
targets fields that don't exist on the child table, so per-line linkage is not persisted.

**What EXISTS vs what we must ADD for staging/loads/manifests:**
- Exists: Packing Slip (case cartons w/ weights, Draft-DN-scoped), Shipment (carrier, dimensional parcels, contacts,
  tracking, multi-DN grouping), Pick List seams, bundle explosion, transit/internal-transfer warehouses.
- **Missing (no native doctype):** Load/Truck/Manifest grouping multiple shipments or a route; staging-area/dock/bay
  location beyond generic Warehouse; **parcel↔item mapping** (Shipment Parcels are dimensions only); consolidation of
  packing-slip cases into shipment parcels; any LPN/handling-unit. These are ours to build.

---

## 7. Quality Inspection

Doctype `quality_inspection.json`: `reference_type` (reqd) has **exactly 7 options** — `Purchase Receipt, Purchase
Invoice, Subcontracting Receipt, Delivery Note, Sales Invoice, Stock Entry, Job Card` (`:78-82`; NOT Material Request
or PO). `reference_name` Dynamic Link (`:84-95`), `inspection_type` Incoming/Outgoing/In Process (`:66-76`),
`item_code` (reqd, `:101-112`), `sample_size` (`:130-135`), `status` Accepted/Rejected/Cancelled default Accepted
(`:232-239`), plus `batch_no`, `item_serial_no`, and a hidden `child_row_reference` tying a QI to one transaction
child row.

**Acceptance evaluation** (`quality_inspection.py`): per reading, formula path uses
`frappe.safe_eval(reading.acceptance_formula, None, data)` (`:310-335`) with data `reading_1..reading_10` + `mean`
(`:337-366`); min/max path checks every populated reading is within `[min_value, max_value]` (`:283-308`). Parent
status = Rejected if any reading Rejected, else Accepted (`:264-281`). Template pulled from
`Item.quality_inspection_template` or BOM (`get_template_details`, `quality_inspection_template.py:29-46`).

**Item triggers**: `inspection_required_before_purchase` (`item.json:780`), `inspection_required_before_delivery`
(`item.json:790`). **Enforcement**: `StockController.validate_inspection` (`stock_controller.py:1491-1577`) — presence
throws `QualityInspectionRequiredError` on submit; submission/rejection actions gated by Stock Settings
`action_if_quality_inspection_is_not_submitted` / `..._is_rejected` (values "Stop" vs alert). Stock-Entry purpose
gating uses `QI_INCOMING_PURPOSES`/`QI_OUTGOING_PURPOSES` constants (`stock_controller.py:49-83`). Bypass switch:
`allow_to_make_quality_inspection_after_purchase_or_delivery`.

**Can our app trigger/consume QI without core changes? YES.** QI is an independent submittable keyed by
`reference_type`+`reference_name`+`item_code`(+`batch_no`/`child_row_reference`). Its `on_submit`/`on_cancel` call
`update_qc_reference` (`quality_inspection.py:215-262`) which writes the `quality_inspection` link back onto the exact
transaction child row (matched on parent+item_code, optionally batch_no or `child_row_reference`). So:
- **Receiving holds**: set `action_if_quality_inspection_is_rejected="Stop"` — a Rejected QI blocks the receiving
  document's submit via `QualityInspectionRejectedError`. Pure configuration, no code.
- **Returns disposition**: read QI `status`/readings and drive a return or quarantine transfer.
- **Caveat**: QI has no "hold warehouse" and no disposition workflow — our depot must model quarantine routing itself.
  QI only accepts/rejects and links back. All Quality Inspection doc-events are hookable from a custom app.

---

## 8. Returns (`erpnext/erpnext/controllers/sales_and_purchase_return.py`)

`is_return` + `return_against` on DN/PR. `validate_return` runs only if `is_return`; `validate_return_against`
(`:32-83`) checks reference exists, party matches, return posting datetime >= original (`:64-67`), same conversion
rate. `validate_returned_items`/`validate_quantity` (`:86-229`) enforce return qty is negative and not exceeding
`reference_qty - already_returned` (`StockOverReturnError`, `:18-19`). `make_return_doc` (`:423-731`) sets `is_return=1`,
`return_against`, negates qty (`target_doc.qty = -1 * source_doc.qty`, `:522`, minus already-returned).

**Return stock re-entry.** Return qty is **negative**; sign flips ledger direction. In
`make_serial_batch_bundle_for_return` (`:1224-1271`) transaction type is inverted — a **sales return is an Inward**
movement (goods re-enter), a purchase return is Outward. Serial/batch: already-returned serials/batches subtracted so
you can only re-enter not-yet-returned units (`:658-698,879-969`); purchase returns verify batch availability in
warehouse (`:1193-1197`).

**Sales return to quarantine warehouse — supported directly.** `make_return_doc` reads
`Company.default_warehouse_for_sales_return` and stamps it on `set_warehouse` and each return line
(`:427-429,460-462,604-605,626-627`). Warehouse is NOT copied from the original — it comes from the Company default and
the return-line `warehouse` is editable. **So "returns into quarantine" = set that Company default (or override per row)
to a quarantine warehouse.** Purchase returns track `warehouse` + `rejected_warehouse` separately with a
`return_qty_from_rejected_warehouse` flag (`:316-375,548-567`).

---

## 9. Kitting: Product Bundle vs Stock Entry Repack

**Product Bundle** (`erpnext/erpnext/selling/doctype/product_bundle/product_bundle.py`): parent is **forced non-stock**
— `validate_main_item` throws if `new_item_code` is a stock item or fixed asset (`:74-80`). It generates NO stock
movement; it only drives the packing list (`make_packing_list`, §6) to explode components at sales time. No BOM, no
valuation, no assembly. Suits *virtual/sales* bundles only.

**Stock Entry "Repack"** (`erpnext/erpnext/stock/doctype/stock_entry/stock_entry.py`): rows with only `s_warehouse` are
consumed; rows flagged `is_finished_item` with `t_warehouse` are produced. Consumed valuation is summed
(`set_rate_for_outgoing_items`, `:1504-1518`) and rolled into finished item(s) via
`get_basic_rate_for_repacked_items = outgoing_cost / finished_qty` (`:1539-1555`); additional costs distributed only to
finished rows (`distribute_additional_costs`, `:1624-1646`); `valuation_rate = basic_rate + (additional+landed)/qty`
(`:1648-1661`). **This is the correct primitive for physical warehouse kitting/de-kitting** — it consumes component
stock and produces a stockable kit (or reverses to components) with proper valuation. Product Bundle does not move
stock. (For BOM-driven assembly, Manufacture/Work Order is the alternative.)

---

## 10. Barcode support — exactly what our scan service must add

**Item Barcode** (`erpnext/erpnext/stock/doctype/item_barcode/item_barcode.json`): fields `barcode` (unique, reqd),
`barcode_type`, `uom`. `barcode_type` options: `EAN, UPC-A, CODE-39, EAN-13, EAN-8, GS1, GTIN, GTIN-14, ISBN, ISBN-10,
ISBN-13, ISSN, JAN, PZN, UPC` (`item_barcode.json:28`). Validation (`item.py:513-546`) checksum-verifies only the
known library types via `convert_erpnext_to_barcodenumber` (`item.py:1173-1195`); **GS1/GTIN/GTIN-14 pass through
UNCHANGED and are NOT checksum-validated** — accepted as free text.

**Server scan API** `erpnext.stock.utils.scan_barcode(search_value, ctx)` (`erpnext/erpnext/stock/utils.py:576-642`),
whitelisted. **Exact-equality match only, first hit wins**, cached 120s: (1) Item Barcode `barcode==value` →
`{barcode, item_code, uom}`; (2) Serial No by name → `{serial_no, item_code, batch_no}`; (3) Batch by name →
`{batch_no, item_code}` (throws if item is serialized); (4) Warehouse by name → `{warehouse}`; (5) else `{}`.
`_update_item_info` (`:645-665`) enriches with `has_batch_no`, `has_serial_no`, `default_warehouse`. **No substring/
prefix parsing** — a scanned string must equal a stored barcode/serial/batch/warehouse name.

**GS1 parsing — DEFINITIVELY ABSENT.** Grep of all stock Python for `gs1`/`application identifier`/`gtin` yields only
the `"GS1"` label literal (`item_barcode.py:25`) and a test fixture (`item/test_item.py:705`). **No Application
Identifier parsing, no GTIN extraction, no FNC1/AI decoding anywhere in core** (Python or `barcode_scanner.js`).
Client-side `erpnext.utils.BarcodeScanner` (`erpnext/erpnext/public/js/utils/barcode_scanner.js`) sends the raw value
verbatim to the server and does no parsing (`:39,93-104`); used by `stock_entry.js` and `pick_list.js:285-296`.

**Consequence for our scan-resolution service:** we must implement (a) GS1-128 / DataMatrix AI parsing —
`(01)` GTIN, `(10)` batch, `(17)` expiry, `(21)` serial, `(00)` SSCC — splitting composite scans; (b) GTIN→Item
resolution (14-digit padding/normalization the core lacks); (c) LPN/SSCC resolution (no core concept); (d) location
(bin) scans (core only resolves whole warehouses). Core's `scan_barcode` is a usable fallback for single-token item/
serial/batch/warehouse lookups once we've parsed the composite.

---

## 11. Landed cost / valuation on receipt (constraints only)

PR item `valuation_rate = (net_rate + item_tax_amount + landed_cost_voucher_amount + rm_supp_cost) / qty_in_stock_uom`
(`buying_controller.py:407-488`). LCV back-writes `landed_cost_voucher_amount` and re-posts: `update_landed_cost`
re-runs valuation, `db_update`s PR items, then **cancels + re-posts SLE/GL and calls `repost_future_sle_and_gle`**
(`erpnext/erpnext/stock/doctype/landed_cost_voucher/landed_cost_voucher.py:289-350`). Both fields are `allow_on_submit`.
**Constraint for receiving flows:** LCV applies only to a *submitted* PR and **rewrites valuation retroactively**,
forcing a full stock-ledger repost of that receipt and everything after it — landed cost is not known at initial
receipt time. Our depot should treat receipt valuation as provisional and expect async reposts.

---

## 12. Repost / queue interplay & cancellation cascades

**Which docs trigger reposts.** `repost_future_sle_and_gle` is called on submit/cancel by Purchase Receipt, Delivery
Note, Stock Entry, Stock Reconciliation, Subcontracting Receipt, Sales/Purchase Invoice(update_stock), Asset
Capitalization (grep confirms 8 callers). It creates a **Repost Item Valuation** background job if `force` (always on
cancel, `stock_controller.py:1838-1839`), OR `future_sle_exists` (a later-dated SLE for same item/warehouse exists),
OR `repost_required_for_queue` (`stock_controller.py:2200-2226` — same item/warehouse consumed twice in one voucher
under FIFO/LIFO). Item-based vs voucher-based reposting toggled by `Stock Reposting Settings.item_based_reposting`
(`:1842-1850`). **High-volume implication:** any back-dated receipt/transfer/adjustment, or repeated item/warehouse
lines within a voucher under queue valuation, spawns a repost that recomputes all downstream SLE/GL. Our depot's
high-throughput confirmations should post **in chronological order** and avoid back-dating to minimize repost storms;
reposts are async and can lag.

**Cancellation cascades.** Submitted docs are immutable; edits go through cancel+amend. Cancel is blocked if a
downstream submitted doc exists — e.g. PR `on_cancel` throws if a submitted Purchase Invoice references it
(`purchase_receipt.py:436-458`); it reverses `update_prevdoc_status`, `update_stock_ledger`, GL, and reposts
(`:460-467`). `ignore_linked_doctypes` on PR includes GL Entry, Stock Ledger Entry, Repost Item Valuation, Serial and
Batch Bundle (`:468-473`) so those are auto-handled rather than blocking. **QI does NOT block cancellation of its
target** — QI links via `reference_type`/`reference_name` and on the *transaction's* cancel the QI simply loses its
back-reference; cancelling the QI itself calls `update_qc_reference(remove_reference=True)` to strip the link
(`quality_inspection.py:202-262`). Serial/Batch Bundles are marked `is_cancelled` and detached (Pick List
`delink_serial_and_batch_bundle`, `pick_list.py:364-378`; PR `delete_auto_created_batches`).

**Immutability constraints shaping our "confirm" flows:** once submitted, PR/DN/SE/Pick List item qtys/warehouses are
fixed; a submitted Pick List with Stock Reservation Entries cannot even be edited (`pick_list.py:343-348`). Corrections
require cancel (which cascades reposts and is blocked by downstream submitted docs). **Design: our task engine should
keep physical execution and adjustments in OUR mutable documents and only *emit* the ERPNext ledger document at the
point of commercial truth (confirm), because that document then becomes hard to change.**

---

## Design consequences for foundation / depot

- **We own directed putaway; keep the core Putaway Rule table EMPTY.** `validate_putaway_capacity` fires for
  PR/SE/PI/Stock-Recon whenever *any* Putaway Rule record exists (`stock_controller.py:1770`), and it only understands
  (item, warehouse) capacity. One stray rule can reject our own multi-bin putaway rows. Never create Putaway Rule docs;
  never set the `apply_putaway_rule` checkbox. Our putaway (bin/zone/LPN, mix/weight rules) lives above warehouses.
- **Pick List has no reservation and no `considered_selected`/lock** — parallel pick lists share a race window
  (`_get_pick_list_items` is best-effort at build time only). Our task engine MUST provide the hard allocation/
  reservation layer (LPN/bin-level) and treat Pick List as a downstream ledger artifact, integrating via DN
  `against_pick_list`/`pick_list_item` and SO `picked_qty`/`per_picked`. Core Pick List is single-warehouse,
  single-picker, fulfil-on-submit — no wave/zone/cluster/path natively.
- **Stock is warehouse-granular everywhere** (Pick List Item, Bin, SLE) — there is NO bin/zone/aisle/LPN in core.
  Model a Warehouse per physical bin OR (better) keep bins/LPNs in our app and post to a small set of ERPNext
  warehouses (receiving, stock, staging, quarantine, rejected). Rejected has first-class support: `rejected_warehouse`,
  `is_rejected_warehouse` flag (`pick_list.py:1724-1731`), Transit via `warehouse_type=="Transit"`.
- **Quarantine/QA-hold is achievable without core changes.** Route rejected/held receipts to a quarantine warehouse
  (PR `rejected_warehouse`, or a Material Transfer), gate release with QI (`action_if_quality_inspection_is_rejected=
  "Stop"` for hard holds), and drive disposition ourselves. QI can be created/consumed programmatically against all 7
  reference types with `child_row_reference` for line-level holds. But rejected stock defaults to **zero valuation**
  unless `Buying Settings.set_valuation_rate_for_rejected_materials` is on — decide this per client.
- **Kitting = Stock Entry "Repack"** (physical, valued, stockable kit); **Product Bundle = sales-only** virtual bundle
  (parent is non-stock, explodes into Packed Items at DN time). De-kitting is a reverse Repack. Do not use Product
  Bundle for physical assembly.
- **Barcode/GS1 is almost entirely ours to build.** Core does exact-string lookup of item-barcode/serial/batch/
  warehouse only (`scan_barcode`), zero GS1/AI parsing, GTIN not even checksum-validated. Our scan-resolution service
  must parse GS1-128/DataMatrix AIs, normalize GTIN→Item, and add LPN/SSCC + bin-location resolution, then optionally
  fall back to core `scan_barcode` for single tokens.
- **Emit ERPNext documents only at commercial-truth points; keep execution mutable in our apps.** Submitted PR/DN/SE/
  Pick List are immutable and expensive to reverse (cancel cascades + reposts, blocked by downstream submitted docs).
  Our confirm step is a one-way gate — model retries/partials/adjustments in our documents beforehand.
- **Post in chronological order; avoid back-dating.** Back-dated or duplicate item/warehouse lines under FIFO/LIFO
  spawn async Repost Item Valuation jobs that recompute downstream ledgers (`repost_future_sle_and_gle`,
  `repost_required_for_queue`). At WMS volume this is a throughput risk — batch confirmations forward-dated.
- **Inter-company and internal transfers are first-class.** For one legal entity across warehouses, a single DN with
  `is_internal_customer` + item `target_warehouse` posts both legs. Across entities, DN→`make_inter_company_purchase_receipt`
  (target_warehouse→from_warehouse). Multi-leg moves via Material Transfer + `add_to_transit` (Transit warehouse) then
  `make_stock_in_entry`. Our transfer/ASN flows should map onto these rather than inventing parallel ledger postings.
- **Staging/loads/manifests do not exist in core** (Shipment parcels are dimension-only, no item/DN-line link; no
  Load/Truck/Manifest/dock). Packing Slip is Draft-DN-scoped case cartons. We must build load/manifest/staging and the
  parcel↔item↔LPN mapping, linking out to Shipment (carrier/tracking) and DN as the ledger.
- **Receiving links & tolerances:** PR↔PO via `purchase_order` (Link) + `purchase_order_item` (Data row-name); partial
  receipt is native (`received_qty`/`per_received`); over-receipt tolerance is item-then-global with a bypass role;
  `make_purchase_receipt(PO)` maps remaining qty (`qty - received_qty`) and excludes drop-ship — use it (or replicate
  its field maps) for ASN-driven receipts. Serial/batch enter via Serial and Batch Bundle (accepted and rejected get
  separate bundles).
