# 03 — Frappe v16 Framework Mechanics (pre-design research)

**Source read:** `v16-src/frappe/frappe` at `__version__ = "16.25.0"` (`frappe/__init__.py`), plus `v16-src/erpnext/erpnext` for pattern examples.
**Citation convention:** paths are relative to the package root, i.e. `frappe/...` = `v16-src/frappe/frappe/...`, `erpnext/...` = `v16-src/erpnext/erpnext/...`. Every claim below was read from source; line numbers are exact for v16.25.0.

Topics 1, 2, 3, 6 were read first-hand for this memo; topics 4, 5, 7–14 were verified against source by delegated readers and cross-checked. Nothing here is from memory.

---

## 1. API routing, dispatch, envelopes, error → HTTP, rate limit, CSRF

### 1.1 Entry point & version routing
All HTTP enters `application()` (`frappe/app.py:98`). `/api/*` is delegated to `frappe.api.handle(request)` (`frappe/app.py:120-121`). The API router is a werkzeug `Map` built once (`frappe/api/__init__.py:91-100`):

```python
API_URL_MAP = Map([
    Submount("/api", v1_rules),                 # legacy unversioned == v1
    Submount(f"/api/{ApiVersion.V1.value}", v1_rules),   # /api/v1/*
    Submount(f"/api/{ApiVersion.V2.value}", v2_rules),   # /api/v2/*
], strict_slashes=False, merge_slashes=False)
```

So **v16 ships TWO REST APIs**: v1 (`frappe/api/v1.py`) and v2 (`frappe/api/v2.py`). Bare `/api/method/...` and `/api/v1/method/...` both hit v1 rules. `get_api_version()` decides version purely by path prefix `/api/v2` (`frappe/api/__init__.py:103-109`) — anything else is treated as V1. **Our public path `/api/method/<app>.api.v1.*` therefore runs through Frappe's V1 dispatch and gets the V1 response/error envelope by default** (our `v1` is a namespace in the method path, not Frappe's API version).

### 1.2 `/api/method` dispatch internals
v1 route `Rule("/method/<path:method>", endpoint=handle_rpc_call)` (`frappe/api/v1.py:141`). `handle_rpc_call` sets `frappe.form_dict.cmd = method` and calls `frappe.handler.handle()` (`frappe/api/v1.py:34-40`). `handle()` → `execute_cmd(cmd)` (`frappe/handler.py:46-53`), which:
1. `frappe.override_whitelisted_method(cmd)` (allows `override_whitelisted_methods` hook redirection) — `frappe/handler.py:67`.
2. Checks Server Script `_api` map — `frappe/handler.py:70-72`.
3. `get_attr(cmd)` resolves the dotted path — `frappe/handler.py:75`, `256-269` (bare names without `.` are deprecated in v17).
4. `is_whitelisted(method)` + `is_valid_http_method(method)` — `frappe/handler.py:83-84`.
5. `return frappe.call(method, **frappe.form_dict)` — `frappe/handler.py:86`.

The return value is placed at `frappe.response["message"]` (**V1**, `frappe/handler.py:62`). v2's `handle_rpc_call` instead returns the value and the api layer puts it at `frappe.response["data"]` (**V2**, `frappe/api/__init__.py:63-68`). This is a concrete envelope difference: **v1 success payload is under `message`, v2 under `data`**.

v2 also exposes richer resource routes: `/api/v2/document/<doctype>` (list/create), `/document/<doctype>/<name>` (GET/PATCH/PUT/DELETE), `/document/<doctype>/<name>/method/<method>` (run controller method), `/doctype/<doctype>/count`, `/doctype/<doctype>/meta`, `/method/run_doc_method` (`frappe/api/v2.py:271-299`). v2 `document_list` supports a **controller `get_list(query)` static hook** that mutates the QueryBuilder (`frappe/api/v2.py:100-160`) and returns `has_next_page` by over-fetching `limit+1` (`:133,159`).

### 1.3 `@frappe.whitelist` options
`frappe/__init__.py:424-461`:
```python
def whitelist(allow_guest=False, xss_safe=False, methods=None):
    if not methods:
        methods = ["GET", "POST", "PUT", "DELETE"]
    def innerfn(fn):
        fn = validate_argument_types(fn, apply_condition=_in_request_or_test)  # type hints enforced in requests
        whitelisted.add(fn)
        allowed_http_methods_for_whitelisted_func[fn] = methods
        if allow_guest: guest_methods.add(fn)
        ...
```
Key facts:
- **`methods=["POST"]`** restricts HTTP verbs; enforced by `is_valid_http_method` which throws `PermissionError` if `request.method` not allowed (`frappe/handler.py:99-110`). Skipped inside `safe_exec` and background jobs (`:100-105`).
- **`allow_guest=True`** adds to `guest_methods`; guests are otherwise rejected by `is_whitelisted` (`frappe/__init__.py:464-472`). For guests, **all string args in `form_dict` are HTML-sanitized** unless `xss_safe=True` (`frappe/__init__.py:474-479`).
- **Type-hint validation is automatic** in request/test context (`validate_argument_types`, `frappe/__init__.py:448`) — annotate service args (`item_code: str`, `qty: float`) and Frappe coerces/validates; a bad type becomes a 4xx, not a 500.

### 1.4 Argument deserialization (JSON body vs form)
`make_form_dict(request)` (`frappe/app.py:327-346`): if `request.is_json` it `orjson.loads` the body into `form_dict`; otherwise it merges `request.args` (query) + `request.form` (urlencoded/multipart). Bad JSON → `frappe.throw(_("Invalid request body"), frappe.DataError)` (`:333`). A top-level JSON **list** body lands at `form_dict["data"]` (`:343-344`). So a whitelisted method's kwargs come from `**frappe.form_dict` regardless of transport. `Request.max_form_memory_size = None` (`frappe/app.py:73`) removes werkzeug's 500KB form cap. Max content length defaults to 25MB or `max_file_size` conf (`frappe/app.py:202`).

