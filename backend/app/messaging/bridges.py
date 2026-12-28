"""Each family's WhatsApp number, run by Jarvis as a linked-device bridge (ADR 0008).

* One bridge per family: its own Node.js process (bridge/whatsapp), local port, shared
  secret (sealed to the tenant) and linked-device session (bridge/whatsapp/auth/<tenant>).
  A message arriving on a family's bridge can only ever concern that family.
* Jarvis starts every enabled bridge with the API, restarts one that stops, and reports
  its state (waiting for the QR code to be scanned, connected, ...) to the Connections page.
* `Channels` is how the rest of Jarvis finds a family's channel. There's no server-wide
  WhatsApp number.

Processes are supervised with threads rather than asyncio, so this works whichever event
loop the server runs on (Windows' selector loop can't start subprocesses).
"""

import base64
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator, MutableMapping
from dataclasses import dataclass
from pathlib import Path

import httpx
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.database.session import transaction
from app.integrations.secrets import SecretBox, SecretMismatchError
from app.messaging.base import Capabilities, MessagingChannel, ProactiveCost, SendResult
from app.messaging.whatsapp import MAX_TEXT, bridge_headers, digits

logger = structlog.get_logger(__name__)

RESTART_DELAYS = (3, 10, 30, 60)  # seconds; then every minute
# Tests replace this with an httpx.MockTransport (sending to a bridge).
transport_override: httpx.AsyncBaseTransport | None = None
STATUS_PREFIX = "JARVIS-STATUS "


class BridgeChannel:
    """Sends through one family's bridge."""

    name = "whatsapp"
    capabilities = Capabilities(proactive=ProactiveCost.FREE, voice=True, media=True, groups=True)

    def __init__(
        self, bridge_id: uuid.UUID, tenant_id: uuid.UUID, number: str, port: int, secret: str
    ) -> None:
        self.bridge_id, self.tenant_id, self.number = bridge_id, tenant_id, number
        self.url = f"http://127.0.0.1:{port}"
        self.secret = secret

    async def send_text(self, address: str, text: str) -> SendResult:
        return await self._send({"to": digits(address), "text": text[:MAX_TEXT]})

    async def send_to_group(self, group: str, text: str) -> SendResult:
        """A reply in a group Jarvis is in (always free on a linked device)."""
        return await self._send({"group": group, "text": text[:MAX_TEXT]})

    async def send_image_to_group(self, group: str, png: bytes, caption: str) -> SendResult:
        """A picture (PNG) in a group Jarvis is in, e.g. the family's week."""
        return await self._send(
            {"group": group, "image": base64.b64encode(png).decode(), "text": caption[:1024]}
        )

    async def _send(self, message: dict[str, str]) -> SendResult:
        body = json.dumps(message).encode()
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=transport_override) as client:
                response = await client.post(
                    f"{self.url}/send", content=body, headers=bridge_headers(self.secret, body)
                )
        except httpx.HTTPError:
            return SendResult(False, error="this family's WhatsApp isn't running")
        if response.status_code >= 400:
            return SendResult(False, error=f"WhatsApp refused it ({response.status_code})")
        return SendResult(True, provider_message_id=str(response.json().get("id") or "") or None)


@dataclass(frozen=True, slots=True)
class Launch:
    argv: list[str]
    cwd: str
    env: dict[str, str]


CommandFactory = Callable[["BridgeProcess"], Launch]


def node_launch(process: "BridgeProcess") -> Launch:
    node = shutil.which("node") or "node"
    env = {
        **os.environ,
        "WHATSAPP_BRIDGE_SECRET": process.channel.secret,
        "JARVIS_API_URL": process.api_url,
        "BRIDGE_PORT": str(process.port),
        "BRIDGE_ID": str(process.channel.bridge_id),
        "AUTH_DIR": str(process.auth_dir),
        "JARVIS_MANAGED": "1",
    }
    return Launch([node, "index.mjs"], str(process.bridge_dir), env)


