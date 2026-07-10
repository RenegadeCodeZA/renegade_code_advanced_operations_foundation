# 04 — ERPNext Manufacturing Touchpoints & HRMS Employee-Performer Pattern

Pre-design research memo. Purpose: ensure the shared **foundation** app (locations, handling units/LPN,
generic directed-work Task engine, scanning, labels, events, genealogy) does not paint a future
**manufacturing (MES / finite-capacity scheduling)** app into a corner, and that our Task engine's
**Employee performer** pattern is HRMS-correct.

- Versions: ERPNext v16.26.2, HRMS v16.12.0, Frappe v16 (per source drop).
- All citations are **relative to the source root** `…/scratchpad/v16-src/`, which contains `erpnext/`, `frappe/`, `hrms/`
  (note the real nesting is `erpnext/erpnext/…`, `hrms/hrms/…`, `frappe/frappe/…`).
- **We implement NO manufacturing and NO shift/attendance/payroll now.** This memo catalogs *shapes* so the
  foundation's seams line up later without schema surgery.

---

# RESEARCH AREA A — ERPNext Manufacturing Touchpoints (forge-readiness)

## A1. Work Order — lifecycle, warehouses, transfer, produced-qty, serial/batch

**Doctype:** `erpnext/erpnext/manufacturing/doctype/work_order/work_order.py` (controller, 3080 lines),
`…/work_order.json` (schema). Submittable (`work_order.json:740`), naming `MFG-WO-.YYYY.-` (`:106-114`).

**Statuses** (single Select, read-only, `work_order.json:116-128`):
`Draft, Submitted, Not Started, In Process, Stock Reserved, Stock Partially Reserved, Completed, Stopped, Closed, Cancelled`.
Status is **derived, not hand-set** — `get_status()` computes it from stock movements
(`work_order.py:663-705`): `Not Started` → `In Process` once `material_transferred_for_manufacturing > 0`
or `skip_transfer` (`:673-674`); `Completed` when `produced_qty + process_loss_qty >= qty` (`:676-679`);
`Stock Reserved` / `Stock Partially Reserved` derived from reserved rows when `reserve_stock` (`:694-703`);
also flips to `In Process` if any operation is not `Pending` (`:690-692`). `update_status()` is the public entry
and refuses to overwrite `Closed` (`:650-661`). Stop/Close are explicit whitelisted transitions:
`stop_unstop()` (`:2680`), `close_work_order()` (`:2751`) — and **close is blocked while any Job Card is
`Work In Progress`** (`:2757-2770`).

**Key fields** (`work_order.json`): `production_item`, `bom_no`, `qty`, `source_warehouse` (raw mtl),
`wip_warehouse` (WIP), `fg_warehouse` (target), `scrap_warehouse`; `required_items` table (Work Order Item);
`operations` table (Work Order Operation); `transfer_material_against` = **`Work Order` | `Job Card`**
(`:360-368`) — the switch that decides whether WIP transfer is one lump vs per-operation;
`skip_transfer` (`:186-192`), `from_wip_warehouse` (backflush from WIP, `:256-261`);
tracking counters `material_transferred_for_manufacturing`, `produced_qty`, `process_loss_qty`,
`additional_transferred_qty`, `disassembled_qty` (all read-only, `no_copy`); FG serial/batch:
`has_serial_no`, `has_batch_no`, `batch_size` (`:546-568`); `reserve_stock` (`:624-630`);
`track_semi_finished_goods` (`:616-623`, drives the multi-level "semi-FG per operation" path — mostly a no-op
short-circuit in the simple flow, e.g. `update_work_order_qty` returns early `:711-712`).

**Material Transfer to WIP** — a **Stock Entry** with `purpose = "Material Transfer for Manufacture"`.
Factory: module-level `make_stock_entry(work_order_id, purpose, qty, …)` (`work_order.py:2587-2645`).
For transfer it sets `to_warehouse = wip_warehouse` (`:2615-2617`); for manufacture it sets
`from_warehouse = source (if skip_transfer) else wip` and `to_warehouse = fg_warehouse` (`:2618-2624`);
calls `stock_entry.get_items()` to explode the BOM (`:2639`).