### 1.5 Response serialization & custom envelopes
`frappe.response` (a.k.a. `frappe.local.response`) is a `_dict` serialized to JSON by `as_json()` (`frappe/utils/response.py:146-156`) via `orjson_dumps(frappe.local.response, default=json_handler)`. **The entire `frappe.response` dict IS the JSON body.** To return a custom envelope from a service method, either return a dict (lands under `message` in v1 / `data` in v2) **or** write keys directly onto `frappe.response`. `json_handler` (`:222-261`) serializes dates/timedelta/Decimal/Path/UUID/`__json__` objects.

**HTTP status** is set by `frappe.local.response.http_status_code` — `as_json` pops it and applies it to the werkzeug `Response` (`frappe/utils/response.py:150-152`). Endpoints do this directly, e.g. delete returns 202 (`frappe/api/v1.py:69`, `frappe/api/v2.py:212`). **This is how we return e.g. 201 Created or 409 from a service method without raising.**

### 1.6 Exceptions → HTTP responses (and suppressing tracebacks)
Every Frappe exception carries a class attribute `http_status_code` (`frappe/exceptions.py`). The full map we can rely on:

| Exception | status | Exception | status |
|---|---|---|---|
| `ValidationError` / `FrappeTypeError` | 417 | `AuthenticationError` / `SessionExpired` | 401 |
| `PermissionError` | 403 | `DoesNotExistError` / `PageDoesNotExistError` | 404 |
| `NameError` / `DuplicateEntryError` | 409 | `CSRFTokenError` | 400 |
| `TooManyRequestsError` / `RateLimitExceededError` | 429 | `LinkExpired` | 410 |
| `UnsupportedMediaType` | 415 | `SessionStopped`/`ServiceUnavailableError`/`InReadOnlyMode`/`QueueOverloaded` | 503 |
| `SessionBootFailed` | 500 | (no attr) | **default 500** (`frappe/app.py:352`) |

`handle_exception` (`frappe/app.py:349-419`) computes `http_status_code = getattr(e, "http_status_code", 500)`. For `/api/*` (or ajax/`Accept: application/json`) it calls `report_error(status_code)` (`frappe/app.py:364-367`) which builds the JSON error envelope. On any exception the request DB is rolled back: `db.rollback(chain=True)` (`frappe/app.py:146-147`). DB deadlock/lock-timeout on a 500 is remapped to **508** (`frappe/app.py:372-377`).

**Error envelopes** (`frappe/utils/response.py:39-65`):
- **V1** sets `frappe.response["exc_type"] = <ExceptionClassName>` always; `frappe.response["exception"] = <last traceback line>` **only if `is_traceback_allowed()`**. `_server_messages` / `_error_message` carry the user message (`_make_logs_v1`, `:190-209`).
- **V2** sets `frappe.local.response.errors = [{"type": <ClassName>, "exception": <full traceback if allowed>, ...merged msgprint fields...}]` (`:54-60`), and `messages` (`_make_logs_v2`, `:212-219`).

**Suppressing tracebacks (already the production default):** `is_traceback_allowed()` (`frappe/utils/response.py:68-78`) returns true only on a dev server, **or** when System Setting `allow_error_traceback` is on AND the caller `is_system_user()`. So for token-auth device clients in production, **no traceback and no stack leak — only `exc_type` + the throw() message.** For fully deterministic error codes we still want our own envelope (see 1.7), because `exc_type` exposes internal class names.

### 1.7 How `frappe.throw` produces structured user errors
`throw(msg, exc=ValidationError, title, as_list, ...)` → `msgprint(raise_exception=exc, ...)` (`frappe/utils/messages.py:138-169`). `msgprint` appends a structured entry to `frappe.message_log` with a generated `__frappe_exc_id`, then raises `exc(msg)` tagged with the same id (`frappe/utils/messages.py:104-118`, `48-59`). In V2, `_link_error_with_message_log` (`frappe/utils/response.py:81-88`) matches that id and **merges the message/title/indicator into the `errors[]` entry** — so a single `frappe.throw(_("Bin empty"), frappe.ValidationError)` yields a clean `{type, message, title, indicator}` error with status 417. **Design a small set of custom exception subclasses with explicit `http_status_code` + a stable `error_code` attribute and a thin wrapper that renders `{ok:false, error:{code,message}}` — do not rely on `exc_type`.**

### 1.8 Rate limiting
Two independent mechanisms:
1. **Global**, per site config `rate_limit = {"limit": N, "window": S}` → `RateLimiter` counts CPU-time across a redis window key (`frappe/rate_limiter.py:15-101`), applied in `application()`; rejection raises `TooManyRequestsError` (429) and emits `X-RateLimit-*` + `Retry-After` headers (`frappe/rate_limiter.py:81-91`, headers wired in `frappe/app.py:257-259`).
2. **Per-endpoint decorator** `@frappe.rate_limit(key=..., limit=..., seconds=..., methods=..., ip_based=True)` (`frappe/rate_limiter.py:104-174`) — redis `INCR` keyed on `rl:{cmd}:{ip}:{key_value}`; over-limit raises `RateLimitExceededError` (429). `limit` may be a callable. **Use this decorator on login/scan-submit endpoints to throttle per-device.**

