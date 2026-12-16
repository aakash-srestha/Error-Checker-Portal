"""
collector/jumphost_provider.py
==============================

Abstract, swappable access layer between the application and Juniper devices.

Why this module exists
----------------------
Today a user reaches devices by SSHing through their own jumphost, e.g.::

    ssh aakash.shrestha1@jumphost.wlink.com.np -p 3128

Later this will be replaced by an OAuth-based access service. To make that
swap painless, the rest of the codebase depends ONLY on the three public
names defined here:

    * Credentials        - what the user supplies (never logged)
    * DeviceSession      - "run a command on a device, give me text back"
    * JumphostProvider   - "give me a DeviceSession for device X"
    * get_provider()     - factory that selects the implementation by config

Nothing outside `collector/providers/` may import paramiko, touch sockets,
or know how the jumphost works. When OAuth arrives, add
`providers/oauth_jumphost.py`, set JUMPHOST_PROVIDER=oauth, done.

Credential rules
----------------
* Passwords are held only in memory for the duration of one request.
* `Credentials.__repr__` masks secrets so an accidental `log.info(creds)`
  or a traceback cannot leak them.
* Supported sources: password from the portal form, a private key file,
  or a running SSH agent.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Exceptions - callers catch these instead of paramiko/socket errors, so the
# provider implementation can change without touching error handling.
# ---------------------------------------------------------------------------
class JumphostError(Exception):
    """Base class for every access-layer failure."""


class JumphostAuthError(JumphostError):
    """Authentication to the jumphost or the device was rejected."""


class JumphostConnectionError(JumphostError):
    """Network-level failure: DNS, timeout, refused, tunnel denied."""


class DeviceCommandError(JumphostError):
    """The device was reached but a command failed or timed out."""


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
@dataclass
class Credentials:
    """
    User-supplied identity for one hop (jumphost or device).

    Use case:
        Built by the portal view from the submitted form (or from config for
        key/agent auth) and handed to a provider. It is never persisted.

    Attributes:
        username:  Login name (e.g. "aakash.shrestha1").
        password:  Optional; only kept in memory. Excluded from repr.
        key_file:  Optional path to a private key (OpenSSH format).
        key_passphrase: Optional passphrase for `key_file`. Excluded from repr.
        use_agent: If True, allow keys from a running ssh-agent / Pageant.
    """

    username: str
    password: Optional[str] = field(default=None, repr=False)
    key_file: Optional[str] = None
    key_passphrase: Optional[str] = field(default=None, repr=False)
    use_agent: bool = True

    def __repr__(self) -> str:  # pragma: no cover - trivial
        # Explicit override so secrets can never appear in logs/tracebacks.
        return (
            f"Credentials(username={self.username!r}, "
            f"password={'***' if self.password else None}, "
            f"key_file={self.key_file!r}, use_agent={self.use_agent})"
        )

    def wipe(self) -> None:
        """
        Drop secret references once the request is done.

        Python cannot guarantee memory zeroing, but removing references
        shortens the window in which secrets live in the process.
        """
        self.password = None
        self.key_passphrase = None


# ---------------------------------------------------------------------------
# DeviceSession - the only object the Juniper client talks to
# ---------------------------------------------------------------------------
class DeviceSession(abc.ABC):
    """
    An open, authenticated session to ONE Juniper device.

    Use case:
        `juniper_client.py` calls `run("show interfaces descriptions | display json")`
        and receives raw text. It does not know whether that went over a
        paramiko tunnel, an OAuth broker's REST API, or a test fixture.

    Supports the context-manager protocol so callers always clean up::

        with provider.open_device_session(...) as session:
            output = session.run("show version | display json")
    """

    #: Device name/host this session is bound to (for logging/records).
    device: str

    @abc.abstractmethod
    def run(self, command: str, timeout: Optional[int] = None) -> str:
        """
        Execute one read-only CLI command and return its stdout as text.

        Raises:
            DeviceCommandError: on timeout or non-empty stderr.
        """

    @abc.abstractmethod
    def close(self) -> None:
        """Release the device connection and any tunnel beneath it."""

    def __enter__(self) -> "DeviceSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


# ---------------------------------------------------------------------------
# JumphostProvider - creates DeviceSessions
# ---------------------------------------------------------------------------
class JumphostProvider(abc.ABC):
    """
    Strategy interface for "how do we reach a device".

    Implementations:
        providers.ssh_jumphost.SSHJumphostProvider   (current)
        providers.oauth_jumphost.OAuthJumphostProvider (future placeholder)
    """

    #: Short identifier matched against config JUMPHOST_PROVIDER.
    name: str = "abstract"

    @abc.abstractmethod
    def open_device_session(
        self,
        device: str,
        jumphost_creds: Credentials,
        device_creds: Optional[Credentials] = None,
    ) -> DeviceSession:
        """
        Authenticate (via the jumphost or broker) and return a live session.

        Args:
            device:         Device hostname or IP as entered in the portal.
            jumphost_creds: Identity used on the jumphost / access service.
            device_creds:   Identity used on the device. If None, the
                            jumphost credentials are reused (common when
                            both use the same TACACS/RADIUS account).
        """


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def get_provider(config: dict) -> JumphostProvider:
    """
    Return the provider configured by `JUMPHOST_PROVIDER`.

    Use case:
        Called by collector/service.py with `current_app.config`. Imports are
        done lazily inside the function so that, e.g., paramiko is not even
        required once the OAuth provider is in use.

    Raises:
        ValueError: unknown provider name.
    """
    name = (config.get("JUMPHOST_PROVIDER") or "ssh").lower()

    if name == "ssh":
        from collector.providers.ssh_jumphost import SSHJumphostProvider
        return SSHJumphostProvider.from_config(config)

    if name == "oauth":
        from collector.providers.oauth_jumphost import OAuthJumphostProvider
        return OAuthJumphostProvider.from_config(config)

    raise ValueError(f"Unknown JUMPHOST_PROVIDER: {name!r}")