**Manufacture entry** — Stock Entry `purpose = "Manufacture"`; **one voucher carries both consumption
(raw rows, `is_finished_item=0`) and production (FG row, `is_finished_item=1`)**. Produced/transferred counters
are recomputed from submitted Stock Entries, never trusted from the form:
`get_transferred_or_manufactured_qty()` sums `Stock Entry Detail.transfer_qty` where `is_finished_item=1`
for Manufacture, else `Sum(fg_completed_qty)` (`work_order.py:796-817`); `update_work_order_qty()` writes
`produced_qty` / `material_transferred_for_manufacturing` and **throws `StockOverProductionError`** past the
allowance % (`:707-748`). `process_loss_qty` summed from Stock Entries (`:819-829`).

**Skip transfer / backflush:** `skip_transfer` (no WIP move) and `from_wip_warehouse` (consume from WIP)
alter the source warehouse in the manufacture entry (`:2619-2623`). Global backflush policy lives in
Manufacturing Settings `backflush_raw_materials_based_on` = **`BOM` | `Material Transferred for Manufacture`**
(`manufacturing_settings.json:96-99`) — i.e. consume per BOM explosion vs per what was actually staged.

**Serial/Batch on production (auto creation?):** gated by Manufacturing Settings
`make_serial_no_batch_from_work_order` (`manufacturing_settings.json:151-153`). When on, `before_submit`
→ `create_serial_no_batch_no()` (`work_order.py:860-992`): batches via `create_batch_for_finished_good()`
(honours `batch_size`, requires Item `create_new_batch`, `:994-1030`); serials pre-created **`Inactive`** and
stamped with `work_order` back-ref via `make_serial_nos()` bulk insert (`:1032-1095`). At manufacture time the
Stock Entry binds those pre-made serials into a **Serial and Batch Bundle** on the FG row
(`set_serial_no_batch_for_finished_good`, `stock_entry.py:3994-4023`; reads Inactive serials by
`work_order` at `:4025-4042`).

**Qty/produced tracking:** WO holds `qty` (planned), `produced_qty`, `material_transferred_for_manufacturing`,
`process_loss_qty`, `disassembled_qty`; Work Order Item holds `required_qty / transferred_qty / consumed_qty /
returned_qty` (`work_order_item.json:82-153`) plus availability snapshots `available_qty_at_source_warehouse`
/ `available_qty_at_wip_warehouse` and `stock_reserved_qty` (`:122-183`). Consumed/transferred recomputed from
Stock Entries in `update_required_items` → `update_transferred_qty_for_required_items` (`work_order.py:1574-1709`).

**On submit** (`work_order.py:863-881`): validate warehouses, update SO/MR/planned/ordered qty, reserve stock,
and **`create_job_card()`** — job cards are auto-spawned per operation at submit time.

## A2. Job Card — closest analog to our Task engine

**Doctype:** `erpnext/erpnext/manufacturing/doctype/job_card/job_card.py` (1872 lines), `…/job_card.json`.
Submittable (`job_card.json:696`), naming `PO-JOB.#####` (`:287-294`), roles System Manager /
Manufacturing User / Manufacturing Manager (`:704-749`).

**Statuses** (`job_card.json:270-276`):
`Open, Work In Progress, Partially Transferred, Material Transferred, On Hold, Submitted, Cancelled, Completed`.
Derived centrally in `set_status()` (`job_card.py:1223-1268`): docstatus base map
`{0:Open,1:Submitted,2:Cancelled}`; any `time_logs` → `Work In Progress` (`:1231-1232, 1253-1254`);
raw-material transfer state → `Partially Transferred` / `Material Transferred` from Job Card Item
`transferred_qty vs required_qty` (`:1234-1251`); `On Hold` when `is_paused` (`:1261-1262`); `Completed` when
qty satisfied (`:1256-1259`). Every `set_status` also pushes workstation status (`:1267-1268`).

**Structure / shape (design-critical — catalog for our Task to wrap later):**
- Header: `work_order` (reqd), `operation` (reqd, Link Operation), `workstation` (reqd) / `workstation_type`,
  `for_quantity`, `bom_no`, `source_warehouse`, `wip_warehouse`, `target_warehouse`, `posting_date`,
  `expected_start_date` / `expected_end_date`, `actual_start_date` / `actual_end_date`, `total_time_in_mins`,
  `total_completed_qty`, `transferred_qty`, `manufactured_qty`, `process_loss_qty`, `pending_qty`,
  `operation_id` (→ Work Order Operation row), `operation_row_id`, `sequence_id`, `is_corrective_job_card`,
  `for_job_card`, `is_paused`, `project`, `serial_and_batch_bundle`, `barcode` (`job_card.json:106-693`).
