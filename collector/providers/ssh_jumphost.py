"""
collector/providers/ssh_jumphost.py
===================================

Paramiko implementation of JumphostProvider.

Connection flow (equivalent to `ssh -J user@jumphost:3128 user@device`)::

    portal --SSH--> jumphost.wlink.com.np:3128
                       |
                       +-- "direct-tcpip" channel --> <device>:22
                                                         |
    portal --SSH (inside channel)------------------------+

The device SSH session runs INSIDE the jumphost channel, so the device sees
the connection coming from the jumphost and no shell is ever opened on the
jumphost itself.

Requirement: the jumphost must allow TCP forwarding (AllowTcpForwarding).
If it only offers a restricted interactive shell, a "shell mode" provider
would be needed instead - that would be another class in this package and
nothing else would change.

Security
--------
* Host keys: if SSH_KNOWN_HOSTS is configured, unknown hosts are REJECTED.
  Without it, a warning is logged (development only - set it in production).
* Passwords are never logged; exceptions are re-raised as the provider's own
  exception types with messages that contain no secrets.
"""

from __future__ import annotations

import logging
import re
import socket
import time
from typing import Optional

import paramiko

from collector.jumphost_provider import (
    Credentials,
    DeviceCommandError,
    DeviceSession,
    JumphostAuthError,
    JumphostConnectionError,
    JumphostProvider,
)

log = logging.getLogger(__name__)


def _build_client(known_hosts: str) -> paramiko.SSHClient:
    """
    Create an SSHClient with the correct host-key policy.

    Use case:
        Used for both hops so the policy is identical for jumphost and device.
    """
    client = paramiko.SSHClient()
    if known_hosts:
        client.load_host_keys(known_hosts)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    else:
        client.load_system_host_keys()
        # WarningPolicy accepts but logs - acceptable for dev, not prod.
        client.set_missing_host_key_policy(paramiko.WarningPolicy())
    return client


def _connect(
    client: paramiko.SSHClient,
    host: str,
    port: int,
    creds: Credentials,
    timeout: int,
    sock=None,
) -> None:
    """
    Authenticate `client` to host:port using whichever credential sources
    are present (key file, agent, password), translating errors.

    Args:
        sock: Optional pre-opened channel (used for the device hop through
              the jumphost tunnel).
    """
    try:
        client.connect(
            hostname=host,
            port=port,
            username=creds.username,
            password=creds.password or None,
            key_filename=creds.key_file or None,
            passphrase=creds.key_passphrase or None,
            allow_agent=creds.use_agent,
            look_for_keys=bool(creds.use_agent and not creds.password),
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            sock=sock,
        )
    except paramiko.AuthenticationException as exc:
        # Do not include `exc` text verbatim; keep message generic.
        raise JumphostAuthError(
            f"Authentication failed for {creds.username}@{host}:{port}"
        ) from exc
    except paramiko.BadHostKeyException as exc:
        raise JumphostConnectionError(
            f"Host key mismatch for {host} - possible MITM, refusing to connect"
        ) from exc
    except (paramiko.SSHException, socket.error, OSError) as exc:
        raise JumphostConnectionError(
            f"Could not connect to {host}:{port}: {type(exc).__name__}"
        ) from exc


# Matches a Junos operational or config prompt at the end of the buffer:
# e.g. "\naakash.shrestha1@jnpr-klpr-01_MX960> "
_JUNOS_PROMPT_RE = re.compile(r"(?:^|\n)[^\r\n]*@[^\r\n]+[>#]\s*$")


