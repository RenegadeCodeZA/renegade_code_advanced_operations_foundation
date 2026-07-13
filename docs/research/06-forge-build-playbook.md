# 06 — Forge Build Playbook (Server-Side Python Recipes, ERPNext v16)

**Scope.** Exact programmatic recipes for `renegade_code_forge` to WRAP core Work Order / Job Card:
enable manufacturing, build masters, create + schedule + stage + dispatch + execute + post + capture genealogy —
without ever modifying core. Every recipe cites `path:line` against read source
(ERPNext v16.26.2 / Frappe v16.25.0) under `…/scratchpad/v16-src`.

### File legend (paths relative to `erpnext/erpnext/` unless noted)
- `WO`  = `manufacturing/doctype/work_order/work_order.py`
- `JC`  = `manufacturing/doctype/job_card/job_card.py`
- `MS`  = `manufacturing/doctype/manufacturing_settings/manufacturing_settings.py` (+ `.json`)
- `WS`  = `manufacturing/doctype/workstation/workstation.py`
- `WST` = `manufacturing/doctype/workstation_type/workstation_type.py`
- `OP`  = `manufacturing/doctype/operation/operation.py`
- `RT`  = `manufacturing/doctype/routing/routing.py`
- `BOM` = `manufacturing/doctype/bom/bom.py`
- `SE`  = `stock/doctype/stock_entry/stock_entry.py`
- `SET` = `stock/doctype/stock_entry_type/stock_entry_type.py` (`ManufactureEntry`)
- `PL`  = `stock/doctype/pick_list/pick_list.py`
- `SABB`= `stock/doctype/serial_and_batch_bundle/serial_and_batch_bundle.json`
- `FR`  = `frappe/frappe/__init__.py` (Frappe app)

> **Golden rule:** everything below runs as a trusted service — `doc.insert(ignore_permissions=True)` then
> `doc.submit()`. The whitelisted convenience wrappers (`start_timer`, `complete_job_card`, `update_job_card`)
> re-check `frappe.has_permission(..., throw=True)`; forge should call the *underlying* instance methods, or run
> as a user holding Job Card write. See §10.

---

## 1. Enable + configure Manufacturing programmatically

`Manufacturing Settings` is a Single. Field names (from `MS.json`) and what matters for an MES:

| Field | Type / default | MES meaning | Citation |
|---|---|---|---|
| `disable_capacity_planning` | Check / 0 | **THE decisive flag.** Turns off core's greedy slot-filler. | `MS.json:117`, `WO:1100` |
| `capacity_planning_for_days` | Int / 30 | Plan-ahead window; `CapacityError` if a slot falls beyond it. | `MS.json:73`, `WO:1101,1125` |
| `backflush_raw_materials_based_on` | Select `BOM` \| `Material Transferred for Manufacture` / `BOM` | Manufacture consumption source. | `MS.json:96`, `SE:2850,2880` |
| `make_serial_no_batch_from_work_order` | Check / 0 | WO `before_submit` pre-creates **Inactive** serials + batches (needed for genealogy binding). | `MS.json:151`, `WO:981` |
| `overproduction_percentage_for_work_order` | Percent | Excess allowance on WO qty / JC qty. | `MS.json:90`, `WO:714` |
| `overproduction_percentage_for_sales_order` | Percent | Excess vs Sales Order. | `MS.json:85`, `WO:636` |
| `mins_between_operations` | Int (default 10 in code) | Gap inserted between sequential ops during scheduling. | `MS.json:80`, `MS:49` |
| `job_card_excess_transfer` | Check / 0 | Allow transferring more than JC required qty. | `MS.json:173`, `JC:1159,1167` |
| `add_corrective_operation_cost_in_finished_good_valuation` | Check / 0 | Roll corrective JC cost into FG. | `MS.json:157`, `JC:958` |
| `allow_overtime` / `allow_production_on_holidays` | Check / 0 | Bypass workstation working-hours / holiday calendars in scheduling. | `MS.json:53,60`, `JC:579`, `WS:206,420` |
| `enforce_time_logs` | Check / 0 | Every JC time-log must have From+To time. | `MS.json:208`, `JC:890` |
| `material_consumption` / `get_rm_cost_from_consumption_entry` | Check / 0 | Continuous consumption mode. | `MS.json:104,180` |