- **Employee link is NOT a header FK.** `employee` is a **Table MultiSelect over `Job Card Time Log`**
  (`job_card.json:400-407`) — i.e. performers are *derived from the time-log rows*, kept in sync by
  `set_employees()` (`job_card.py:1380-1384`), which dedupes time-log employees into the `employee` table.
- **Child tables:** `time_logs` (Job Card Time Log — actuals), `scheduled_time_logs`
  (Job Card Scheduled Time — planned slots), `items` (Job Card Item — per-op raw materials),
  `sub_operations` (Job Card Operation — checklist steps), `secondary_items`, `corrective` refs.

**Job Card Time Log** (`erpnext/erpnext/manufacturing/doctype/job_card_time_log/job_card_time_log.json`):
`employee` (Link Employee, **filtered to `status = Active`**, `:52-58`), `from_time`, `to_time`,
`time_in_mins`, `completed_qty`, `operation` (sub-op). This is the atom of "who did what, when, how much."

**How employees log time (start/complete API — hooks for our Task):** all whitelisted:
- `Job Card.start_timer(**kwargs)` (`job_card.py:1479-1491`) → `add_time_logs(from_time, employees)`.
- `Job Card.complete_job_card(**kwargs)` (`:1493-1549`) → validates pending/process-loss, appends `to_time` +
  `completed_qty`, optionally `auto_submit` and makes the semi-FG Stock Entry.
- `Job Card.pause_job` / `resume_job` (`:1291-1317`) — toggle `is_paused`, open/close an in-flight log.
- module-level `make_time_log(kwargs)` (`:1648-1657`) — the generic desk/scanner entry: loads the card,
  `validate_sequence_id()`, `add_time_log()`, `set_status(update_status=True)`.
- Core mutator `add_time_log(args)` (`:636-671`): on `complete_time` closes the open row and stamps
  `completed_qty` on the last row; on `start_time` appends a new open row **per employee**
  (multi-operator support). `add_time_logs_for_employess` (`:1418-…`) fans out across the employee list.

**Time-log validation & finite capacity (the scheduling heart):** `validate_time_logs()`
(`job_card.py:310-347`) enforces `from<to`, computes `time_in_mins`, and runs overlap checks. Two overlap
constraints, both raising `OverlapError`:
1. **Per-employee:** an employee cannot be on two open cards at once —
   `get_open_job_cards(employee)` (`:487-508`) + a hard throw *"Employee … is currently working on another
   workstation"* in `get_overlap_for` (`:375-381`).
2. **Per-workstation capacity:** `Workstation.production_capacity` (default 1) sets how many cards may run in
   parallel; `has_overlap()` runs a **greedy interval-partitioning** algorithm — it packs candidate time-logs
   into `production_capacity` lanes and throws once lanes are exhausted (`:369-427`). Capacity==1 → any
   concurrent log overlaps (`:395-396`). When only `workstation_type` is set, it auto-picks a free workstation
   of that type by time-slot (`get_workstation_based_on_available_slot`, `:510-535`).

**How Job Cards drive WIP transfer per operation:** when `transfer_material_against == "Job Card"`, each card
transfers its own raw materials. `get_required_items()` (`:734-771`) pulls Work Order Item rows matching this
op (`operation`/`operation_row_id`) prorated by `for_quantity/qty`. `make_stock_entry(source_name)`
(`:1722-1787`) maps Job Card → Stock Entry (`purpose = "Material Transfer for Manufacture"`, `to = wip`),
transferring only `required_qty - transferred_qty`. `make_material_request(source_name)` (`:1691-1719`) maps
to a Material Request instead. `set_transferred_qty()` (`:1174-1202`) re-sums from Stock Entries and rolls the
min-across-operations up into the WO's `material_transferred_for_manufacturing` (`:1204-1221`).

**Sequence enforcement:** `validate_sequence_id()` (`:1319-1374`) blocks completing an operation until all
Work Order Operations with a **lower `sequence_id`** are complete (throws `OperationSequenceError`); also caps
this op's completed qty at the prior op's. Operations sharing a `sequence_id` run in **parallel**
(BOM Operation `sequence_id` help text, `bom_operation.json:151-157`). `validate_operation_id()` guards the
card's op actually belongs to its WO (`OperationMismatchError`, `:1274-1289`).

