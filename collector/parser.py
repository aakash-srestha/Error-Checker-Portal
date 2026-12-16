"""
collector/parser.py
===================

Turns raw Junos `| display json` text into plain Python records.

Junos JSON quirks handled here
------------------------------
1. Every leaf is wrapped:  "mtu": [ {"data": "9192"} ]   -> "9192"
2. Numbers arrive as strings: "0", "4486646", "1.2e-12"   -> int / float
3. Flags are  "data": [null]  (presence = true)
4. Captured CLI output may contain the prompt line
   ("user@jnpr-klpr-01_MX960> show ...") before the JSON and
   "{master}" after it. `extract_json()` strips both.
5. A field that does not exist on a given interface type (e.g. FEC on an
   `ae` bundle or on a 10G port) is simply absent -> stored as None, NOT 0,
   so the portal can show "n/a" instead of a misleading zero.

Field schema
------------
`FIELD_GROUPS` below is the single source of truth for which counters are
extracted. The Admin Panel, the DB model, and the Google Sheet header row
are all generated from it, so adding a counter = adding one string here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

Number = Union[int, float]

# ---------------------------------------------------------------------------
# Schema: Junos container name -> ordered list of leaf counters to extract.
# Names are EXACTLY as they appear in Junos JSON.
# ---------------------------------------------------------------------------
FIELD_GROUPS: Dict[str, List[str]] = {
    "input-error-list": [
        "input-errors",
        "input-drops",
        "framing-errors",
        "input-runts",
        "input-discards",
        "input-l3-incompletes",
        "input-l2-channel-errors",
        "input-l2-mismatch-timeouts",
        "input-fifo-errors",
        "input-resource-errors",
    ],
    "output-error-list": [
        "carrier-transitions",
        "output-errors",
        "output-collisions",
        "output-drops",
        "aged-packets",
        "mtu-errors",
        "hs-link-crc-errors",
        "output-fifo-errors",
        "output-resource-errors",
    ],
    "stp-traffic-statistics": [
        "stp-input-bytes-dropped",
        "stp-output-bytes-dropped",
        "stp-input-packets-dropped",
        "stp-output-packets-dropped",
    ],
    "ethernet-fec-statistics": [
        "fec_ccw_count",
        "fec_nccw_count",
        "fec_ccw_error_rate",
        "fec_nccw_error_rate",
    ],
    "ethernet-mac-statistics": [
        "input-crc-errors",
        "output-crc-errors",
        "input-fifo-errors",
        "output-fifo-errors",
        "input-total-errors",
        "output-total-errors",
    ],
}

# Bundle tag convention seen in descriptions: "jnpr-lmhi-01_et-0/1/2[ae8]"
_BUNDLE_TAG_RE = re.compile(r"\[(ae\d+)\]", re.IGNORECASE)
# Prompt line: "aakash.shrestha1@jnpr-klpr-01_MX960> show ..."
_PROMPT_RE = re.compile(r"^\s*[\w.\-]+@([\w.\-]+?)(?:_[A-Z0-9]+)?[>#]", re.MULTILINE)


class ParseError(ValueError):
    """Raised when device output is not valid Junos JSON."""


# ---------------------------------------------------------------------------
# Data classes returned to the caller
# ---------------------------------------------------------------------------
@dataclass
class InterfaceDescription:
    """
    One row of `show interfaces descriptions`.

    Use case:
        Builds the list of physical ports to query in step 5 and supplies
        the Bundle (AE) column, which is only encoded in the description
        tag "[aeNN]" - the extensive output of a member port does not say
        which bundle it belongs to in a simple field.
    """

    name: str
    admin_status: Optional[str]
    oper_status: Optional[str]
    description: str
    bundle: Optional[str]
    is_logical: bool


@dataclass
class InterfaceErrors:
    """
    Error counters for ONE physical interface from `show interfaces X extensive`.

    `groups` mirrors FIELD_GROUPS:
        {"input-error-list": {"input-errors": 0, ...}, ...}
    A missing counter is None (not supported on that port type).
    """

    name: str
    description: Optional[str]
    admin_status: Optional[str]
    oper_status: Optional[str]
    groups: Dict[str, Dict[str, Optional[Number]]] = field(default_factory=dict)
    raw_error_match: str = ""


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------
def _merge_duplicate_keys(pairs: List[tuple]) -> Dict[str, Any]:
    """
    JSON object_pairs_hook that merges duplicate keys whose values are lists.

    Junos `| display json` can emit multiple `"physical-interface"` or
    `"logical-interface"` keys inside the same `interface-information` object
    (for example, one block for PICs and another for `lo0`). Standard
    `json.loads` overwrites earlier keys with the last one (`lo0`), losing
    every real port. Extending list values preserves all of them.
    """
    merged: Dict[str, Any] = {}
    for key, value in pairs:
        if key in merged and isinstance(merged[key], list) and isinstance(value, list):
            merged[key].extend(value)
        else:
            merged[key] = value
    return merged


def extract_json(raw: str) -> Dict[str, Any]:
    """
    Strip CLI noise around the JSON document and parse it.

    Starts at the first line consisting only of '{' (the Junos root brace),
    which skips the echoed prompt/command and any leading "{master}" line,
    then decodes exactly one JSON object so trailing noise is ignored.
    """
    if not raw or "{" not in raw:
        raise ParseError("Output contains no JSON object")

    # Find the first line that is exactly "{" (Junos pretty-prints the root
    # brace on its own line); fall back to the first "{" character.
    match = re.search(r"^\s*\{\s*$", raw, re.MULTILINE)
    start = match.start() if match else raw.index("{")
    body = raw[start:].lstrip()

    try:
        # raw_decode parses ONE complete JSON value and ignores whatever
        # follows it (e.g. a trailing "{master}" line or the next prompt).
        doc, _end = json.JSONDecoder(object_pairs_hook=_merge_duplicate_keys).raw_decode(body)
        return doc
    except json.JSONDecodeError as exc:
        raise ParseError(f"Invalid JSON from device: {exc.msg} at pos {exc.pos}") from exc


def hostname_from_prompt(raw: str) -> Optional[str]:
    """
    Pull the device hostname from an echoed prompt, if present.

    "aakash.shrestha1@jnpr-klpr-01_MX960> ..." -> "jnpr-klpr-01"
    Used only as a fallback when `show version` is unavailable.
    """
    m = _PROMPT_RE.search(raw or "")
    return m.group(1) if m else None


def leaf(node: Dict[str, Any], key: str) -> Optional[Any]:
    """
    Return the unwrapped value of a Junos leaf: node[key][0]["data"].

    Returns None if the key is absent or empty. Flag leaves ([null]) return
    True so callers can test presence.
    """
    items = node.get(key)
    if not items or not isinstance(items, list):
        return None
    data = items[0].get("data") if isinstance(items[0], dict) else None
    if isinstance(data, list):        # flag leaf: "data": [null]
        return True
    return data


def to_number(value: Any) -> Optional[Number]:
    """
    Convert a Junos counter string to int (preferred) or float.

    "0" -> 0, "4486646" -> 4486646, "1.5e-12" -> 1.5e-12, "" / None -> None.
    Non-numeric strings (rare, e.g. "n/a") also return None.
    """
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        try:
            return float(s)
        except ValueError:
            return None


def bundle_from_description(name: str, description: str) -> Optional[str]:
    """
    Determine the AE bundle an interface belongs to.

    * "ae21"                                  -> "ae21" (it IS the bundle)
    * description "jnpr-lmhi-01_et-0/1/2[ae8]" -> "ae8"
    * no tag                                   -> None
    """
    if re.fullmatch(r"ae\d+", name, re.IGNORECASE):
        return name.lower()
    m = _BUNDLE_TAG_RE.search(description or "")
    return m.group(1).lower() if m else None


def _interface_information(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Return the first `interface-information` container or raise."""
    info = doc.get("interface-information")
    if not info:
        raise ParseError("JSON has no 'interface-information' root")
    return info[0]