### 1.9 CSRF rules (token vs session)
`validate_csrf_token` (`frappe/auth.py:81-97`) short-circuits (no check) when **any** of: method is safe (not in `UNSAFE_HTTP_METHODS = {POST,PUT,DELETE,PATCH}`), `conf.ignore_csrf`, no session, **`frappe.session.data.csrf_token` is empty**, header/`form_dict` `csrf_token` matches, or referrer is allow-listed. **Token/API-key/OAuth auth creates no `csrf_token` in session data → CSRF is effectively bypassed for device clients.** Only cookie/session browser requests carry a `csrf_token` and must send `X-Frappe-CSRF-Token` on unsafe methods. CSRF failure sets `disable_traceback` and throws `CSRFTokenError` (400).

---

## 2. Auth for device clients

### 2.1 The auth pipeline
`validate_auth()` runs before routing (`frappe/app.py:104`, impl `frappe/auth.py:629-644`). It parses `Authorization: <type> <token>` (split on space, must be 2 parts), then tries `validate_oauth` (Bearer) and `validate_auth_via_api_keys`, then `auth_hooks`. **If an `Authorization` header was present but user is still Guest → raises `AuthenticationError` (401)** (`frappe/auth.py:643-644`).

### 2.2 API key/secret (recommended for handhelds)
`validate_auth_via_api_keys` (`frappe/auth.py:687-710`) accepts two header forms:
- `Authorization: token <api_key>:<api_secret>` (`:701-703`)
- `Authorization: Basic base64(api_key:api_secret)` (`:698-700`)

`validate_api_key_secret` (`frappe/auth.py:713-739`): looks up `api_key` on **User** by default (or another doctype via header `Frappe-Authorization-Source`), decrypts stored `api_secret`, and on match calls `frappe.set_user(user)` (`:731-736`). Keys are per-User (`User.api_key`/`api_secret`, secret stored encrypted). **OAuth Bearer** tokens are also supported (`OAuth Bearer Token` doctype, `frappe/auth.py:647-684`) with scopes.

### 2.3 Session vs token; `frappe.session.user`
Cookie sessions resume via `sid` (`LoginManager`, `frappe/auth.py:121-145`); token auth sets the user without a persistent session. In any whitelisted method, `frappe.session.user` is the authenticated user (Guest if unauthenticated). IP restriction (`validate_ip_address`, `frappe/auth.py:463-501`) is bypassed for `/api/method/frappe.realtime.*` only.

### 2.4 Per-worker auth on shared devices — options
Core has **no built-in fast user-switch**. Practical patterns, all core-supported:
- **One API key per worker** (User-level `api_key`/`api_secret`): device stores/rotates the key at login; `frappe.session.user` is then the worker — clean audit trail. Login/attempt throttling via `LoginAttemptTracker` (redis, `frappe/auth.py:530-626`).
- **Shared device (service) key + explicit `worker_id` arg** validated by the service against an "operator PIN" store, with the *device* identity in `frappe.session.user`. Cheaper switching but you lose per-user `owner`/permission attribution — enforce worker identity in the service layer instead.
- `Frappe-Authorization-Source` lets api keys live on a **custom doctype** (e.g. a `Depot Device` doctype) rather than User (`frappe/auth.py:697,718`) — good for device-scoped credentials.

Recommendation: **User-per-worker + API key** for attribution; add a lightweight PIN endpoint (rate-limited) that returns a short-lived key for quick switching on a shared handheld.

---

## 3. Idempotency, locking, transactions (service-layer core)

### 3.1 No built-in idempotency
**A full-tree search for `idempot` in `frappe/` returns ZERO hits.** There is no request-dedup, no idempotency-key store, nothing. We build it.

### 3.2 Transaction semantics (critical)
One implicit transaction per request. `begin()` issues `START TRANSACTION` and is re-issued after every commit/rollback (`frappe/database/database.py:1171-1174,1191,1212`). End-of-request disposition in `sync_database()` (`frappe/app.py:422-432`):
```python
if frappe.local.request.method in UNSAFE_HTTP_METHODS or frappe.local.flags.commit:
    db.commit(chain=True)
else:
    db.rollback(chain=True)
```
**Consequences:** a `POST/PUT/DELETE/PATCH` **auto-commits at the end** of a successful request; a `GET` **auto-rolls back** (set `frappe.flags.commit = True` if a GET must persist). Any uncaught exception → rollback (`frappe/app.py:146-147`). Manual `frappe.db.commit()`/`rollback()` are available but **disabled inside doc-event handlers** (`_disable_transaction_control` warns and no-ops, `frappe/database/database.py:1178-1180,1216-1217`).

**Savepoints** (nested, DB-only — rollback watchers do NOT fire): `frappe.db.savepoint(name)`, `frappe.db.rollback(save_point=name)`, `frappe.db.release_savepoint(name)` (`frappe/database/database.py:1219-1230`), plus a context-manager/decorator `frappe.database.savepoint(catch=Exception)` that auto-rolls-back to the savepoint on the caught exception (`frappe/database/database.py:1576-1598`). **Use for per-line partial failure in bulk ops** (e.g. wave release: one bad line rolls back only that savepoint).

### 3.3 Locking primitives available
- **DB row locks (preferred for idempotency + stock):** `for_update=True` on `frappe.db.get_value/get_values/get_single_value` and `frappe.get_doc(dt, dn, for_update=True)` → `SELECT ... FOR UPDATE` (`frappe/database/database.py:527,546,606,885,900-907`). v1/v2 `update_doc` already fetch `for_update=True` (`frappe/api/v1.py:52`, `frappe/api/v2.py:197`).
- **Naming counter lock:** `getseries` takes `SELECT ... FOR UPDATE` on the `tabSeries` row (see §11).
- **Document file-lock (weak):** `doc.lock(timeout)` / `doc.unlock()` create a lock **file** (`frappe/model/document.py:1859-1885`), used for `queue_action` background submit; `DOCUMENT_LOCK_EXPIRY` auto-expiry. Explicitly "weak, race-prone" (`frappe/utils/file_lock.py:24-33`) — not for tight critical sections.
- **Strong process lock:** `frappe.utils.synchronization.filelock(name, timeout=30, is_global=False)` context manager over the `filelock` library (`frappe/utils/synchronization.py:17-49`). Cross-process, filesystem-based; site- or bench-scoped.
- **No Redis distributed-lock helper** is exposed (`frappe.cache` is redis but offers only `setnx`/`incrby`/`expire`, not a lock abstraction).