**Rollup to Work Order:** `on_submit`/`on_cancel` → `update_work_order()` (`:954-981`) writes the matching
Work Order Operation row's `completed_qty / actual_operation_time / actual_start_time / actual_end_time`
(`update_work_order_data`, `:1027-1066`), recomputes operating cost and WO actual dates, and forces WO
`status = "In Process"`.

**Corrective operations:** `is_corrective_job_card` + `for_job_card` (`job_card.json:374-399`);
`make_corrective_job_card(source_name, operation, for_operation)` (`:1843-1871`) clones a card with fresh
time-logs; corrective cost rolls into WO `corrective_operation_cost` only if the Manufacturing Settings flag is
set (`:958-963, 997-1008`).

**Work Order Operation** child (`…/work_order_operation/work_order_operation.json`): status
`Pending | Work in Progress | Completed` (`:91-95`); holds `completed_qty, process_loss_qty, pending_qty,
sequence_id, workstation, workstation_type, planned_start_time, planned_end_time, actual_start_time,
actual_end_time, time_in_mins, bom, finished_good`. This is the per-operation state the Job Card writes back to.

## A3. BOM / Routing / Workstation — capacity & routing today

**BOM** (`…/bom/bom.json`): `item`, `quantity`, `with_operations` (`:188-191`), `routing` (Link Routing,
`:282-285`), `operations` (Table **BOM Operation**, `:289-292`), `items` (Table BOM Item, components),
`exploded_items` (Table **BOM Explosion Item**, multi-level flatten, `:410-413`), `transfer_material_against`
(`Work Order | Job Card`, `:237-240`), `inspection_required` / `quality_inspection_template`,
`track_semi_finished_goods`. Exploded items are the source of Work Order `required_items` via
`get_bom_items_as_dict(fetch_exploded=use_multi_level_bom)` (`work_order.py:1625-1628`).

**Routing** (`…/routing/routing.json`) is intentionally thin: `routing_name`, `disabled`, `operations`
(Table BOM Operation, `:27-32`). It is a reusable operation list copied into a BOM.

**BOM Operation** (`…/bom_operation/bom_operation.json`): `operation`, `sequence_id`
(*"keep the same sequence ID to run operations in parallel"*, `:151-157`), `workstation` /
`workstation_type`, `time_in_mins`, `fixed_time` (time independent of qty, `:103-108`), `batch_size`,
`hour_rate`, plus semi-FG fields `finished_good` / `bom_no` / `finished_good_qty`, and per-op warehouse/skip
flags. `Operation` doctype adds `create_job_card_based_on_batch_size` (used by `split_qty_based_on_batch_size`,
`work_order.py:2779-2792`).

**Workstation capacity fields** (`…/workstation/workstation.json`):
`production_capacity` (Int, default 1, *"Run parallel job cards in a workstation"*, `:94-102`) — **the only
finite-capacity knob**; `holiday_list` (`:88-93`); `working_hours` (Table Workstation Working Hour, `:82-87`);
`total_working_hours`; `plant_floor`, `warehouse`; `status` (`Production/Off/Idle/Problem/Maintenance/Setup`,
`:144-150`); `hour_rate`. `Workstation Type` groups interchangeable stations.

**Where ERPNext does "scheduling" today:** there is **no solver / finite-capacity optimizer**. Scheduling is
*greedy slot-filling at Job Card auto-creation*:
- `Work Order.create_job_card()` (`work_order.py:1097-1112`) loops operations, splits by batch size, and calls
  `prepare_data_for_job_card` → `set_operation_start_end_time` (`:1140-1166`) which chains each op after the
  previous op's end (respecting shared `sequence_id` for parallelism), then the Job Card lays down
  `scheduled_time_logs` avoiding workstation overlap (`schedule_time_logs`/`validate_overlap_for_workstation`,
  `job_card.py:537-560`).
- Gated by Manufacturing Settings `disable_capacity_planning` and `capacity_planning_for_days` (default 30);
  if no slot is found within the window it throws `CapacityError` (`work_order.py:1100-1136`).
- `mins_between_operations` (`manufacturing_settings.json:80-82`) inserts gaps between ops.
So "capacity planning" = forward-scheduling into the first free workstation lane, honoring
`production_capacity`. **This is exactly the seam a real MES/finite-scheduler would replace** — and our Task
engine is well positioned to own that scheduling layer.

## A4. Material staging for production (future WMS seam)

