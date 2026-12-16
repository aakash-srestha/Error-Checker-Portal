"""
collector/providers/oauth_jumphost.py
=====================================

Placeholder for the future OAuth-based access service.

When the service exists, implement:
  * `from_config()`        - read broker URL / client ID from config
  * `open_device_session()`- exchange the user's OAuth token for device
                             access and return a DeviceSession subclass
                             whose `run()` calls the broker.

Then set JUMPHOST_PROVIDER=oauth. No other module needs to change.
"""

from __future__ import annotations

from typing import Optional

from collector.jumphost_provider import Credentials, DeviceSession, JumphostProvider


class OAuthJumphostProvider(JumphostProvider):
    """Not implemented yet - raises clearly if selected by mistake."""

    name = "oauth"

    @classmethod
    def from_config(cls, config: dict) -> "OAuthJumphostProvider":
        return cls()

    def open_device_session(
        self,
        device: str,
        jumphost_creds: Credentials,
        device_creds: Optional[Credentials] = None,
    ) -> DeviceSession:
        raise NotImplementedError(
            "OAuth access provider is not available yet; set JUMPHOST_PROVIDER=ssh"
        )
