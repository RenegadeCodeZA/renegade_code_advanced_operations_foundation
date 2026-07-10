"""Item genealogy: transformation edges + trace queries (D-009 #4).

Depot records Repack/Split/Merge edges (kitting, HU splits with lot change);
forge will record Consumed Into / Produced From at manufacture time. Custody
(who/where/when) lives in Handling Unit Movement + Task Activity — edges are
strictly material transformations.
"""

import frappe
from frappe.utils import now_datetime


def record_edge(
	*,
	edge_type: str,
	company: str,
	parent: dict | None = None,
	child: dict | None = None,
	qty: float = 0,
	uom: str | None = None,
	voucher: tuple[str, str] | None = None,
	voucher_detail: str | None = None,
) -> str:
	"""parent/child: {"item", "batch"?, "serial"?, "handling_unit"?}"""
	parent = parent or {}
	child = child or {}
	doc = frappe.get_doc(
		{
			"doctype": "Item Genealogy Edge",
			"edge_type": edge_type,
			"company": company,
			"occurred_at": now_datetime(),
			"parent_item": parent.get("item"),
			"parent_batch": parent.get("batch"),
			"parent_serial": parent.get("serial"),
			"parent_handling_unit": parent.get("handling_unit"),
			"child_item": child.get("item"),
			"child_batch": child.get("batch"),
			"child_serial": child.get("serial"),
			"child_handling_unit": child.get("handling_unit"),
			"qty": qty,
			"uom": uom,
			"voucher_type": voucher[0] if voucher else None,
			"voucher_no": voucher[1] if voucher else None,
			"voucher_detail": voucher_detail,
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


EDGE_FIELDS = [
	"name", "edge_type", "occurred_at", "qty", "uom",
	"parent_item", "parent_batch", "parent_serial",
	"child_item", "child_batch", "child_serial",
	"voucher_type", "voucher_no",
]


def trace_forward(*, batch: str | None = None, serial: str | None = None, max_depth: int = 10) -> list[dict]:
	"""What did this lot/serial become? (consumed-into chains)"""
	return _walk({"batch": batch, "serial": serial}, direction="forward", max_depth=max_depth)


def trace_back(*, batch: str | None = None, serial: str | None = None, max_depth: int = 10) -> list[dict]:
	"""What went into this lot/serial? (produced-from chains)"""
	return _walk({"batch": batch, "serial": serial}, direction="back", max_depth=max_depth)


def _walk(start, *, direction, max_depth):
	seen_edges = set()
	results = []
	frontier = [start]
	for depth in range(max_depth):
		next_frontier = []
		for node in frontier:
			filters = {}
			side = "parent" if direction == "forward" else "child"
			other = "child" if direction == "forward" else "parent"
			if node.get("batch"):
				filters[f"{side}_batch"] = node["batch"]
			elif node.get("serial"):
				filters[f"{side}_serial"] = node["serial"]
			else:
				continue
			for edge in frappe.get_all("Item Genealogy Edge", filters=filters, fields=EDGE_FIELDS):
				if edge.name in seen_edges:
					continue
				seen_edges.add(edge.name)
				edge["depth"] = depth + 1
				results.append(edge)
				next_frontier.append(
					{"batch": edge.get(f"{other}_batch"), "serial": edge.get(f"{other}_serial")}
				)
		if not next_frontier:
			break
		frontier = next_frontier
	return results