**Set them (fast path — bypasses `before_save`):**
```python
frappe.db.set_single_value("Manufacturing Settings", {
    "disable_capacity_planning": 1,                                   # forge owns scheduling
    "make_serial_no_batch_from_work_order": 1,                        # pre-create genealogy units
    "backflush_raw_materials_based_on": "Material Transferred for Manufacture",
    "overproduction_percentage_for_work_order": 0,
    "mins_between_operations": 0,
})
```
`ManufacturingSettings.before_save.reset_values` (`MS:41-46`) only zeroes `validate_components_quantities_per_bom`
when backflush ≠ BOM, and only runs on `get_doc().save()`. `db.set_single_value` skips it — fine for us; use
`frappe.get_doc("Manufacturing Settings").save()` only if you *want* that dependent reset.

**Combination that lets US own scheduling:** `disable_capacity_planning = 1` is sufficient. Proof: in
`WorkOrder.create_job_card` (`WO:1098-1100`) `enable_capacity_planning = not cint(disable_capacity_planning)`.
That flag is threaded into the module `create_job_card(... enable_capacity_planning=False)` (`WO:1117`), where
`if enable_capacity_planning: doc.schedule_time_logs(row)` (`WO:2888-2889`) is **skipped** — so no
`scheduled_time_logs` are auto-generated and the `CapacityError` gate (`WO:1121-1136`) is never evaluated.

---

## 2. Create master data (minimal valid, submit-clean)

**Operation** (`OP`) — prompt-named; `validate` defaults `description=name` (`OP:31-33`).
```python
frappe.get_doc({"doctype": "Operation", "name": "CNC Milling"}).insert(ignore_permissions=True)
# Optional MES fields: create_job_card_based_on_batch_size (Check), batch_size (Int), workstation (Link)
```
`create_job_card_based_on_batch_size` (`OP.json` / DF `OP:22`) makes WO split one JC per batch_size (`WO:2779-2792`).

**Workstation Type** (`WST`) — just a name; `get_workstations(type)` returns member workstation names ordered by
creation (`WST:53-58`), used for slot search when a JC has a type but no workstation (`JC:510-525`).
```python
frappe.get_doc({"doctype": "Workstation Type", "workstation_type": "CNC"}).insert(ignore_permissions=True)
```

**Workstation** (`WS`) — required `workstation_name`. MES-critical fields:
`production_capacity` (**lane count / parallel capacity**, `WS.json`→`WS:60`; consumed by `has_overlap` `JC:369-373`),
`working_hours` child rows (`start_time`,`end_time`; validated non-overlapping + start<end `WS:106-108,169-187`),
`holiday_list`, `warehouse`, `workstation_type`. `hour_rate` is derived from `workstation_costs` in `before_save`
(`WS:110-114`).
```python
ws = frappe.new_doc("Workstation")
ws.workstation_name   = "CNC-01"
ws.workstation_type   = "CNC"
ws.production_capacity = 2                 # 2 parallel job cards allowed
ws.holiday_list       = holiday_list
ws.warehouse          = wip_warehouse
ws.append("working_hours", {"start_time": "09:00:00", "end_time": "17:00:00"})
ws.insert(ignore_permissions=True)
```

**Routing** (`RT`) — not submittable; `set_routing_id` auto-fills `sequence_id` per row if blank and forbids a
row whose seq is lower than the previous (`RT:43-55`). Rows are `BOM Operation` children.
```python
r = frappe.new_doc("Routing"); r.routing_name = "Widget Route"
r.append("operations", {"operation": "CNC Milling", "workstation": "CNC-01",
                        "time_in_mins": 30, "sequence_id": 1})
r.append("operations", {"operation": "Assembly",    "workstation": "Bench-01",
                        "time_in_mins": 20, "sequence_id": 2})
r.insert(ignore_permissions=True)
```

**BOM** (`BOM`) — required `item`, `quantity`, `company`, ≥1 `items` row. For operations set `with_operations=1`
and either a `routing` Link (then `get_routing()` copies BOM Operations, `BOM:457-482`) or append `operations`
directly. Set `transfer_material_against` (`Work Order` | `Job Card`). BOM **must be submitted**.
```python
bom = frappe.new_doc("BOM")
bom.item = "WIDGET"; bom.quantity = 1; bom.company = company
bom.with_operations = 1
bom.routing = "Widget Route"                 # get_routing() pulls the ops on validate
bom.transfer_material_against = "Job Card"   # drives per-operation JC staging
bom.append("items", {"item_code": "RAW-1", "qty": 2})
bom.append("items", {"item_code": "RAW-2", "qty": 1})
bom.insert(ignore_permissions=True); bom.submit()
```