# ---------------------------------------------------------------------------
# Command-level parsers
# ---------------------------------------------------------------------------
def parse_descriptions(raw: str) -> List[InterfaceDescription]:
    """
    Parse `show interfaces descriptions | display json`.

    Returns physical interfaces first (in device order), then logical units.
    Logical units are kept for display/inventory, but only physical ones are
    queried for errors because Junos keeps error counters per physical port.
    """
    info = _interface_information(extract_json(raw))
    rows: List[InterfaceDescription] = []

    for key, is_logical in (("physical-interface", False), ("logical-interface", True)):
        for node in info.get(key, []):
            name = leaf(node, "name") or ""
            desc = leaf(node, "description") or ""
            rows.append(
                InterfaceDescription(
                    name=name,
                    admin_status=leaf(node, "admin-status"),
                    oper_status=leaf(node, "oper-status"),
                    description=desc,
                    bundle=bundle_from_description(name, desc),
                    is_logical=is_logical,
                )
            )
    return rows


def _extract_groups(node: Dict[str, Any]) -> Dict[str, Dict[str, Optional[Number]]]:
    """
    Pull every counter in FIELD_GROUPS out of one physical-interface node.

    Each group container is itself wrapped in a list: node[group][0][field].
    """
    result: Dict[str, Dict[str, Optional[Number]]] = {}
    for group, fields in FIELD_GROUPS.items():
        container_list = node.get(group) or [{}]
        container = container_list[0] if isinstance(container_list[0], dict) else {}
        result[group] = {f: to_number(leaf(container, f)) for f in fields}
    return result