class SSHDeviceSession(DeviceSession):
    """
    Live session to one device, tunnelled through a jumphost.

    Uses ONE persistent interactive CLI shell (`invoke_shell`) for all commands
    in the session so Junos only logs in once (`UI_LOGIN_EVENT`) and logs out
    once (`UI_LOGOUT_EVENT`), instead of spawning a new `mgd` + TACACS auth
    process per interface.

    Owns both SSH clients so `close()` tears down the shell, device client,
    and jumphost client in reverse order.
    """

    def __init__(
        self,
        device: str,
        jump_client: paramiko.SSHClient,
        device_client: paramiko.SSHClient,
        command_timeout: int,
    ) -> None:
        self.device = device
        self._jump = jump_client
        self._dev = device_client
        self._timeout = command_timeout
        self._shell: Optional[paramiko.Channel] = None

    def _read_until_prompt(self, timeout: int) -> str:
        """Read from the persistent Junos shell until the CLI prompt returns."""
        assert self._shell is not None
        deadline = time.monotonic() + timeout
        chunks = []
        tail = ""
        while time.monotonic() < deadline:
            if self._shell.recv_ready():
                data = self._shell.recv(65536).decode("utf-8", errors="replace")
                if not data:
                    break
                chunks.append(data)
                tail = (tail + data)[-512:]
                if _JUNOS_PROMPT_RE.search(tail):
                    return "".join(chunks)
            elif self._shell.closed or self._shell.exit_status_ready():
                break
            else:
                time.sleep(0.02)

        if _JUNOS_PROMPT_RE.search(tail):
            return "".join(chunks)
        raise DeviceCommandError(
            f"Timeout after {timeout}s waiting for Junos prompt on {self.device}"
        )

    def _ensure_shell(self) -> paramiko.Channel:
        """Open the single CLI shell and disable Junos pagination once."""
        if self._shell is not None and not self._shell.closed:
            return self._shell

        try:
            self._shell = self._dev.invoke_shell(term="dumb", width=512, height=1000)
            self._shell.settimeout(self._timeout)
            self._read_until_prompt(self._timeout)
            for init_cmd in ("set cli screen-length 0", "set cli screen-width 0"):
                self._shell.sendall((init_cmd + "\n").encode("utf-8"))
                self._read_until_prompt(self._timeout)
        except paramiko.SSHException as exc:
            raise DeviceCommandError(
                f"Failed to open CLI shell on {self.device}: {exc}"
            ) from exc
        return self._shell

    def run(self, command: str, timeout: Optional[int] = None) -> str:
        """
        Execute a Junos CLI command on the persistent shell and return output.
        """
        t = timeout or self._timeout
        log.info("device=%s run=%r", self.device, command)
        shell = self._ensure_shell()
        try:
            # Drain any stray bytes before sending the next command.
            while shell.recv_ready():
                shell.recv(65536)
            shell.sendall((command + "\n").encode("utf-8"))
            out = self._read_until_prompt(t)
        except socket.timeout as exc:
            raise DeviceCommandError(
                f"Timeout after {t}s running {command!r} on {self.device}"
            ) from exc
        except paramiko.SSHException as exc:
            raise DeviceCommandError(
                f"SSH error running {command!r} on {self.device}"
            ) from exc

        # Strip the echoed command line (first line) before checking for "error:"
        lines = out.splitlines()
        body = "\n".join(lines[1:]) if lines and command in lines[0] else out
        if body.lstrip().startswith("error:"):
            raise DeviceCommandError(
                f"{self.device}: command {command!r} failed: {body[:300]}"
            )
        return out

    def close(self) -> None:
        """Exit CLI shell cleanly, then close device and jumphost clients."""
        if self._shell is not None:
            try:
                if not self._shell.closed:
                    self._shell.sendall(b"exit\n")
                self._shell.close()
            except Exception:  # noqa: BLE001
                pass
        for client in (self._dev, self._jump):
            try:
                client.close()
            except Exception:  # noqa: BLE001 - closing must never raise
                pass


class SSHJumphostProvider(JumphostProvider):
    """
    Opens device sessions by tunnelling through the user's own jumphost.

    Each portal request gets its own jumphost connection authenticated as
    the requesting user, so device access is attributable per user in the
    jumphost/TACACS logs.
    """

    name = "ssh"

    def __init__(
        self,
        jump_host: str,
        jump_port: int,
        device_port: int = 22,
        known_hosts: str = "",
        connect_timeout: int = 15,
        command_timeout: int = 60,
        default_key_file: str = "",
    ) -> None:
        self.jump_host = jump_host
        self.jump_port = jump_port
        self.device_port = device_port
        self.known_hosts = known_hosts
        self.connect_timeout = connect_timeout
        self.command_timeout = command_timeout
        self.default_key_file = default_key_file

    @classmethod
    def from_config(cls, config: dict) -> "SSHJumphostProvider":
        """Build the provider from Flask config (see config.py)."""
        return cls(
            jump_host=config["JUMPHOST_ADDR"],
            jump_port=int(config["JUMPHOST_PORT"]),
            device_port=int(config.get("JUNIPER_PORT", 22)),
            known_hosts=config.get("SSH_KNOWN_HOSTS", ""),
            connect_timeout=int(config.get("SSH_CONNECT_TIMEOUT", 15)),
            command_timeout=int(config.get("SSH_COMMAND_TIMEOUT", 60)),
            default_key_file=config.get("JUMPHOST_KEY_FILE", ""),
        )

    def open_device_session(
        self,
        device: str,
        jumphost_creds: Credentials,
        device_creds: Optional[Credentials] = None,
    ) -> DeviceSession:
        """
        1. SSH to the jumphost as the user.
        2. Open a direct-tcpip channel from the jumphost to device:22.
        3. SSH to the device over that channel.
        Any failure closes what was opened so far.
        """
        device_creds = device_creds or jumphost_creds
        if not jumphost_creds.key_file and self.default_key_file:
            jumphost_creds.key_file = self.default_key_file

        jump = _build_client(self.known_hosts)
        _connect(jump, self.jump_host, self.jump_port, jumphost_creds,
                 self.connect_timeout)
        log.info("jumphost connected user=%s host=%s",
                 jumphost_creds.username, self.jump_host)

        try:
            transport = jump.get_transport()
            if transport is None:
                raise JumphostConnectionError("Jumphost transport not available")
            transport.set_keepalive(30)
            channel = transport.open_channel(
                "direct-tcpip",
                dest_addr=(device, self.device_port),
                src_addr=("127.0.0.1", 0),
                timeout=self.connect_timeout,
            )
        except paramiko.ChannelException as exc:
            jump.close()
            raise JumphostConnectionError(
                f"Jumphost refused tunnel to {device}:{self.device_port}: {exc}. "
                f"If this says 'No address associated with hostname', the "
                f"jumphost cannot resolve '{device}' - use the exact device "
                f"hostname (e.g. jnpr-klpr-01) or its IP address."
            ) from exc
        except Exception:
            jump.close()
            raise

        dev = _build_client(self.known_hosts)
        try:
            _connect(dev, device, self.device_port, device_creds,
                     self.connect_timeout, sock=channel)
        except Exception:
            dev.close()
            jump.close()
            raise

        log.info("device connected device=%s via=%s", device, self.jump_host)
        return SSHDeviceSession(device, jump, dev, self.command_timeout)
