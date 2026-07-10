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