### 3.4 Idempotency-key store — recommended design
Build a custom doctype, e.g. **`Depot Idempotency Key`**, with a **unique** `idempotency_key` field, plus `request_hash`, `status` (Processing/Completed), `response_snapshot` (Code/JSON), `endpoint`, `user`, `creation`. Flow inside the (POST) service method, all in the request's single transaction:
1. `INSERT` the key row. A duplicate hits the unique constraint → `DuplicateEntryError` (409) / `UniqueValidationError`; catch it, then `get_value(... for_update=True)` the existing row and **return its `response_snapshot`** (replay) — if still `Processing`, return 409/retry-after.
2. On first-time: process the business write, store the serialized response on the key row, set `status=Completed`.
3. Because the key row and the business rows share the transaction, the auto-commit at request end makes insertion+result atomic; a mid-request failure rolls back BOTH (no orphan key). Optionally scope the key with `request_hash` to detect key-reuse-with-different-body.

This leans on: unique constraint (dedup), `for_update` (serialize concurrent replays), single-transaction commit (atomicity) — all confirmed above.

---

## 4. Doc events & controller hooks

### 4.1 Dispatch
Every hook flows through `run_method` (`frappe/model/document.py:1207-1225`): runs the controller method + all app `doc_events` (via `Document.hook`), then `run_notifications`, `run_webhooks`, `run_server_script_for_doc_event`. `run_trigger` is an alias (`:1229`).

### 4.2 Exact firing order
**INSERT** (`Document.insert`, `frappe/model/document.py:415-490`): `before_insert` (:457) → `before_naming` → `autoname` (via `set_new_name`, `frappe/model/naming.py:153,189`) → `before_validate` → `validate` → `before_save` (via `run_before_save_methods`, `frappe/model/document.py:1352-1373`) → framework `_validate` + `db_insert` → `after_insert` (:482) → `on_update` → `on_change` (via `run_post_save_methods`, `:1406-1435`).

**SAVE** (existing, `_save`, `:536-589`): `before_validate` → `validate` → `before_save` → `db_update` → `on_update` → `on_change`.

**SUBMIT** (`_action="submit"`): adds `before_submit` (`:1376`) and `on_submit` after `on_update` (`:1417-1418`).
**CANCEL**: `before_cancel` (`:1378`), `_validate` skipped (`:573`), `on_cancel` + `check_no_back_links_exist` (`:1419-1421`).
**UPDATE-AFTER-SUBMIT** (`_action="update_after_submit"`): `before_update_after_submit` (`:1380`) → `on_update_after_submit` (`:1423`).
**DELETE** (`frappe/model/delete_doc.py`): `on_trash` (:165) → `on_change` (:167) → row delete → `after_delete` (:185). No standard `before_delete`.
**`on_change` is ALWAYS the last hook** (`:1435`) and also fires on `db_set` (`:1529`).

### 4.3 Multi-app merge order
`Document.hook`'s `composer` (`frappe/model/document.py:1594-1616`) runs the controller's own method FIRST, then doctype-specific handlers, then `"*"` wildcard handlers. Across apps, handlers run in **installed-apps order** (`frappe.get_doc_hooks` → `get_hooks` → `_load_app_hooks`, `frappe/__init__.py:929,946,966-968`). Inside a handler, `_disable_transaction_control` is incremented (`:1599`) so handlers cannot commit/rollback. v16 lets a handler be `def h(doc)` OR `def h(doc, method)` (`_accepts_method_argument`, `:51`).

### 4.4 `override_doctype_class` vs `extend_doctype_class` (both in v16)
- `override_doctype_class`: **replaces** the class; override must subclass the original; **last app wins** (`frappe/model/base_document.py:110-127`).
- `extend_doctype_class` (v16): **mixes** extension classes into the MRO, composing across ALL apps (`frappe/model/base_document.py:139,179-208`). **Prefer this when several WMS modules layer behavior on one stock doctype** — no single-winner conflict.

### 4.5 Virtual doctypes
`frappe/model/virtual_doctype.py` — a virtual controller must implement instance `db_insert`, `db_update`, `load_from_db`, `delete` and static `get_list`, `get_count`, `get_stats` (`:23-56`, validated `:71-93`). `is_virtual` short-circuits child-table load (`document.py:325`), child insert (`:477`), `update_children` (`:626`), `update_single` (`:759`). Good for exposing an external system (e.g. a conveyor/PLC) as a doctype without a DB table.

---

## 5. Background jobs

### 5.1 `frappe.enqueue`
`frappe/utils/background_jobs.py:76-116`:
```python
def enqueue(method, queue="default", timeout=None, event=None, is_async=True,
    job_name=None, now=False, enqueue_after_commit=False, *,
    on_success=None, on_failure=None, at_front=False, job_id=None,
    deduplicate=False, at_front_when_starved=False, **kwargs)
```
`now=True` or `is_async=False` runs synchronously via `frappe.call` (`:152-154`). `enqueue_doc(dt, dn, method, ...)` wraps a controller method (`:212-235`).

### 5.2 Queues & timeouts
`short=300s, default=300s, long=1500s` (`get_queues_timeout`, `frappe/utils/background_jobs.py:53-61`); extra queues from `workers` in common config. Unknown queue name → throw (`validate_queue`, `:550`). Backpressure: `MAX_QUEUED_JOBS=500` + slack, else `QueueOverloaded` 503 (`:44,723`).

