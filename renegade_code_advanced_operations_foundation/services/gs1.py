"""GS1-128 / GS1 DataMatrix Application Identifier parser.

Pure function, no framework state. Handles:
- symbology identifier prefixes (]C1, ]d2, ]Q3, ]e0)
- FNC1 group separator (ASCII 29 / GS) terminating variable-length AIs
- human-readable "(01)0614141..." parenthesized form
- fixed-length AIs, variable-length AIs, date AIs (YYMMDD, day 00 = month end),
  decimal AIs (implied decimal position in the 4th digit, e.g. 310n)

Returns {"ais": {ai: {raw, value, label}}, "gs1": bool}.
Unknown AIs in an otherwise-valid GS1 string are preserved raw under their AI
where the AI is parseable, else parsing stops and the remainder is reported.
"""

import re
from datetime import date

GS = "\x1d"
SYMBOLOGY_PREFIXES = ("]C1", "]d2", "]Q3", "]e0")

# ai -> (label, fixed_length or None for variable(max), kind)
# kind: str | date | int | decimal (decimal digit taken from 4th char of AI)
AI_TABLE = {
	"00": ("sscc", 18, "str"),
	"01": ("gtin", 14, "str"),
	"02": ("gtin_contained", 14, "str"),
	"10": ("batch", None, "str"),
	"11": ("production_date", 6, "date"),
	"13": ("packaging_date", 6, "date"),
	"15": ("best_before_date", 6, "date"),
	"17": ("expiry_date", 6, "date"),
	"20": ("variant", 2, "str"),
	"21": ("serial", None, "str"),
	"22": ("consumer_product_variant", None, "str"),
	"240": ("additional_id", None, "str"),
	"241": ("customer_part_no", None, "str"),
	"250": ("secondary_serial", None, "str"),
	"30": ("var_count", None, "int"),
	"37": ("count", None, "int"),
	"400": ("order_number", None, "str"),
	"410": ("ship_to_gln", 13, "str"),
	"414": ("location_gln", 13, "str"),
	"91": ("internal_91", None, "str"),
	"92": ("internal_92", None, "str"),
	"93": ("internal_93", None, "str"),
	"94": ("internal_94", None, "str"),
	"95": ("internal_95", None, "str"),
	"96": ("internal_96", None, "str"),
	"97": ("internal_97", None, "str"),
	"98": ("internal_98", None, "str"),
	"99": ("internal_99", None, "str"),
}

# decimal-family AIs: first 3 digits + decimal-position digit
DECIMAL_AI_PREFIXES = {
	"310": ("net_weight_kg", 6),
	"311": ("length_m", 6),
	"312": ("width_m", 6),
	"313": ("height_m", 6),
	"314": ("area_m2", 6),
	"315": ("net_volume_l", 6),
	"316": ("net_volume_m3", 6),
	"320": ("net_weight_lb", 6),
	"330": ("gross_weight_kg", 6),
	"337": ("kg_per_m2", 6),
}

VARIABLE_MAX = 30

_PAREN_RE = re.compile(r"^\((\d{2,4})\)")


def is_probably_gs1(raw: str) -> bool:
	if not raw:
		return False
	if raw.startswith(SYMBOLOGY_PREFIXES):
		return True
	if _PAREN_RE.match(raw):
		return True
	# heuristic: starts with a known fixed AI and is long enough
	head2 = raw[:2]
	if head2 in ("00", "01", "02") and len(raw) >= 16 and raw[: 2 + 14].isdigit():
		return True
	return False


