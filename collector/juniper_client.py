"""
collector/juniper_client.py
===========================

Runs the Junos commands for one device and returns parsed records.

It depends ONLY on the abstract `DeviceSession` (run(command) -> str), so it
works unchanged with the SSH jumphost provider, the future OAuth provider,
or a fake session in unit tests.

Command sequence (matches the requested extraction hierarchy)
-------------------------------------------------------------
1. show version | display json                  -> Hostname (optional, best effort)
2. show interfaces descriptions | display json  -> list of physical + logical links
3. For every PHYSICAL interface from (2):
       show interfaces <name> extensive | display json   -> error counters
   or, in "bulk" mode, a single
       show interfaces extensive | display json
   filtered locally (faster on big chassis, larger output).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from collector.jumphost_provider import DeviceCommandError, DeviceSession
from collector.parser import (
    InterfaceDescription,
    InterfaceErrors,
    ParseError,
    bundle_from_description,
    parse_descriptions,
    parse_extensive,
    parse_hostname,
)

log = logging.getLogger(__name__)

# Allowed interface-name characters. Names come from device output, but we
# still validate before inserting into a CLI string (defence in depth
# against command injection, e.g. a crafted description or a typo).
_IFNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/:.\-]{0,63}$")

# Physical-port prefixes worth checking for errors. Internal/pseudo
# interfaces (lo0, fxp0, em0, irb, pp0, demux0, ...) are skipped.
DEFAULT_PREFIXES = ("ge-", "xe-", "et-", "ae")

CMD_VERSION = "show version | display json"
CMD_DESCRIPTIONS = "show interfaces descriptions | display json"
CMD_EXTENSIVE_ONE = "show interfaces {name} extensive | display json"
CMD_EXTENSIVE_ALL = "show interfaces extensive | display json"


@dataclass
class CollectedInterface:
    """
    Merge of description row (step 4) + error counters (step 5).

    This is what the normalizer receives. `error` holds a per-interface
    failure message so one bad port does not abort the whole device.
    """

    name: str
    description: str
    bundle: Optional[str]
    admin_status: Optional[str]
    oper_status: Optional[str]
    errors: Optional[InterfaceErrors] = None
    error: Optional[str] = None


@dataclass
class DeviceCollection:
    """Everything collected from one device in one run."""

    device: str
    hostname: Optional[str]
    interfaces: List[CollectedInterface] = field(default_factory=list)
    logical: List[InterfaceDescription] = field(default_factory=list)
    notes: str = ""   # diagnostic summary (counts) shown when nothing was collected


class JuniperClient:
    """
    Thin command layer over a DeviceSession.

    Args:
        session:  An open DeviceSession (caller owns its lifecycle).
        prefixes: Interface name prefixes to include in error collection.
        progress: Optional callback(done, total, ifname) for UI progress bars.
    """

    def __init__(
        self,
        session: DeviceSession,
        prefixes: Iterable[str] = DEFAULT_PREFIXES,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> None:
        self.session = session
        self.prefixes = tuple(prefixes)
        self.progress = progress

    # -- individual commands -------------------------------------------------
    def get_hostname(self) -> Optional[str]:
        """Best-effort hostname; never fails the collection."""
        try:
            return parse_hostname(self.session.run(CMD_VERSION))
        except (DeviceCommandError, ParseError) as exc:
            log.warning("hostname lookup failed on %s: %s", self.session.device, exc)
            return None

    def get_descriptions(self) -> List[InterfaceDescription]:
        """Step 4: all physical and logical links with descriptions."""
        return parse_descriptions(self.session.run(CMD_DESCRIPTIONS))

    def get_extensive(self, name: str) -> Optional[InterfaceErrors]:
        """Step 5: error counters for one physical interface."""
        if not _IFNAME_RE.match(name):
            raise ValueError(f"Refusing unsafe interface name: {name!r}")
        rows = parse_extensive(self.session.run(CMD_EXTENSIVE_ONE.format(name=name)))
        return rows[0] if rows else None

    def get_extensive_bulk(self) -> Dict[str, InterfaceErrors]:
        """Step 5 (bulk mode): one command, indexed by interface name."""
        return {r.name: r for r in parse_extensive(self.session.run(CMD_EXTENSIVE_ALL))}

    # -- orchestration -------------------------------------------------------
    def _wanted(self, row: InterfaceDescription) -> bool:
        """Physical, matching prefix, and administratively configured."""
        return (not row.is_logical) and row.name.startswith(self.prefixes)

    def collect(self, bulk: bool = False, only: Optional[Iterable[str]] = None) -> DeviceCollection:
        """
        Run the full sequence for this device.

        Args:
            bulk: Use a single `show interfaces extensive` instead of one
                  command per port.
            only: Optional subset of interface names (e.g. ["ae21", "et-0/0/0"]).

        Returns:
            DeviceCollection with one CollectedInterface per physical port.
        """
        result = DeviceCollection(device=self.session.device, hostname=self.get_hostname())
        descriptions = self.get_descriptions()
        result.logical = [d for d in descriptions if d.is_logical]

        targets = [d for d in descriptions if self._wanted(d)]
        if only:
            # "all" / "*" mean "no filter" (a user may type them in the portal).
            wanted = [n.strip() for n in only
                      if n and n.strip() and n.strip().lower() not in ("all", "*", "any")]
        else:
            wanted = []
        if wanted:
            wanted_set = set(wanted)
            targets = [d for d in targets if d.name in wanted_set]
            # Explicitly requested ports that are missing from the description
            # list (no description configured, or an ae bundle) are still
            # queried directly: the user asked for them by name.
            found = {d.name for d in targets}
            for name in wanted:
                if name not in found and _IFNAME_RE.match(name):
                    targets.append(InterfaceDescription(
                        name=name, admin_status=None, oper_status=None,
                        description="", bundle=bundle_from_description(name, ""),
                        is_logical=False))
                    found.add(name)

        phys_names = [d.name for d in descriptions if not d.is_logical]
        log.info("device=%s descriptions: physical=%d logical=%d targets=%d",
                 result.device, len(phys_names), len(result.logical), len(targets))
        sample_names = ",".join(phys_names[:5])
        result.notes = (f"descriptions physical={len(phys_names)} logical={len(result.logical)} "
                        f"targets={len(targets)}"
                        + (f" sample=[{sample_names}]" if sample_names else ""))

        bulk_map = self.get_extensive_bulk() if bulk else {}

        for idx, d in enumerate(targets, start=1):
            item = CollectedInterface(
                name=d.name,
                description=d.description,
                bundle=d.bundle,
                admin_status=d.admin_status,
                oper_status=d.oper_status,
            )
            try:
                item.errors = bulk_map.get(d.name) if bulk else self.get_extensive(d.name)
                if item.errors is None:
                    item.error = "No extensive data returned"
            except (DeviceCommandError, ParseError, ValueError) as exc:
                # Isolate failures per port; continue with the rest.
                item.error = str(exc)
                log.warning("device=%s if=%s failed: %s", result.device, d.name, exc)

            result.interfaces.append(item)
            if self.progress:
                self.progress(idx, len(targets), d.name)

        return result