### 5.3 Deduplication
`deduplicate=True` **requires** `job_id`; if a job with that id is already `QUEUED`/`STARTED` the new enqueue is dropped (`frappe/utils/background_jobs.py:119-137`). `is_job_enqueued(job_id)` (`:670`), `create_job_id` namespaces per-site (`:655`). **Use `job_id` + `deduplicate=True` so a double-tapped "release wave" button cannot double-process.**

### 5.4 `enqueue_after_commit`
Registers the enqueue on `frappe.db.after_commit` (`:205`); the job is actually sent to Redis only in `commit()` (`frappe/database/database.py:1194`) and is **discarded on rollback** (`:1203`). **Use for all side-effects that must not fire if the doc write rolls back** (label print, ERP notify, webhook dispatch).

### 5.5 Retry & failure
`execute_job` (`frappe/utils/background_jobs.py:239-306`) auto-retries **up to 5 times** on deadlock / lock-timeout / explicit `RetryBackgroundJobError` with `sleep(retry+1)` backoff (`:276-290`); other exceptions → rollback + `log_error` + re-raise (RQ marks failed). Success → `commit(chain=True)`. Failed-registry trimmed to 1000, 7-day TTL (`:37-38,708`).

### 5.6 Scheduler & `scheduler_events`
Tick default 240s (`frappe/utils/scheduler.py:26`). `hooks.py` `scheduler_events` supports list keys `all`/`hourly`/`daily`/`weekly`/`monthly`/`yearly` (+ `_long`/`_maintenance`) and a **`cron` dict** `{ "*/5 * * * *": [methods] }` (`frappe/core/doctype/scheduled_job_type/scheduled_job_type.py:221-246`). Each maps to a `Scheduled Job Type` doc; dedup via `rq_job_id = "scheduled_job||<name>"` (`:99`). `Long`/`Maintenance` frequencies run on the `long` queue (`:187`).

### 5.7 Progress
`frappe.publish_progress(percent, title, doctype, docname, description, task_id)` (`frappe/realtime.py:12-21`) — thin wrapper over `publish_realtime("progress", ...)`, targets the doc room or current user. **Use to drive a progress bar during count generation / wave release.**

---

## 6. Realtime (socketio)

### 6.1 `publish_realtime` signature & rooms
`frappe/realtime.py:23-83`:
```python
def publish_realtime(event=None, message=None, room=None, user=None,
    doctype=None, docname=None, task_id=None, after_commit=False)
```
Room resolution (`:58-71`): explicit `room` > `task_progress:<id>` (task) > `user:<user>` > `doc:<dt>/<name>` (doctype+docname) > `all` (site). Room helpers: `get_doctype_room→"doctype:<dt>"`, `get_doc_room→"doc:<dt>/<name>"`, `get_user_room→"user:<u>"`, `get_site_room→"all"`, `get_task_progress_room`, `get_website_room` (`:159-181`). `list_update` auto-targets the doctype room; `msgprint` targets the user (`:52-56`).

### 6.2 Transport & after_commit
`emit_via_redis` publishes JSON `{event, message, room, namespace: site}` to the Redis `events` channel (`frappe/realtime.py:100-115`) which the Node socketio server relays to browsers. With `after_commit=True`, emits are buffered on `frappe.db.after_commit` and flushed on commit / cleared on rollback (`:73-81,86-97`) — **use this for doc-derived updates so the client never sees a value that rolled back.** `notify_update()` already publishes `doc_update`+`list_update` after commit (`frappe/model/document.py:1454,1464-1474`).

### 6.3 Desk page subscription & permissions
Client subscribes with `frappe.realtime.on(event, handler)`; forms auto-subscribe to their doc room via `doc_subscribe`/`doc_open` (`frappe/public/js/frappe/socketio_client.js:101-108,151-175`). Socketio auth uses `frappe.realtime.get_user_info` gated by `X-Frappe-Socket-Secret` (`frappe/realtime.py:142-156`); **doc-room joins are permission-checked server-side via the whitelisted `frappe.realtime.has_permission(doctype, name)` → `frappe.has_permission(..., throw=True)`** (`frappe/realtime.py:118-121`).

### 6.4 Throttling high-frequency task-board updates
Every `publish_realtime` is a Redis PUBLISH + socket fan-out. For a busy task board, **do not emit per-row on every field change.** Options: emit to a single **doctype room** (`get_doctype_room`) with a coalesced/debounced payload, batch updates in a scheduled/after-commit flush, and let the client reconcile. Prefer `after_commit=True` to avoid pre-commit chatter. Consider a dedicated lightweight "board tick" event over full `doc_update`.

---

## 7. Desk UI construction

### 7.1 Custom pages
Convention `frappe.pages['<name>'].on_page_load = function(wrapper){ var page = frappe.ui.make_app_page({parent: wrapper, title, single_column}); ... }` — real example `frappe/desk/page/backups/backups.js:1`; class-hosting example `frappe/printing/page/print/print.js:1-6`. Page doc has `module`, `page_name`, `standard`, `roles`, `system_page` (`frappe/core/doctype/page/page.py:27-34`); in developer mode it exports to `<module>/page/<name>/` and scaffolds the `.js` (`:86-100`). Assets loaded from `<module>/page/<page>/<page>.{js,css,html}` (`:143-192`); extra JS via **`page_js` hook** (`:194-197`, hook shape `frappe/hooks.py:22`). App-wide desk JS/CSS via `app_include_js`/`app_include_css` (`.bundle.js` esbuild entrypoints, `frappe/hooks.py:25-39`); per-doctype form JS via `doctype_js` (`:47-50`). **Custom apps ship pages as in-app files in the module's `page/` folder, not fixtures.**