def parse(raw: str) -> dict:
	"""Parse a GS1 element string. Raises ValueError when not parseable."""
	if raw is None:
		raise ValueError("empty scan")
	text = raw.strip()
	gs1_mode = False
	for prefix in SYMBOLOGY_PREFIXES:
		if text.startswith(prefix):
			text = text[len(prefix):]
			gs1_mode = True
			break

	if _PAREN_RE.match(text):
		return _parse_parenthesized(text)

	if not (gs1_mode or is_probably_gs1(text)):
		raise ValueError("not a GS1 element string")

	ais = {}
	i = 0
	while i < len(text):
		if text[i] == GS:
			i += 1
			continue
		matched = _match_ai(text, i)
		if not matched:
			if not ais:
				raise ValueError(f"unknown AI at position {i}")
			ais["_unparsed_remainder"] = {"raw": text[i:], "value": text[i:], "label": "unparsed"}
			break
		ai, label, fixed_len, kind, ai_len = matched
		i += ai_len
		if fixed_len is not None:
			value_raw = text[i : i + fixed_len]
			if len(value_raw) < fixed_len:
				raise ValueError(f"AI {ai} expects {fixed_len} chars, got {len(value_raw)}")
			i += fixed_len
		else:
			end = text.find(GS, i)
			if end == -1:
				end = min(len(text), i + VARIABLE_MAX)
			value_raw = text[i:end]
			i = end
		ais[ai] = {"raw": value_raw, "value": _convert(value_raw, kind, ai), "label": label}
	if not ais:
		raise ValueError("no AIs parsed")
	return {"ais": ais, "gs1": True}


def _match_ai(text, i):
	for length in (4, 3, 2):
		candidate = text[i : i + length]
		if len(candidate) < length or not candidate.isdigit():
			continue
		if length == 4 and candidate[:3] in DECIMAL_AI_PREFIXES:
			label, fixed = DECIMAL_AI_PREFIXES[candidate[:3]]
			return candidate, label, fixed, "decimal", 4
		if candidate in AI_TABLE:
			label, fixed, kind = AI_TABLE[candidate]
			return candidate, label, fixed, kind, length
	return None


def _convert(raw, kind, ai):
	if kind == "date":
		return _gs1_date(raw)
	if kind == "int":
		return int(raw) if raw.isdigit() else raw
	if kind == "decimal":
		decimals = int(ai[3])
		return int(raw) / (10 ** decimals)
	return raw


def _gs1_date(raw):
	if len(raw) != 6 or not raw.isdigit():
		return raw
	yy, mm, dd = int(raw[0:2]), int(raw[2:4]), int(raw[4:6])
	year = 2000 + yy if yy <= 50 else 1900 + yy
	if dd == 0:  # GS1: day 00 = last day of month
		if mm == 12:
			return date(year, 12, 31).isoformat()
		return (date(year, mm + 1, 1) - __import__("datetime").timedelta(days=1)).isoformat()
	try:
		return date(year, mm, dd).isoformat()
	except ValueError:
		return raw


def _parse_parenthesized(text) -> dict:
	ais = {}
	i = 0
	while i < len(text):
		match = _PAREN_RE.match(text[i:])
		if not match:
			raise ValueError(f"expected (AI) at position {i}")
		ai = match.group(1)
		i += match.end()
		next_paren = text.find("(", i)
		value_raw = text[i:] if next_paren == -1 else text[i:next_paren]
		i = len(text) if next_paren == -1 else next_paren
		spec = _lookup(ai)
		if not spec:
			ais[ai] = {"raw": value_raw, "value": value_raw, "label": f"ai_{ai}"}
			continue
		label, _fixed, kind = spec
		ais[ai] = {"raw": value_raw, "value": _convert(value_raw, kind, ai), "label": label}
	if not ais:
		raise ValueError("no AIs parsed")
	return {"ais": ais, "gs1": True}


def _lookup(ai):
	if len(ai) == 4 and ai[:3] in DECIMAL_AI_PREFIXES:
		label, fixed = DECIMAL_AI_PREFIXES[ai[:3]]
		return label, fixed, "decimal"
	if ai in AI_TABLE:
		return AI_TABLE[ai]
	return None


def verify_gs1_check_digit(digits: str) -> bool:
	"""Validate SSCC-18 / GTIN-14 style mod-10 check digit."""
	if not digits.isdigit() or len(digits) < 8:
		return False
	body, check = digits[:-1], int(digits[-1])
	total = 0
	for position, char in enumerate(reversed(body)):
		weight = 3 if position % 2 == 0 else 1
		total += int(char) * weight
	return (10 - (total % 10)) % 10 == check