**Parallel ops via `sequence_id`.** Two BOM Operation rows sharing the same `sequence_id` are parallel: WO's
`validate_operations_sequence` (`WO:340-362`) requires row 1's seq == 1 and each later seq == prev **or** prev+1;
`set_operation_start_end_time` (`WO:1146-1148`) gives same-sequence ops the *same* `planned_start_time`. So
`[seq 1, seq 1, seq 2]` = two ops in parallel, then one after both.

---

## 3. Create + submit a Work Order

Required: `production_item`, `bom_no`, `qty`, `company`. `wip_warehouse`/`fg_warehouse` default from Company if
unset (`set_default_warehouse` `WO:567-571`). `transfer_material_against` is mandatory once operations exist
(`validate_transfer_against` `WO:1554-1564`).

**Preferred:** the `make_work_order` helper (`WO:2477-2510`) returns a fully-populated draft (pulls items+ops via
`get_items_and_operations_from_bom`), then set warehouses and submit:
```python
from erpnext.manufacturing.doctype.work_order.work_order import make_work_order
wo = make_work_order(bom_no=bom, item="WIDGET", qty=10, company=company)  # returns new_doc
wo.wip_warehouse = wip; wo.fg_warehouse = fg; wo.source_warehouse = src
wo.transfer_material_against = "Job Card"
wo.skip_transfer = 0; wo.use_multi_level_bom = 0
wo.planned_start_date = frappe.utils.now()
wo.insert(ignore_permissions=True)
wo.submit()
```

**What `submit` does** (`WorkOrder.on_submit` `WO:863-881`), in order: `before_submit.create_serial_no_batch_no`
(`WO:860,974`) → qty/SO/MR updates → **`create_job_card()`** (`WO:876`). With capacity planning off, JCs are
inserted with **no** `scheduled_time_logs` (see §1), so **no `CapacityError`**. `create_serial_no_batch_no`
(`WO:974-992`) only fires when the item has serial/batch **and** `make_serial_no_batch_from_work_order` is on;
it bulk-inserts serials with `status="Inactive"`, `work_order=<wo>`, no warehouse (`WO:1077-1095`).

---

## 4. Job Card lifecycle (the core wrap target)

### 4a. Auto-creation at WO submit
`WorkOrder.create_job_card` (`WO:1097`) loops operations → `split_qty_based_on_batch_size` (`WO:2779`) →
`prepare_data_for_job_card` (`WO:1114`) → `set_operation_start_end_time` (`WO:1140`, writes WO Operation
`planned_start_time`/`planned_end_time`) → module **`create_job_card(work_order, row, auto_create=True,
enable_capacity_planning=<flag>)`** (`WO:2845`). Fields it stamps on the JC (`WO:2848-2875`): `work_order`,
`operation`, `operation_id` (= WO Operation row name), `operation_row_id` (= `row.idx`), `workstation` /
`workstation_type`, `for_quantity`, `sequence_id`, `bom_no`, `wip_warehouse`, `target_warehouse`,
`source_warehouse`, `time_required`. `schedule_time_logs(row)` is called **only** when
`enable_capacity_planning` (`WO:2888`) — with it off, forge fills the schedule.

### 4b. Set the schedule ourselves (avoid core overwrite)
JCs exist at `docstatus=0`. Write `workstation`, append `scheduled_time_logs` (child *Job Card Scheduled Time*:
`from_time`, `to_time`, `time_in_mins`, `completed_qty=0`), and save. `before_save.set_expected_and_actual_time`
(`JC:772-773,917-941`) recomputes `expected_start_date`/`expected_end_date` **from** those rows (min/max) — it
does **not** regenerate the rows, so it will not clobber our schedule:
```python
jc = frappe.get_doc("Job Card", jc_name)
jc.workstation = "CNC-01"
jc.append("scheduled_time_logs", {
    "from_time": start_dt, "to_time": end_dt,
    "time_in_mins": (end_dt - start_dt).total_seconds() / 60, "completed_qty": 0,
})
jc.save(ignore_permissions=True)   # expected_start/end_date derived from our rows
```
Core's own `schedule_time_logs` (`JC:537-549`) and `check_workstation_time` (`JC:576-634`) run **only** from the
insert-time capacity path; with capacity planning disabled they never touch our card again.