### 7.2 Workspaces (v16 = EditorJS `content` blocks)
A Workspace doc has arrays `charts`, `shortcuts`, `number_cards`, `quick_lists`, `links`, `custom_blocks`, plus **`content`** = a JSON-encoded EditorJS block array (`frappe/core/workspace/build/build.json:4`; block types `shortcut`/`card`/`chart`/`number_card`/`spacer`, `.../users/users.json:9`). `links` = `Card Break` headers + `Link` rows. Shipped as `<module>/workspace/<name>/<name>.json`.

### 7.3 Number cards & dashboard charts (custom sources)
**Client resolves custom sources.** Dashboard Chart type `Custom` loads the Chart Source's JS which registers `frappe.dashboards.chart_sources["<Source>"] = {method: "<dotted.py.path>", filters}` (`frappe/public/js/frappe/widgets/chart_widget.js:843-857`), then fetches via `frappe.xcall(settings.method, ...)`. Number Card `Custom` needs a `method` dotted path (`frappe/desk/doctype/number_card/number_card.py:38,72-74`); dispatched client-side (`number_card_widget.js:135-155`). **A custom source = a `@frappe.whitelist()` function + (for charts) a source folder with `<name>.js` config.**

### 7.4 List views
`frappe.listview_settings["<Doctype>"] = { onload(listview){...}, ... }` shipped as `<doctype>_list.js` (example `frappe/core/doctype/rq_job/rq_job_list.js:1`). ~40 in core.

---

## 8. Barcode scanning in core (CRITICAL)

### 8.1 Camera scanning — `frappe.ui.Scanner` (reusable!)
Core bundles **html5-qrcode** (Zxing-based, QR + 1D). Class `frappe.ui.Scanner` in `frappe/public/js/frappe/scanner/index.js`, imported into the desk bundle (`frappe/public/js/desk.bundle.js:114` `import "./frappe/scanner";`) → **globally available and reusable in custom desk pages.** Constructor opts: `container`, `dialog` (auto-builds dialog), `multiple`, `on_scan`, `minimizable`, `primary_action*` (`index.js:4-21,70-92`). It starts `Html5Qrcode` with `facingMode:"environment"` (rear camera), `fps:10, qrbox:250` (`index.js:27-58`); `on_scan(decodedResult)` where payload is `decodedResult.result.text`. Lib lazy-loaded via `frappe.require(".../html5-qrcode.min.js")` (`index.js:99-101`). **Reuse pattern:** `new frappe.ui.Scanner({dialog:true, multiple:true, on_scan(r){ /* r.result.text */ }}).scan()`.

### 8.2 scan_barcode field control
A **Data** field with `options:"Barcode"` gets a scan button (`frappe/public/js/frappe/form/controls/data.js:73-74,146-172`) that opens the Scanner and writes `data.result.text` back via `set_value`.

### 8.3 Barcode/QR GENERATION — mostly absent server-side
- Client display only: `Barcode` fieldtype control uses **JsBarcode** (SVG) (`frappe/public/js/frappe/form/controls/barcode.js:1,44-78`).
- Server-side: the ONLY generator is 2FA QR via **pyqrcode** (`frappe/twofactor.py:373-386`), not a general utility. **There is NO general `get_barcode`/`get_qr` server function and no `python-barcode`/`qrcode`/`segno` dependency in core.** → **For server-side label barcode/QR images we must add our own lib.**

---

## 9. Permissions

### 9.1 Model
`has_permission(doctype, ptype="read", doc=None, user=None, ...)` (`frappe/permissions.py:79-224`): Administrator bypass (:107); child tables check parent (:120-129); doc-present → `get_doc_permissions` else role-only `get_role_permissions`. **Role perms apply only at `permlevel == 0`** (`is_perm_applicable`, `:314-315`); higher permlevels are field-level, enforced by `validate_higher_perm_levels` during insert/save (`frappe/model/document.py:460,569`). `if_owner` downgrades a grant to owner-only (`frappe/permissions.py:321-338`).

### 9.2 User Permissions (doc-scoped) & query conditions
`has_user_permission` filters by allowed docs on the doc's own doctype + every Link field (skipping `ignore_user_permissions`) (`frappe/permissions.py:351-478`); compiled to SQL `IN(...)` in list views (`frappe/model/db_query.py:1127-1155`). **`permission_query_conditions` hooks** return SQL WHERE fragments AND-joined per doctype (`frappe/model/db_query.py:1157-1180`). **`has_permission` hooks can only DENY, never grant** (`frappe/permissions.py:481-498`).

### 9.3 Service-layer helpers
`frappe.has_permission(dt, ptype, doc, throw=True)` raises `PermissionError` (`frappe/__init__.py:584-630`); `frappe.only_for(roles, message=False)` raises unless the user has a role (Administrator bypass) (`frappe/__init__.py:532-555`). `frappe.flags.ignore_permissions` / `insert(ignore_permissions=True)` short-circuits `Document.has_permission` (`frappe/model/document.py:391-392,440-441,550-551`). **Roles & Role Profiles are standard doctypes** (`frappe/core/doctype/role`, `frappe/core/doctype/role_profile`) → **shippable as fixtures.**

---

## 10. Fixtures & patches

### 10.1 Fixtures
Hook is a list of doctype strings or dicts `{"dt"|"doctype", "filters", "or_filters", "prefix"}` (`frappe/utils/fixtures.py:76-80`). Synced on `bench migrate` via `sync_fixtures()` (post-schema, `frappe/migrate.py:169-171`) which `import_doc(..., sort=True)` **upserts** each `<app>/fixtures/*.json` (`frappe/utils/fixtures.py:12-44`). Export: `bench export-fixtures` (`frappe/commands/utils.py:405-416`).

