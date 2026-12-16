"""
collector/providers/sample_jumphost.py
======================================

Offline `JumphostProvider` implementation backed by the local `samples/` JSON
captures.

Use case
--------
1. Allows engineers and administrators to test the complete portal -> normalizer
   -> database -> Admin Panel column layout -> Google Sheets pipeline without
   needing live network reachability to `jumphost.wlink.com.np`.
2. Serves as a concrete proof that `collector/service.py` and
   `collector/juniper_client.py` depend strictly on the abstract
   `JumphostProvider` / `DeviceSession` contract.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from collector.jumphost_provider import Credentials, DeviceSession, JumphostProvider
from collector.parser import extract_json

SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "samples"


class _SampleDeviceSession(DeviceSession):
    """
    In-memory `DeviceSession` returning realistic Junos JSON from `samples/`.
    """

    def __init__(self, device: str) -> None:
        self.device = device
        self._desc = (SAMPLES_DIR / "descriptions_trimmed.json.txt").read_text(
            encoding="utf-8"
        )
        self._ext_doc = extract_json(
            (SAMPLES_DIR / "extensive_member_trimmed.json.txt").read_text(
                encoding="utf-8"
            )
        )

    def run(self, command: str, timeout: Optional[int] = None) -> str:
        """Simulate Junos operational CLI JSON responses."""
        if command.startswith("show version"):
            return json.dumps(
                {"software-information": [{"host-name": [{"data": self.device}]}]}
            )
        if command.startswith("show interfaces descriptions"):
            return self._desc
        if "extensive" in command:
            # Extract requested interface name ("show interfaces <ifname> extensive ...")
            parts = command.split()
            ifname = parts[2] if len(parts) >= 4 and parts[2] != "extensive" else "et-0/0/0"
            doc = json.loads(json.dumps(self._ext_doc))
            phys = doc["interface-information"][0]["physical-interface"][0]
            phys["name"] = [{"data": ifname}]
            return json.dumps(doc)
        return "{}"

    def close(self) -> None:
        """No network resources to release in sample mode."""


class SampleJumphostProvider(JumphostProvider):
    """Swappable provider returning `_SampleDeviceSession` instances."""

    name = "sample"

    def open_device_session(
        self,
        device: str,
        jumphost_creds: Credentials,
        device_creds: Optional[Credentials] = None,
    ) -> DeviceSession:
        return _SampleDeviceSession(device=device)