### 4c. Drive execution — exact calls
| Call | Signature / kwargs | Effect | Citation |
|---|---|---|---|
| `make_time_log(kwargs)` (module) | dict/json: `job_card_id`, `start_time` **or** `complete_time`, `employees=[{"employee":id}]`, `completed_qty`, `sub_operation` | `get_doc(JC).add_time_log(kwargs)` then `set_status(update_status=True)`. `start_time`→open rows; `complete_time`→close open rows, set `completed_qty` on last. | `JC:1648-1657`, `JC:636-671` |
| `JobCard.start_timer(**kwargs)` | `start_time`, `employees` (str→`[{employee}]`) | `add_time_logs(from_time=…)`. **Perm-checked.** | `JC:1479-1491` |
| `JobCard.complete_job_card(**kwargs)` | `end_time`, `qty`, `pending_qty`, `process_loss_qty`, `employees`, `sub_operation`, `auto_submit` | `validate_complete_job_card_qty` closes logs, sets pending/loss; if `end_time` & submitted → `update_work_order`; if `auto_submit`→`submit()` + semi-FG SE. **Perm-checked.** | `JC:1493-1546` |
| `JobCard.pause_job(**kwargs)` | `end_time` | `is_paused=1`, closes open logs. **Perm-checked.** | `JC:1291-1301` |
| `JobCard.resume_job(**kwargs)` | `start_time` | `is_paused=0`, new open log. **Perm-checked.** | `JC:1303-1317` |
| `JobCard.add_time_log(args)` (instance, no perm check) | `args.employees`, `start_time`/`complete_time`, `completed_qty`, `sub_operation` | Low-level append/close; safest for a trusted service. | `JC:636-679` |

**Recommended service sequence (machine card, no perm friction):**
```python
from erpnext.manufacturing.doctype.job_card.job_card import make_time_log
make_time_log({"job_card_id": jc, "start_time": t0, "employees": []})
make_time_log({"job_card_id": jc, "complete_time": t1, "completed_qty": 10, "employees": []})
frappe.get_doc("Job Card", jc).submit()
```

### 4d. Roll-up to Work Order
`JobCard.on_submit` (`JC:776-781`) → `update_work_order` (`JC:954`) → `update_work_order_data` (`JC:1027-1066`):
writes WO Operation `completed_qty`/`process_loss_qty`/`actual_operation_time`/`actual_start_time`/`actual_end_time`/
`workstation`, then `wo.update_operation_status()`, `wo.calculate_operating_cost()`, `wo.set_actual_dates()`,
`wo.save()`. After a Manufacture SE, `set_manufactured_qty` (`JC:204-229`) + `update_semi_finished_good_details`
(`JC:983-995`) push `completed_qty` to WO Operation and `produced_qty`/status to the Work Order.

### 4e. Avoid `OverlapError` / `OperationSequenceError`
- `validate_sequence_id` (`JC:1319-1374`): if the card's `sequence_id` is set, every WO Operation with a
  **lower** `sequence_id` must be Completed / have `completed_qty ≥` this card's running qty, else
  `OperationSequenceError`. Forge must dispatch/complete in sequence order (parallel = equal seq is fine).
- `get_overlap_for` → `has_overlap` (`JC:357-427`): raises `OverlapError` when, on the same workstation (or
  workstation_type), the number of overlapping time windows **reaches `production_capacity`** (`JC:424`). A
  workstation with `production_capacity=1` overlaps on the first collision (`JC:395-396`). Since forge owns
  placement, simply never schedule more than `production_capacity` overlapping cards per workstation.
- **Per-employee throw** (`JC:375-381`): if `args.employee` is set and `get_open_job_cards(employee)` finds any
  other `docstatus<1` card with a time log for that employee → *"Employee … currently working on another
  workstation."* **Avoidance:** leave `employee` blank on machine time-log rows (employee is optional). With a
  blank employee the open-card lookup is skipped and the throw at `JC:375` is bypassed. `get_time_logs` only
  scans other cards' *scheduled* rows when an employee is supplied (`JC:469-476`), so blank-employee execution
  logs also dodge cross-card scheduled overlaps.

---

## 5. Material staging — three paths