### 10.2 Custom fields — fixtures vs code
`Custom Field` doctype at `frappe/custom/doctype/custom_field`. In-code helpers `create_custom_field(...)` / `create_custom_fields({...})` are **idempotent** (skip existing, update-on-change) (`frappe/custom/doctype/custom_field/custom_field.py:297-384`). Custom Fields also sync during migrate (`frappe/migrate.py:154`). **Prefer in-code `create_custom_fields` in an install/after-migrate hook for deterministic, reviewable schema; reserve fixtures for data-like config (Roles, custom Print Formats, settings records).**

### 10.3 Patches
`frappe/patches.txt` uses `[pre_model_sync]` / `[post_model_sync]` sections; migrate runs pre → `sync_all()` schema → post (`frappe/migrate.py:136-145`, `frappe/modules/patch_handler.py:9-34`). **Idempotency:** each patch's dotted path is recorded in `Patch Log` (`skipped=0`) and never re-run (`patch_handler.py:54-81`); to force a re-run, change the string (append a comment token). `finally:` patches run last; `execute:` lines are raw `exec`.

---

## 11. Naming

### 11.1 Dispatch
`set_new_name(doc)` (`frappe/model/naming.py:141-198`): `before_naming` → autoincrement/UUID/amended/single/Document Naming Rule → controller `autoname()` → `autoname` property options → hash fallback → `validate_name`. Property branches (`set_name_from_naming_options`, `:210-233`): `field:`, `naming_series:`, `prompt`, `format:`, or `#`-containing → `make_autoname`.

### 11.2 Concurrency-safe counter
`getseries(key, digits)` (`frappe/model/naming.py:408-423`) does `SELECT current ... FOR UPDATE` on the `tabSeries` row keyed by the resolved prefix, then `UPDATE current+1` (or INSERT). **Row-locked per prefix** → concurrent inserts sharing a prefix are serialized. `tabSeries(name PK, current int)` (`frappe/database/mariadb/framework_mariadb.sql:238-242`). `parse_naming_series` (`:326-387`) expands `#####` (counter), date tokens `YY/MM/DD/YYYY/JJJ/WW/timestamp`, `{fieldname}` from the doc, and `naming_series_variables` hook.

### 11.3 Per-company/site configurable numbering (e.g. `LPN-#####`)
Embed the company/site value in the resolved prefix so **each company gets its own `tabSeries` row and independent lock-protected counter**: a series like `LPN-.{company}.-.#####` or `format:LPN-{company_abbr}-{#####}` yields prefixes `LPN-COMP_A-`, `LPN-COMP_B-` each counting independently (`frappe/model/naming.py:376-378` field substitution; `:408,417,421` per-prefix lock). Store the configurable prefix in a Single settings doctype (§13). **Avoid `append_number_if_name_exists` (`:522-546`) for high concurrency — it lacks the Series row lock and can race.**

---

## 12. Printing (label output, future ZPL)

### 12.1 Engine & PDF
Renderer `frappe/www/printview.py`: Standard builder, custom Jinja string (`custom_format`), or WeasyPrint beta (`:140-274`). `Print Format.print_format_type` ∈ `{Jinja, JS}` (`frappe/printing/doctype/print_format/print_format.json:100-107`). `frappe.get_print` (`frappe/utils/print_utils.py:15-110`) renders the printview and optionally a PDF. **Three PDF generators in v16:** wkhtmltopdf (default, `frappe/utils/pdf.py:106-151`), **Chromium/headless** (new, `frappe/utils/pdf.py:167-188` + `pdf_generator/chrome_pdf_generator.py`), WeasyPrint (builder-beta, `frappe/utils/weasyprint.py`). Selected via `Print Format.pdf_generator` + the `pdf_generator` hook (`frappe/hooks.py:100`).

### 12.2 Raw / ZPL
**Raw printing IS supported**: `Print Format.raw_printing` (check) + `raw_commands` (Code/Jinja) fields — description says any string-based printer language (ZPL/EPL/ESC-POS) rendered server-side via Jinja (`print_format.json:108-133`). Server render via `frappe.www.printview.get_rendered_raw_commands(...)` returns `{"raw_commands": <rendered text>}` (`printview.py:371-389`). **Delivery is client-side via QZ Tray** (`frappe/printing/page/print/print.js:572-586`). Server-side **network printing is CUPS/IPP + PDF only** (`frappe/utils/print_format.py:318-349`, `Network Printer Settings` doctype) — it does NOT send raw ZPL over a socket. **No native ZPL socket sender in core.**

### 12.3 Cleanest ZPL path for us
Either (a) a `raw_printing=1` Print Format with ZPL-in-Jinja and render server-side, or (b) plain `frappe.render_template(zpl_template, {"doc": doc})` for full control (`frappe/utils/print_format.py:304` shows the pattern). **We implement the delivery ourselves** (raw TCP `:9100` sender or QZ Tray), and any **barcode-image-on-label** generation ourselves (§8.3).

---

## 13. Config storage

### 13.1 Singles
`is_single` docs store `(doctype, field, value)` rows in `Singles`. `frappe.db.get_single_value(dt, field, cache=True)` casts to field type and caches per-request in `value_cache` (bypassed when `for_update=True`) (`frappe/database/database.py:878-928`). Write via `set_single_value` clears the doc cache (`:843-876`). Model routes single insert/save to `update_single` (`frappe/model/document.py:471-472`).

### 13.2 Patterns to copy
`System Settings` is the canonical global single. **ERPNext uses per-module Single "… Settings" doctypes** (e.g. `Stock Settings`, `issingle:1`, `erpnext/stock/doctype/stock_settings/stock_settings.json:603`) for defaults, with **per-company overrides as fields on the `Company` doctype**. → **Adopt: a Single "WMS/Depot Settings" for site defaults + company-level override fields resolved at read time.**