def build_raw_error_match(groups: Dict[str, Dict[str, Optional[Number]]]) -> str:
    """
    Human-readable summary of NON-ZERO counters, e.g.
        "output-error-list.output-drops=4486646; stp-traffic-statistics.stp-output-packets-dropped=1709964"

    Stored in the "Raw Error Match Output" column so an engineer sees at a
    glance what triggered the status flag without opening the full JSON.
    """
    hits = []
    for group, fields in groups.items():
        for f, v in fields.items():
            if v not in (None, 0, 0.0):
                hits.append(f"{group}.{f}={v}")
    return "; ".join(hits)


def parse_extensive(raw: str) -> List[InterfaceErrors]:
    """
    Parse `show interfaces <name> extensive | display json`.

    Normally returns one element; returns several if a wildcard or the bulk
    `show interfaces extensive` command was used.
    """
    info = _interface_information(extract_json(raw))
    out: List[InterfaceErrors] = []
    for node in info.get("physical-interface", []):
        groups = _extract_groups(node)
        out.append(
            InterfaceErrors(
                name=leaf(node, "name") or "",
                description=leaf(node, "description"),
                admin_status=leaf(node, "admin-status"),
                oper_status=leaf(node, "oper-status"),
                groups=groups,
                raw_error_match=build_raw_error_match(groups),
            )
        )
    return out


def parse_hostname(raw: str) -> Optional[str]:
    """
    Parse `show version | display json` for the configured host-name.

    Handles both single-RE ("software-information") and dual-RE
    ("multi-routing-engine-results") layouts. Falls back to the prompt.
    """
    try:
        doc = extract_json(raw)
    except ParseError:
        return hostname_from_prompt(raw)

    sw = doc.get("software-information")
    if not sw:
        try:
            sw = (doc["multi-routing-engine-results"][0]
                  ["multi-routing-engine-item"][0]["software-information"])
        except (KeyError, IndexError, TypeError):
            sw = None
    if sw:
        return leaf(sw[0], "host-name")
    return hostname_from_prompt(raw)