**Purpose string for all staging = `"Material Transfer for Manufacture"`.** Target = WIP; source = source warehouse.

**(a) Whole-WO transfer — module `make_stock_entry`** (`WO:2586-2645`). Returns an **unsaved** Stock Entry dict.
`to_warehouse = wip_warehouse` (`WO:2615-2617`); `get_items()` fills pending raw materials (`WO:2639`).
```python
from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry
se = frappe.get_doc(make_stock_entry(wo.name, "Material Transfer for Manufacture", qty=10))
se.insert(ignore_permissions=True); se.submit()
```

**(b) Per-operation transfer — `JobCard.make_stock_entry(source_name)`** (`JC:1722-1787`). `get_mapped_doc`
JC→Stock Entry: `purpose="Material Transfer for Manufacture"`, `t_warehouse=wip_warehouse`,
`s_warehouse=source_warehouse`, `qty = required_qty − transferred_qty` per JC item (`JC:1724-1732`). Unsaved.
```python
from erpnext.manufacturing.doctype.job_card.job_card import make_stock_entry as jc_make_se
se = frappe.get_doc(jc_make_se(jc.name)); se.insert(ignore_permissions=True); se.submit()
```

**(c) Directed pick — `create_pick_list`** (`WO:2907-2950`). Returns a Pick List with
`purpose="Material Transfer for Manufacture"`, `for_qty`, `work_order` link, and **`set_item_locations()`
already called** (resolves source bins). Then `PL.create_stock_entry` (`PL:1546-1569`) bridges via
`update_stock_entry_based_on_work_order` (`PL:1654-1682`): sets `work_order`, `bom_no`,
`to_warehouse = wip`, `fg_completed_qty = 0`, one item per pick location with `t_warehouse = wip`.
```python
import json
from erpnext.manufacturing.doctype.work_order.work_order import create_pick_list
from erpnext.stock.doctype.pick_list.pick_list import create_stock_entry
pl = create_pick_list(wo.name, target_doc=json.dumps({"for_qty": 10}))
pl.insert(ignore_permissions=True); pl.submit()
se = frappe.get_doc(create_stock_entry(json.dumps(pl.as_dict())))
se.insert(ignore_permissions=True); se.submit()
```
**Best for directed WMS:** path (c). `set_item_locations` gives you resolved source bins that forge/depot can
turn into directed pick tasks; if depot is present, route the *pick* through depot's directed services and feed
its confirmed locations into the Stock Entry (see §8) rather than emitting a plain transfer.

---

## 6. Manufacture posting

`make_stock_entry(wo, "Manufacture", qty)` (`WO:2586`). For `purpose=="Manufacture"`:
`from_warehouse = source_warehouse` when `skip_transfer and not from_wip_warehouse` else `wip_warehouse`;
`to_warehouse = fg_warehouse` (`WO:2618-2624`). `get_items()` (`SE:2839`) then builds:
- **Consumption rows** (`is_finished_item=0`, `s_warehouse` set): if backflush = *Material Transferred for
  Manufacture* → `add_transfered_raw_materials_in_items` (`SE:2882`); if *BOM* → `get_bom_raw_materials`
  (`SE:2899,3257`).
- **Finished-good row** (`is_finished_item=1`, `t_warehouse=fg`): `load_items_from_bom` (`SE:2946,3164-3216`),
  qty = `fg_completed_qty − process_loss_qty` (`SE:3185`).
- **Serial/batch binding**: `set_serial_no_batch_for_finished_good` (`SE:3994-4023`) binds pre-created **Inactive**
  serials — `get_available_serial_nos` filters `status="Inactive"`, `work_order=<wo>`, warehouse-not-set
  (`SE:4025-4042`) — via a `Serial and Batch Bundle` (`create_serial_and_batch_bundle` `SE:4636-4693`).
```python
se = frappe.get_doc(make_stock_entry(wo.name, "Manufacture", qty=10))
se.insert(ignore_permissions=True); se.submit()
```
`skip_transfer` / `from_wip_warehouse` pull consumption from source vs WIP (`WO:2619-2623`, `SE:3279-3293`).
**Overproduction guard:** `WorkOrder.update_work_order_qty` (`WO:707-748`) sums finished-item `transfer_qty`
across submitted Manufacture entries; if it exceeds `qty + overproduction%` → **`StockOverProductionError`**
(`WO:740-746`). `produced_qty` is `db_set` from that sum (`WO:748`).