Three native supply paths to WIP, all producing a Stock Entry `purpose = "Material Transfer for Manufacture"`:
1. **Direct from Work Order:** `make_stock_entry(wo, "Material Transfer for Manufacture")`
   (`work_order.py:2587`).
2. **Per Job Card:** `make_stock_entry(job_card)` / `make_material_request(job_card)`
   (`job_card.py:1722, 1691`) when `transfer_material_against == "Job Card"`.
3. **Pick List from Work Order** — the WMS-relevant path: `create_pick_list(source_name, for_qty)`
   (`work_order.py:2908-2950`) maps Work Order Item → Pick List Item (only rows where
   `transferred_qty < required_qty`, prorated to `for_qty`), sets `purpose = "Material Transfer for
   Manufacture"`, and calls **`doc.set_item_locations()`** (`:2948`) — i.e. the Pick List computes
   pick faces/bins. Pick List carries a `work_order` link (`pick_list.py:77, 532-570`), and
   `update_stock_entry_based_on_work_order(pick_list, stock_entry)` (`pick_list.py:1654-1673`) bridges a
   completed pick into the WIP Stock Entry (stamping `work_order`, `bom_no`, `wip_warehouse`, `project`).

**Line-side warehouse concept:** `wip_warehouse` is per-**Work Order** (and per-operation on
Work Order Operation / BOM Operation — `wip_warehouse`, `source_warehouse`, `fg_warehouse` fields), **not** a
first-class "line-side location." A "material staging task" in our WMS would therefore reference:
**Work Order** (+ `wip_warehouse`), **Work Order Item** rows (`required_qty/transferred_qty/source_warehouse`),
optionally **Job Card** (+ its `items` and `wip_warehouse`) when transfer is per-operation, and would emit a
**Pick List** (which already knows how to resolve locations) or a Stock Entry directly.

## A5. Production genealogy — what core gives free

**One Manufacture Stock Entry voucher links both sides.** Stock Entry Detail carries `is_finished_item`
(`:563`), `serial_and_batch_bundle` (`:594`), `s_warehouse`/`t_warehouse`, and `original_item` (substitution
tracking) (`stock_entry_detail.json:99,113,428,563,594`). Consumed raw rows (`is_finished_item=0`, `s_warehouse`
set) each carry their own Serial and Batch Bundle; the FG row (`is_finished_item=1`, `t_warehouse`) carries the
produced bundle (`stock_entry.py:3994-4023`).

**Back-reference edges that exist natively:**
- `Serial No.work_order` — which WO produced this serial (`serial_no.json:230`); also `batch_no` (`:244`).
- `Batch.reference_doctype` / `Batch.reference_name` — which WO/Stock Entry created the batch
  (`batch.json:118-125`), plus `parent_batch` (`:78`), `manufacturing_date` (`:86`), `produced_qty` (`:187`).

**What is missing:** there is **no row-to-row "produced_from / consumed_into" edge**. Genealogy is
*voucher-level*: to reconstruct "which consumed batch/serial went into which produced unit" you traverse
`produced serial/batch → work_order → the Manufacture Stock Entry(s) → consumed rows' bundles`. This is coarse
(all consumption on a voucher is associated with all production on that voucher; no unit-to-unit link, no
cross-voucher chain). **Conclusion: core is insufficient for precise consumed-into/produced-from chains — the
foundation's genealogy primitive earns its keep**, and should be able to attach edges keyed on
(Stock Entry, Serial/Batch Bundle row) so it can later record exact unit-level parentage the core cannot.

---

# RESEARCH AREA B — HRMS Employee-Performer Pattern

## B6. Employee doctype (owner, fields, auth mapping, naming)

**Owner = ERPNext core, not HRMS:** `erpnext/erpnext/setup/doctype/employee/employee.{json,py}`
(class `Employee(NestedSet)`). HRMS layers behavior on via hooks (see B10).

**Status** — Select, exactly `Active, Inactive, Suspended, Left` (`employee.json:209-214`; enforced in
`validate()` via `validate_status(...)`, `employee.py:120-123`).
**Key fields:** `company` (Link, reqd, `:199-202`), `user_id` (Link User — the auth mapping, `:284-288`),
`department` (`:354-361`), `designation` (`:364-371`), `holiday_list` (`:394-400`), `reports_to`
(Link Employee, the NestedSet parent, `nsm_parent_field="reports_to"`, `employee.py:114`),
`employee_number`, `attendance_device_id`, and the provisioning flags `create_user_permission` (`:294`) /
`create_user_automatically` (`:302`). **There is no native shift field** — `default_shift` (Link Shift Type)
is a **custom field injected by HRMS** at install (`hrms/hrms/setup.py:207-213`, `insert_after: holiday_list`).