class BridgeProcess:
    """One family's bridge: started, watched, restarted, stopped."""

    def __init__(
        self,
        channel: BridgeChannel,
        *,
        bridge_dir: Path,
        api_url: str,
        launch: CommandFactory,
    ) -> None:
        self.channel = channel
        self.port = int(channel.url.rsplit(":", 1)[1])
        self.bridge_dir = bridge_dir
        self.auth_dir = bridge_dir / "auth" / str(channel.tenant_id)
        self.api_url = api_url
        self._launch = launch
        self.state = "stopped"  # starting | waiting_for_scan | connected | reconnecting
        self.qr: str | None = None  # | logged_out | error | stopped
        self.error: str | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        problem = self._missing()
        if problem:
            self.state, self.error = "error", problem
            return
        self._stop.clear()
        self.state, self.error, self.qr = "starting", None, None
        self._thread = threading.Thread(
            target=self._supervise, name=f"whatsapp-{self.channel.tenant_id}", daemon=True
        )
        self._thread.start()

    def _missing(self) -> str | None:
        if self._launch is not node_launch:
            return None
        if shutil.which("node") is None:
            return "Node.js isn't installed on this computer (nodejs.org, version 20 or later)."
        if not (self.bridge_dir / "node_modules").is_dir():
            return f"The WhatsApp bridge isn't installed: run `npm ci` in {self.bridge_dir}."
        return None

    def _supervise(self) -> None:
        failures = 0
        while not self._stop.is_set():
            started = time.monotonic()
            self._run_once()
            if self._stop.is_set() or self.state == "logged_out":
                break
            failures = 0 if time.monotonic() - started > 120 else failures + 1
            self.state = "reconnecting"
            delay = RESTART_DELAYS[min(failures, len(RESTART_DELAYS) - 1)]
            logger.warning("whatsapp_bridge_restarting", tenant_id=str(self.channel.tenant_id))
            if self._stop.wait(delay):
                break
        if self.state != "logged_out":
            self.state = "stopped"

    def _run_once(self) -> None:
        launch = self._launch(self)
        self.auth_dir.mkdir(parents=True, exist_ok=True)
        try:
            # The command is Jarvis's own (node index.mjs), never from input; no shell.
            self._proc = subprocess.Popen(  # noqa: S603
                launch.argv,
                cwd=launch.cwd,
                env=launch.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            self.state, self.error = "error", f"The WhatsApp bridge couldn't start: {exc}"
            self._stop.set()
            return
        if self._proc.stdout is None:  # pragma: no cover - stdout is always a pipe here
            return
        for line in self._proc.stdout:
            self._read(line.strip())
        self._proc.wait()

    def _read(self, line: str) -> None:
        if not line.startswith(STATUS_PREFIX):
            return  # the bridge's own log lines (never message content)
        try:
            event = json.loads(line.removeprefix(STATUS_PREFIX))
        except ValueError:
            return
        state = str(event.get("state", ""))
        if state == "waiting_for_scan":
            self.state, self.qr = state, str(event.get("qr") or "") or None
        elif state in ("connected", "reconnecting", "logged_out"):
            self.state, self.qr = state, None
            if state == "logged_out":
                self.error = "WhatsApp logged Jarvis out. Link the phone again."

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._thread:
            self._thread.join(timeout=10)
        if self.state != "logged_out":
            self.state = "stopped"
        self.qr = None

    def forget_link(self) -> None:
        """Delete the linked-device session, so the next start shows a new QR code."""
        shutil.rmtree(self.auth_dir, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class BridgeRow:
    id: uuid.UUID
    tenant_id: uuid.UUID
    number: str
    enabled: bool
    port: int
    secret_ciphertext: bytes


def open_secret(box: SecretBox, row: BridgeRow) -> str | None:
    try:
        return str(box.open(row.tenant_id, row.id, row.secret_ciphertext)["secret"])
    except (SecretMismatchError, KeyError):
        return None


async def list_rows(engine: AsyncEngine) -> list[BridgeRow]:
    """Every family's bridge (through a SECURITY DEFINER function: Jarvis runs them all)."""
    async with transaction(engine) as session:
        rows = await session.execute(
            text(
                "SELECT id, tenant_id, number, enabled, port, secret_ciphertext"
                " FROM whatsapp_bridge_list()"
            )
        )
        return [
            BridgeRow(r.id, r.tenant_id, r.number, r.enabled, r.port, r.secret_ciphertext)
            for r in rows
        ]


class Bridges:
    """All families' bridges in this Jarvis process."""

    def __init__(
        self, settings: Settings, box: SecretBox, launch: CommandFactory = node_launch
    ) -> None:
        self._settings, self._box, self._launch = settings, box, launch
        self._by_tenant: dict[uuid.UUID, BridgeProcess] = {}

    @property
    def bridge_dir(self) -> Path:
        return Path(self._settings.whatsapp_bridge_dir).resolve()

    async def load(self, engine: AsyncEngine) -> None:
        for row in await list_rows(engine):
            if row.enabled:
                self.run(row)

    def run(self, row: BridgeRow) -> BridgeProcess | None:
        """Start (or restart, if its settings changed) one family's bridge."""
        secret = open_secret(self._box, row)
        if secret is None:
            logger.warning("whatsapp_bridge_secret_unreadable", tenant_id=str(row.tenant_id))
            return None
        current = self._by_tenant.get(row.tenant_id)
        if current is not None:
            same = (
                current.channel.bridge_id == row.id
                and current.port == row.port
                and current.channel.number == row.number
            )
            if same:
                current.start()
                return current
            current.stop()
        process = BridgeProcess(
            BridgeChannel(row.id, row.tenant_id, row.number, row.port, secret),
            bridge_dir=self.bridge_dir,
            api_url=self._settings.whatsapp_api_url,
            launch=self._launch,
        )
        self._by_tenant[row.tenant_id] = process
        if self._settings.run_whatsapp_bridges:
            process.start()
        return process

    def stop(self, tenant_id: uuid.UUID, *, forget: bool = False) -> None:
        process = self._by_tenant.pop(tenant_id, None)
        if process is not None:
            process.stop()
        if forget:
            self.forget(tenant_id)

    def forget(self, tenant_id: uuid.UUID) -> None:
        """Delete a family's linked-device session, whether or not its bridge is running."""
        shutil.rmtree(self.bridge_dir / "auth" / str(tenant_id), ignore_errors=True)

    def relink(self, tenant_id: uuid.UUID) -> None:
        process = self._by_tenant.get(tenant_id)
        if process is not None:
            process.stop()
            process.forget_link()
            process.state, process.error = "stopped", None
            process.start()

    def process(self, tenant_id: uuid.UUID) -> BridgeProcess | None:
        return self._by_tenant.get(tenant_id)

    def channel_for_tenant(self, tenant_id: uuid.UUID) -> BridgeChannel | None:
        process = self._by_tenant.get(tenant_id)
        return process.channel if process else None

    def by_bridge_id(self, bridge_id: uuid.UUID) -> BridgeChannel | None:
        return next(
            (p.channel for p in self._by_tenant.values() if p.channel.bridge_id == bridge_id),
            None,
        )

    def stop_all(self) -> None:
        for process in list(self._by_tenant.values()):
            process.stop()
        self._by_tenant.clear()


class Channels(MutableMapping[str, MessagingChannel]):
    """The channels a family can use. Each family's WhatsApp is its own bridge; channels
    set directly on this mapping (tests) apply to every family."""

    def __init__(
        self, bridges: Bridges | None, static: dict[str, MessagingChannel] | None = None
    ) -> None:
        self.bridges = bridges
        self._static: dict[str, MessagingChannel] = dict(static or {})

    def for_tenant(self, tenant_id: uuid.UUID) -> dict[str, MessagingChannel]:
        found = dict(self._static)
        channel = self.bridges.channel_for_tenant(tenant_id) if self.bridges else None
        if channel is not None:
            found["whatsapp"] = channel
        return found

    def by_bridge_id(self, bridge_id: uuid.UUID) -> BridgeChannel | None:
        return self.bridges.by_bridge_id(bridge_id) if self.bridges else None

    # The mapping itself holds the channels shared by all families (tests).
    def __getitem__(self, key: str) -> MessagingChannel:
        return self._static[key]

    def __setitem__(self, key: str, value: MessagingChannel) -> None:
        self._static[key] = value

    def __delitem__(self, key: str) -> None:
        del self._static[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._static)

    def __len__(self) -> int:
        return len(self._static)