---

## 7. Genealogy capture (unit-level edges)

After a **Manufacture** Stock Entry submits, walk its `items`. Each `Stock Entry Detail` carries `item_code`,
`is_finished_item`, `s_warehouse`, `t_warehouse`, `serial_and_batch_bundle`. Consumed = `is_finished_item=0`
(bundle is **Outward**, negative-qty entries); Produced = `is_finished_item=1` (bundle **Inward**, positive-qty).
Read the bundle's `Serial and Batch Entry` children (`serial_no`, `batch_no`, `qty`) — exactly the join pattern in
`get_row_wise_serial_batch` (`WO:3024-3075`).
```python
se = frappe.get_doc("Stock Entry", se_name)
consumed, produced = [], []
for row in se.items:
    units = frappe.get_all("Serial and Batch Entry",
        filters={"parent": row.serial_and_batch_bundle},
        fields=["serial_no", "batch_no", "qty"]) if row.serial_and_batch_bundle else []
    (produced if row.is_finished_item else consumed).append(
        {"item": row.item_code,
         "warehouse": row.t_warehouse or row.s_warehouse, "units": units})
# edge model: every produced serial/batch is "produced_from" every consumed serial/batch on this SE
```
**Bundle → voucher link:** `Serial and Batch Bundle.voucher_type` / `voucher_no` / `voucher_detail_no`
(`SABB:104,113,211`) tie the bundle back to the Stock Entry and its detail row; `type_of_transaction`
(`SABB:191`) distinguishes Inward/Outward.
**Back-references:** `Serial No.work_order` (`serial_no.json:230`; set in `make_serial_nos` `WO:1091`),
`Batch.reference_doctype`/`reference_name` (`batch.json:118,125`; set in `create_batch_for_finished_good`
`WO:1021-1029`). These give a direct Serial/Batch → Work Order edge even before any Stock Entry.

---

## 8. Feature detection / soft depot integration

`frappe.get_installed_apps()` (`FR:908-926`) returns the list of installed app module names for the site.
Clean pattern = installed-apps check **and** guarded import (a partial migrate can list an app whose module is
not importable):
```python
def depot_installed() -> bool:
    return "renegade_code_depot" in frappe.get_installed_apps()

def stage_materials(work_order, qty):
    if depot_installed():
        try:
            from renegade_code_depot.api import stage_for_work_order   # depot's directed WMS
            return stage_for_work_order(work_order, qty)
        except ImportError:
            pass
    # fallback: plain core transfer (§5a)
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry
    se = frappe.get_doc(make_stock_entry(work_order, "Material Transfer for Manufacture", qty))
    se.insert(ignore_permissions=True); se.submit()
    return se.name
```

---

## 9. Scheduling data model for a real finite-capacity scheduler

Fields forge's scheduler writes:
- **Work Order Operation**: `planned_start_time`, `planned_end_time`, `workstation` (rows on the WO). Core sets
  these during greedy planning (`WO:1140-1166`); with planning off forge owns them.
- **Job Card**: `scheduled_time_logs` (`from_time`,`to_time`,`time_in_mins`), `workstation`,
  `expected_start_date`/`expected_end_date` (derived, §4b).
- **Workstation**: `production_capacity` = number of parallel lanes (capacity threshold in `has_overlap`
  `JC:424`); `working_hours` + `holiday_list` define the calendar (`WS:203-214,418-448`; honored only when
  `allow_overtime`/`allow_production_on_holidays` are off, `JC:578-580`).

**A forward schedule core will not reject** (with `disable_capacity_planning=1`):
1. Order operations by `sequence_id`; equal seq = parallel.
2. For each op, place its JC(s) into the earliest workstation lane whose overlapping-card count `<
   production_capacity`, starting no earlier than the max end-time of all lower-sequence ops `+ mins_between_operations`.
3. Write the chosen window into `scheduled_time_logs` (`from_time < to_time`, `JC:316`) and `workstation`.
4. Keep concurrent cards per workstation ≤ `production_capacity`; keep completion order = sequence order (§4e).
   No core validation re-runs on these rows outside the (now-disabled) insert-time capacity path — the only live
   check is `has_overlap` over **execution** time logs at submit.

---

## 10. Gotchas driving this from a custom app