**Employee ↔ User auth mapping:** `after_insert()` auto-provisions a User when `create_user_automatically`
(`employee.py:184-195`) via module-level `create_user()` (`:432-479`, whitelisted): creates the User,
`append_roles("Employee")`, links `emp.user_id`, and if `create_user_permission` writes User Permissions
(see B9). `on_update()` keeps them in sync — `update_user()` adds the Employee role + syncs name/image
(`:212-253`), `update_user_status()` toggles `User.enabled` from Employee status (`:300-309`). One Active
employee per User is enforced (`validate_duplicate_user_id`, `DuplicateEntryError`, `:311-326`).

**Naming:** `autoname: "naming_series:"`, `naming_rule: By "Naming Series"` (`employee.json:6`), default series
`HR-EMP-`. `autoname()` sets `self.employee = self.name` (`employee.py:116-118`), re-synced in `validate()`
and `after_rename()`.

## B7. Shift Type / Shift Assignment / the "current shift" query surface

**Shift Type** (`hrms/hrms/hr/doctype/shift_type/shift_type.json`, not submittable): `start_time`/`end_time`
(Time, `:40-48`), `holiday_list` (`:54-57`), `enable_auto_attendance` (`:138-141`),
`begin_check_in_before_shift_start_time` (Int, `:96`), `allow_check_out_after_shift_end_time` (Int default 60,
`:119-122`), `determine_check_in_and_check_out` (Select: alternating vs strict log-type, `:68-71`),
`allow_overtime`/`overtime_type` (`:198-209`).

**Shift Assignment** (`hrms/hrms/hr/doctype/shift_assignment/shift_assignment.json`): `employee` (reqd),
`shift_type` (reqd), `company` (reqd), `start_date` (reqd), `end_date` (**optional/open-ended**),
`status` (`Active | Inactive`, default Active), `shift_location`. **`is_submittable: 1`** (`:148`) — real
assignments live at `docstatus=1`.

**Current-shift query surface (design-critical — it fully exists; shift-gating = a query-time filter, no schema
change on our side).** All in `hrms/hrms/hr/doctype/shift_assignment/shift_assignment.py`:
- `get_employee_shift(employee, for_timestamp=None, consider_default_shift=False, next_shift_direction=None)
  -> dict` (`:432-461`) — primary entry point; falls back to `Employee.default_shift` (`:451-453`), can walk to
  the nearest shift (`:456-459`); returns `{}` when unassigned.
- `get_shift_for_timestamp(employee, for_timestamp)` (`:425-429`) — thin wrapper.
- `get_shifts_for_date(employee, for_timestamp) -> list[dict]` (`:383-422`) — **the actual DB query** (frappe.qb
  over `Shift Assignment`, `employee==X & docstatus==1 & status=="Active"` within a prev/next-day window).
- `get_actual_start_end_datetime_of_shift(employee, for_timestamp, consider_default_shift=False)` (`:570-585`) —
  returns shift bounds widened by the check-in-before/after margins (this is what Employee Checkin calls).
- `get_shift_details(shift_type_name, for_timestamp=None)` (`:601-636`) — returns
  `{shift_type, start_datetime, end_datetime, actual_start, actual_end, allow_overtime, overtime_type}`.

**Consequence:** a future "only assign this Task to employees on shift now" gate is
`get_employee_shift(emp, now())` returning non-empty (or reusing the `docstatus==1 & status=="Active" &
date-window` predicate). No mutation of our Task, no field on our side — pure query filter.

## B8. Attendance / Checkin gating

**Employee Checkin** (`hrms/hrms/hr/doctype/employee_checkin/employee_checkin.json`): `employee` (`:36-40`),
`log_type` (Select `"" | IN | OUT"`, `:53-57`), `shift` (Link Shift Type, `:60-63`), `time` (Datetime, default
Now), `device_id`, `offshift` (Check, `:172-174`), cached `shift_start/shift_end/shift_actual_start/
shift_actual_end`. `fetch_shift()` stamps shift or sets `offshift=1` when none (`employee_checkin.py:66-94`).
Programmatic ingestion: whitelisted `add_log_based_on_employee_field(...)` (`:133-192`) — biometric/API path.