### 13.3 Strategy pattern (pluggable implementations)
Two ERPNext patterns worth copying:
1. **Select-of-implementations dispatched in code** — `Stock Settings.valuation_method` Select `FIFO/Moving Average/LIFO` (`stock_settings.json:135-137`) keys into an algorithm dispatch.
2. **Priority-ordered rule records** — `Putaway Rule` with int `priority`, selected at runtime by `order_by="priority asc, capacity desc"` (`erpnext/stock/doctype/putaway_rule/putaway_rule.py:33,243-274`). **This is the model for configurable put-away/pick strategies: a rule doctype with `priority` + filters, no code change to add/retune a strategy.**

---

## 14. Monitoring / health

- **`frappe.monitor`** (`frappe/monitor.py`): opt-in via `conf.monitor`; one record/request-or-job (site, uuid, ip, method, path, duration µs, status, response length) pushed to Redis list `monitor-transactions` and flushed to `logs/monitor.json.log` (`:16-137`). Honors inbound `X-Frappe-Request-Id`; `get_trace_id()` exposed in the `X-Frappe-Request-Id` response header (`frappe/app.py:261-262`).
- **`frappe.log_error(title, message, ...)`** (`frappe/utils/error.py:37-80`): smart title/message swap; creates `Error Log`. **Title (`method`) truncated to 140 chars** in the controller (`frappe/core/doctype/error_log/error_log.py:28-34`); body is unbounded Code. Auto-purge after 30 days.
- **`track_changes`/Version**: `save_version()` no-ops unless `meta.track_changes` (`frappe/model/document.py:1433,1549-1572`); when on, each non-empty diff inserts **one `Version` doc per save** (`frappe/core/doctype/version/version.py:47-57`). **Cost is real for high-churn doctypes.** → **Leave `track_changes` OFF on hot-path/ledger/Task doctypes** (per-save flag `flags.ignore_version` also available).
- **`recorder.py`**: on-demand SQL/profile recorder gated by redis flag, 10-min auto-disable (`frappe/recorder.py:23,330-360`) — dev tool, not production health.

---

## Design consequences for foundation/depot

- **Own the API envelope.** Frappe's `/api/method/<app>.api.v1.*` returns V1 shape (`message`, and on error `exc_type` + optional traceback). Build a thin decorator that wraps every public service method: catch our custom exception hierarchy (each with explicit `http_status_code` + stable `error_code`), set `frappe.local.response.http_status_code`, and return `{ok, data|error:{code,message,details}}`. Never leak `exc_type`/tracebacks — production already suppresses tracebacks for non-System users (`is_traceback_allowed`), but internal class names still leak in V1.
- **Idempotency is ours to build.** No core support. Use a custom `Idempotency Key` doctype with a **unique** key, `for_update` replay, and the request's single auto-committing transaction for atomicity. POST auto-commits at request end; GET auto-rolls-back (`sync_database`). This is the exact substrate our idempotent scan endpoints need.
- **Locking:** use **DB `for_update` row locks** for stock/bin/idempotency critical sections (transactional, released on commit). Use `synchronization.filelock` only for cross-process singletons (e.g. a nightly recount guard). The weak `doc.lock()` file-lock is only for background-submit dedup.
- **Device auth:** User-per-worker + API-key (`Authorization: token key:secret`) gives clean `owner`/permission attribution and **bypasses CSRF** (no session csrf_token). Provide a rate-limited PIN→short-lived-key endpoint for quick switching on shared handhelds. Consider `Frappe-Authorization-Source` to host keys on a `Depot Device` doctype.
- **Event dispatcher:** ride `doc_events` (fires Notifications/Webhooks/Server Scripts for free, in installed-apps order) but centralize our lifecycle-event emission in an internal dispatcher called from `on_update`/`on_submit`, and **fan out via `frappe.enqueue(..., enqueue_after_commit=True)`** so events/webhooks never fire on rolled-back writes. Use `extend_doctype_class` (not override) when layering behavior on shared doctypes.
- **Background bulk ops:** `queue="long"` (1500s) + `job_id`+`deduplicate=True` for wave release / count generation; wrap per-line work in savepoints for partial-failure isolation; drive progress via `publish_progress`.
- **Realtime supervisor dashboards:** emit `after_commit=True` to **doctype rooms** with coalesced payloads (not per-row per-change) to avoid socket storms; doc rooms are permission-gated server-side (`frappe.realtime.has_permission`). Subscribe in desk pages via `frappe.realtime.on`.
- **Scanning UI:** reuse `frappe.ui.Scanner` (html5-qrcode, rear camera) in custom Android-phone desk pages — no third-party JS needed for camera *scanning*. But **add a server-side barcode/QR image lib ourselves** (core generates none server-side) and **implement ZPL delivery ourselves** (`raw_printing` Jinja renders ZPL text; core has no socket sender).
- **Naming:** partition operational counters by company via prefix-embedded naming series (`LPN-.{company}.-.#####`) so each company gets an independently row-locked `tabSeries` counter — safe under concurrent scans.
- **Config:** Single "Depot Settings" for site defaults + Company-field overrides; model pluggable put-away/pick strategies on the ERPNext `Putaway Rule` priority-ordered-records pattern (data-driven, no code change to retune).
- **Fixtures/patches hygiene:** custom fields via idempotent in-code `create_custom_fields` (reviewable), data-config via fixtures with `filters`; patches tracked once in `Patch Log` — never mutate a shipped patch, add a new one.
- **Monitoring:** keep `track_changes` OFF on high-churn Task/ledger doctypes (one Version INSERT per save); enable `frappe.monitor` in prod; remember `log_error` title caps at 140 chars — put detail in the body.