- **Permissions.** Use `insert(ignore_permissions=True)` + `submit()`. The whitelisted JC helpers
  (`start_timer`/`complete_job_card`/`pause_job`/`resume_job`) each call
  `frappe.has_permission("Job Card","write",throw=True)` (`JC:1481,1498,1293,1305`); `update_job_card`
  (`WS:542-563`) additionally whitelists only `ALLOWED_JOB_CARD_METHODS` (`WS:532-539`). For a trusted service,
  call `make_time_log` / `add_time_log` / `add_time_logs` directly, or run as a Job-Card-write user.
- **JC submit requires time logs.** `validate_time_logs_present` (`JC:880-915`) throws if `time_logs` is empty
  (unless subcontracted) and requires `total_completed_qty + process_loss_qty + pending_qty == for_quantity`.
  A machine-only card still needs ≥1 time log summing to `for_quantity`.
- **`enforce_time_logs`** (`JC:890`) forces `from_time`+`to_time` on every log — set both if enabled.
- **`CapacityError`** happens only with planning enabled (`WO:1121-1136`) — keep `disable_capacity_planning=1`.
- **Pre-created genealogy** requires `make_serial_no_batch_from_work_order=1` **before** WO submit
  (`WO:981-992`); otherwise the Manufacture entry has no Inactive serials/batches to bind (`SE:3995-3998`).
- **`db.set_single_value` bypasses `before_save`** on Manufacturing Settings (`MS:41`) — intended, but use
  `get_doc().save()` if you rely on `reset_values`.
- **Warehouse/company.** `validate_warehouse_belongs_to_company` (`WO:577-584`) throws on cross-company
  warehouses; ensure WIP/FG/source belong to the WO company.
- **`track_semi_finished_goods` BOMs** switch WO into a per-operation FG mode (JC produces the semi-FG,
  `JC:1551-1604`) — a distinct flow; do not mix with the standard wrap unless intended.

---

## Forge build recipe (ordered)

1. **Configure** — `frappe.db.set_single_value("Manufacturing Settings", {...})`: `disable_capacity_planning=1`,
   `make_serial_no_batch_from_work_order=1`, `backflush_raw_materials_based_on="Material Transferred for
   Manufacture"`, `overproduction_percentage_for_work_order=0`. (`§1`)
2. **Masters** — Operation → Workstation Type → Workstation (`production_capacity`, `working_hours`,
   `holiday_list`, `warehouse`) → Routing (`sequence_id`) → BOM (`with_operations=1`, `routing`,
   `transfer_material_against`, **submit**). (`§2`)
3. **Create Work Order** — `make_work_order(bom,item,qty,company)`; set warehouses,
   `transfer_material_against`, `planned_start_date`; `insert(ignore_permissions=True)`; `submit()`. This
   auto-creates Job Cards **unscheduled** (planning off) and pre-creates Inactive serials/batches. (`§3`)
4. **Schedule (forge engine)** — for each JC: pick workstation lane + window respecting `production_capacity`
   and `sequence_id`; write `scheduled_time_logs` + `workstation` + let `before_save` derive
   `expected_start/end_date`; mirror `planned_start_time/planned_end_time/workstation` onto WO Operation. (`§4b,§9`)
5. **Stage** — directed: `create_pick_list` → `set_item_locations` → `create_stock_entry` (route via depot if
   installed); or whole-WO/per-op `make_stock_entry("Material Transfer for Manufacture")`; `insert`+`submit`. (`§5,§8`)
6. **Dispatch** — surface Open JCs to the shop floor (status stays `Open` until first time log).
7. **Execute** — `make_time_log({job_card_id, start_time})` → `make_time_log({job_card_id, complete_time,
   completed_qty})` → `JobCard.submit()`; roll-up hits WO Operation + Work Order. (`§4c,§4d`)
8. **Manufacture** — `make_stock_entry(wo,"Manufacture",qty)` → `insert`+`submit`; consumption + FG rows built,
   pre-created serials bound, `produced_qty` set (guarded by `StockOverProductionError`). (`§6`)
9. **Genealogy** — read the submitted Manufacture SE `items`: consumed (`is_finished_item=0`) vs produced
   (`is_finished_item=1`) plus each bundle's `Serial and Batch Entry` rows → build consumed-into / produced-from
   edges; reconcile with `Serial No.work_order` / `Batch.reference_name`. (`§7`)