**"Only assign to checked-in employees" would query:** there is **no shipped is-currently-checked-in helper**;
it is a direct query — latest `Employee Checkin` per employee ordered `time desc limit 1`, keep those whose last
`log_type == "IN"` (or `offshift == 0` for on-shift presence). Building blocks (indexed `time`, `log_type`,
`offshift`, `shift`) exist. Related readers: `ShiftType.get_employee_checkins()` (`shift_type.py:201-226`),
IN/OUT pairing in `calculate_working_hours()` (`employee_checkin.py:373-430`).

## B9. Permissions reality (employees see their own record)

**Roles on Employee** (`employee.json` permissions block): `Employee` (read/print/report/email only — **no
write/create/delete, no `if_owner`**), `HR User` and `HR Manager` (full CRUD). The "see only my record"
restriction is therefore **not role-based** — it is a **User Permission** row linking User → Employee (+ Company),
written only when `create_user_permission` is checked (`employee.json:294`):
- `create_user()`: `add_user_permission("Employee", emp.name, user.name)` + Company (`employee.py:475-478`).
- `Employee.update_user_permissions()` adds/removes it on change (`:197-210`).
- Read helper `has_user_permission_for_employee(user, employee)` (`:543-551`).

**Implication for floor workers under their own User accounts:** each worker's User gets the `Employee` role
(read-only on Employee) automatically; to confine them to their own record you **must** enable
`create_user_permission` (otherwise the Employee role can read *all* employees). The Employee role grants **no**
transactional write — floor workers acting on Job Cards / Checkins / our Tasks need **our custom roles** (or
whitelisted API endpoints like `add_log_based_on_employee_field` / `make_time_log`), not direct doctype write on
HR docs. Our foundation should ship its own "Operator/Floor Worker" role and drive actions through whitelisted
Task methods with `frappe.has_permission(..., throw=True)` (the pattern Job Card uses at
`job_card.py:1481,1498`).

## B10. doc_events coexistence (multi-app, composed not overridden)

**HRMS registers on Employee** (`hrms/hrms/hooks.py:206-215`): `validate` → `validate_onboarding_process`;
`on_update` → `[update_approver_role, publish_update]`; `after_insert`, `on_trash`, `after_delete` handlers.

