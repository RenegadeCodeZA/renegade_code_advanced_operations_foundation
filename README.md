# Renegade Code Advanced Operations Foundation

Shared operational primitives for the Renegade Code advanced operations product line
on ERPNext v16 + HRMS v16:

- **Storage Locations** — a properly named physical location hierarchy (zone / aisle /
  rack / level / position) beneath ERPNext Warehouses. ERPNext's `Bin` remains what it
  is (an item-warehouse balance record); physical locations are never called "Bin".
- **Handling Units** — LPN model: creation, labeling, nesting (carton → pallet),
  contents, moves, merges/splits, full movement history.
- **Operations Tasks** — a generic directed-work task engine: task types, priorities,
  assignment strategies, claim/confirm device APIs, interleaving-capable.
- **Scan and Label** — GS1-128 / GS1 DataMatrix scan resolution plus internal label
  formats; template-driven label generation; camera-scanning UI components.
- **Operations Quality** — shared hold/release and inspection-trigger primitives.
- **Operations Foundation** — event dispatcher, versioned API conventions with
  idempotency, per-site/per-company configuration framework, employee performer
  pattern.

Consumed by `renegade_code_depot` (Advanced Warehousing) today and
`renegade_code_forge` (Advanced Manufacturing) in the future. Depends only on
ERPNext + HRMS.

## Documentation

- `docs/ARCHITECTURE.md` — three-app strategy, module boundaries, integration contracts
- `docs/DOCTYPE_SPEC.md` — doctype specification + ERD
- `docs/API_CONTRACT.md` — versioned public API surface
- `docs/ROADMAP.md` — phased implementation roadmap
- `docs/DECISION_LOG.md` — running record of design decisions
- `docs/research/` — ERPNext/HRMS/Frappe v16 internals research memos

## License

Proprietary. Copyright (c) 2026 Renegade Code.