**Composition mechanism (confirmed — multiple apps' handlers ALL run):**
- Load-time aggregation: `_load_app_hooks()` iterates **every installed app** and `append_hook()` **extends**
  the handler lists (`frappe/frappe/__init__.py:946-969, 1001-1019`) — handlers from erpnext, hrms, and any
  custom app are concatenated, never replaced. `get_doc_hooks()` normalizes to
  `{doctype: {event: [handlers]}}` (`:929-943`).
- Run-time loop: `Document.run_method()` wraps the native method with `Document.hook()`
  (`frappe/frappe/model/document.py:1207-1227`); the composer collects
  `doc_events[doctype][event] + doc_events["*"][event]` and `compose()` runs the class method **then loops over
  every registered handler in order** (`:1594-1622`).

**Consequence:** our SA-localization / custom app can add `doc_events["Employee"]["validate"]` (or any event)
and it runs **alongside** erpnext's `Employee.validate` and hrms's handlers — additively, order-of-app-install.
This is the sanctioned extension point for Employee-side rules (e.g. our performer eligibility / shift-gating
validation), with **zero fork** of core Employee.

---

# Forge-readiness requirements the foundation MUST honor

1. **Do not model our own "operation execution" schema that collides with Job Card.** Job Card already owns
   operation, workstation, per-op materials (`items`), planned vs actual (`scheduled_time_logs` vs `time_logs`),
   multi-operator time logging, sequence + capacity enforcement, and WO rollback. Our generic **Task must be
   able to *wrap/coordinate* a Job Card by reference** (Task → `Job Card` link + `operation_id`) without
   duplicating its fields. Keep the Task's performer/time model **isomorphic** to Job Card Time Log
   (`employee, from_time, to_time, time_in_mins, completed_qty, sub-operation`) so a Task can later drive a Job
   Card's whitelisted `start_timer` / `complete_job_card` / `make_time_log` verbatim.
2. **Preserve derived-status discipline.** WO and Job Card never trust a hand-set status; they recompute from
   submitted Stock Entries / time logs. Our Task engine's status must likewise be derivable and reconcilable
   from its events so it can co-exist as the source of truth without desyncing a wrapped Job Card.
3. **Own the scheduling layer the core leaves open.** ERPNext has no finite-capacity solver — only greedy
   forward slot-filling honoring `Workstation.production_capacity` and the interval-partition `has_overlap`.
   The foundation's Task/scheduling primitive should be designed to **replace `create_job_card`'s scheduling**
   (assign slots, respect capacity lanes, parallel via shared `sequence_id`) — model capacity as an attribute
   of the resource (workstation-like) so a later MES plugs in a real solver.
4. **Location/staging seam = Pick List + Work Order Item, keyed on `wip_warehouse`.** A future "material
   staging task" must reference Work Order + Work Order Item (`required_qty/transferred_qty/source_warehouse`)
   and emit a **Pick List** (which already resolves bins via `set_item_locations()`) or a Stock Entry
   `purpose="Material Transfer for Manufacture"`. Foundation locations/LPN must be expressible as the
   `source`/`wip`/`fg` warehouses so replenishment maps cleanly. There is **no native line-side location** —
   our location model can supply that concept, but must reduce to a Warehouse for core interop.
5. **Genealogy primitive must capture what the Manufacture voucher cannot.** Core genealogy is voucher-level
   (`Serial No.work_order`, `Batch.reference_name`, and consumed+produced bundles on one Stock Entry). Our
   genealogy edges must be attachable to `(Stock Entry, Serial/Batch Bundle, row)` and record **unit-level
   consumed-into/produced-from parentage** across vouchers — this is additive, not a fork.
6. **Serial/Batch on production is optional and settings-gated.** Behavior hinges on Manufacturing Settings
   `make_serial_no_batch_from_work_order` and Item `create_new_batch`. The foundation must not assume serials
   exist at WIP time (they are pre-created `Inactive` and bound only at manufacture) — label/scan flows should
   handle "serial not yet active."
7. **Backflush vs manual consumption is a global policy** (`backflush_raw_materials_based_on`) plus per-WO
   `skip_transfer`/`from_wip_warehouse`. Any WMS consumption our app initiates must respect these so it doesn't
   double-consume.

# Performer-pattern design consequences

1. **Performer = `Employee` (Link, options "Employee", filter `status="Active"`)**, exactly as Job Card Time Log
   does (`job_card_time_log.json:52-58`). Employee is **core ERPNext** (`erpnext/setup`), so our foundation may
   reference it without depending on HRMS. Do **not** reference `User` as the performer — map through
   `Employee.user_id` when you need the acting login.
2. **One performer per time-record, many records per Task** (mirror Job Card's `time_logs` + derived
   `employee` MultiSelect). This natively supports multi-operator work and per-operator actuals without a
   header FK.
3. **Enforce the same two exclusivity rules if we own scheduling:** an Employee cannot be on two open work
   records simultaneously (cf. `get_open_job_cards`), and a resource has finite parallel capacity (cf.
   `production_capacity` + `has_overlap`). These are query-time checks — no extra schema.
4. **Shift-awareness is a pure query-time filter, add later with zero migration.** Keep the Task referencing
   only `Employee`; a future gate calls `hrms…shift_assignment.get_employee_shift(emp, ts)` /
   `get_shift_for_timestamp` (returns `{}` when off-shift) — HRMS may be absent today and added later without
   touching our Task schema. `default_shift` is an HRMS custom field, so never hard-depend on it.
5. **Attendance gating is also query-only** (latest `Employee Checkin.log_type == IN` / `offshift == 0`). No
   shipped helper — plan a small foundation utility, but it needs no field on our Task.
6. **Permissions:** ship a foundation **Operator/Floor Worker role** and drive all floor actions through
   **whitelisted Task methods** guarded by `frappe.has_permission(..., throw=True)` — do not rely on the core
   `Employee` role (read-only) or expect direct doctype write for workers. If workers log in under their own
   Users, require `create_user_permission` so each is confined to their own Employee/Company records.
7. **Employee-side rules attach via `doc_events`, never a fork.** Because Frappe composes doc_events across all
   apps (`__init__.py:1001-1019`, `document.py:1594-1622`), our app can add `Employee.validate` /
   `on_update` handlers (e.g. performer-eligibility, sync to a Task-side performer cache) that run alongside
   erpnext's and hrms's — the SA-localization pattern is safe here.
