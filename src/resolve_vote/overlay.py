"""Loopback-only live voting overlay and macOS floating-window launcher."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Lock, Thread
import time
from typing import Any, Mapping

from .voting import VotingEvent


DEFAULT_CLIENT_REGISTRY_PATH = (
    Path.home()
    / "Library"
    / "Application Support"
    / "ResolveVote"
    / "overlay-clients.json"
)
_CLIENT_SLOT_BLOCK_SIZE = 40


_OVERLAY_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ResolveVote</title>
<style>
:root { color-scheme: dark; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
* { box-sizing: border-box; user-select: none; -webkit-user-select: none; }
html, body { margin: 0; min-height: 100%; background: transparent; }
body { padding: 7px; }
.card {
  min-height: 142px; padding: 11px 13px 10px; border-radius: 13px;
  background: rgba(17, 19, 23, .94); color: #f5f6f8;
  border: 1px solid rgba(255,255,255,.14);
  overflow: hidden;
}
.top { display: flex; justify-content: space-between; gap: 12px; align-items: baseline; }
.state { font-size: 11px; font-weight: 750; letter-spacing: .09em; text-transform: uppercase; color: #a9b0bc; }
.count { font-size: 12px; color: #c4c9d1; white-space: nowrap; }
.clip { margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-size: 12px; color: #d6d9df; }
.rating-row { display: flex; align-items: center; justify-content: space-between; gap: 9px; margin-top: 6px; }
.stars { position: relative; display: inline-block; font-size: 28px; line-height: 1; letter-spacing: 1px; }
.stars-base { color: #4a4f58; }
.stars-fill { position: absolute; inset: 0 auto 0 0; width: 0%; overflow: hidden; color: #ffca3a; white-space: nowrap; transition: width .18s ease; }
.rounded { font-size: 24px; font-weight: 780; white-space: nowrap; color: #fff; }
.metrics { margin-top: 6px; display: flex; gap: 10px; font-variant-numeric: tabular-nums; color: #b9bec8; font-size: 11px; }
.metrics strong { color: #f1f2f4; font-weight: 650; }
.clients { margin-top: 8px; min-height: 13px; display: grid; grid-template-columns: repeat(20, minmax(0, 1fr)); grid-auto-rows: 13px; column-gap: 2px; row-gap: 2px; overflow: hidden; }
.clients:empty { display: none; }
.client-mark { position: relative; display: grid; place-items: center; width: 100%; height: 13px; }
.client-dot { width: 9px; height: 9px; border: 0; border-radius: 50%; background: hsl(var(--hue) 16% 66% / .52); }
.client-dot.voted { background: hsl(var(--hue) 88% 59%); }
.client-dot.unused { border: 1px solid rgba(184, 189, 198, .26); background: transparent; }
.client-ring { position: absolute; width: 13px; height: 13px; border: 1px solid hsl(var(--hue) 88% 59%); border-radius: 50%; animation: client-ring-fade 1s linear both; }
@keyframes client-ring-fade {
  from { opacity: 1; border-color: hsl(var(--hue) 88% 59%); }
  to { opacity: 0; border-color: #92969d; }
}
.waiting .stars-fill { width: 0 !important; }
.waiting .rounded { color: #858b95; }
.closing .state { color: #ffca3a; }
.finalized .state { color: #72d6a0; }
.error .state { color: #ff7474; }
</style>
</head>
<body>
<main id="card" class="card waiting">
  <div class="top"><div id="state" class="state">Starting</div><div id="count" class="count">0 votes</div></div>
  <div id="clip" class="clip">Waiting for Resolve…</div>
  <div class="rating-row">
    <div class="stars" aria-label="current mean rating"><span class="stars-base">★★★★★</span><span id="fill" class="stars-fill">★★★★★</span></div>
    <div id="rounded" class="rounded">—</div>
  </div>
  <div class="metrics"><span>mean <strong id="mean">—</strong></span><span>σ <strong id="stddev">—</strong></span><span>submitted <strong id="submitted">—</strong></span></div>
  <div id="clients" class="clients" role="list" aria-label="Known voting clients"></div>
</main>
<script>
const el = id => document.getElementById(id);
const freshRingSeconds = 1;
const reservedClientSlots = 40;
function number(value, digits=2) { return value == null ? '—' : Number(value).toFixed(digits); }
function renderClients(clients) {
  const container = el('clients');
  const entries = Array.isArray(clients) ? clients : [];
  container.replaceChildren();
  const now = Date.now() / 1000;
  const bySlot = new Map();
  let highestSlot = -1;
  for (const client of entries) {
    const slot = Number(client.slot);
    if (!Number.isInteger(slot) || slot < 0 || bySlot.has(slot)) continue;
    bySlot.set(slot, client);
    highestSlot = Math.max(highestSlot, slot);
  }
  const visibleSlots = Math.max(reservedClientSlots, highestSlot + 1);
  for (let index = 0; index < visibleSlots; index += 1) {
    const client = bySlot.get(index);
    const mark = document.createElement('span');
    mark.className = 'client-mark';
    if (!client) {
      mark.setAttribute('aria-hidden', 'true');
      const dot = document.createElement('span');
      dot.className = 'client-dot unused';
      mark.appendChild(dot);
      container.appendChild(mark);
      continue;
    }
    mark.setAttribute('role', 'listitem');
    mark.style.setProperty('--hue', Number(client.hue || 0));
    const rating = client.rating == null ? null : Number(client.rating);
    const label = client.label || 'Voting client';
    const detail = rating == null ? 'has not voted' : `voted ${rating} stars`;
    mark.title = `${label}: ${detail}`;
    mark.setAttribute('aria-label', mark.title);

    const dot = document.createElement('span');
    dot.className = `client-dot${rating == null ? '' : ' voted'}`;
    mark.appendChild(dot);

    if (client.fresh_vote_at != null) {
      const age = Math.max(0, now - Number(client.fresh_vote_at));
      if (age < freshRingSeconds) {
        const ring = document.createElement('span');
        ring.className = 'client-ring';
        // The DOM is refreshed every 250 ms. Starting the animation at its
        // timestamp-derived position prevents refreshes from restarting it.
        ring.style.animationDelay = `-${age}s`;
        mark.appendChild(ring);
      }
    }
    container.appendChild(mark);
  }
}
function render(s) {
  const phase = s.phase || 'waiting';
  el('card').className = 'card ' + phase;
  el('state').textContent = phase === 'open' ? 'Voting open' : phase;
  el('count').textContent = `${s.vote_count || 0} ${(s.vote_count === 1) ? 'vote' : 'votes'}`;
  el('clip').textContent = s.clip_name || s.message || 'Waiting for Resolve…';
  const mean = s.mean == null ? null : Number(s.mean);
  el('fill').style.width = mean == null ? '0%' : `${Math.max(0, Math.min(100, mean / 5 * 100))}%`;
  el('rounded').textContent = s.rounded_rating == null ? '—' : `${s.rounded_rating}★`;
  el('mean').textContent = number(mean);
  el('stddev').textContent = number(s.stddev);
  el('submitted').textContent = s.rounded_rating == null ? '—' : `${s.rounded_rating}★`;
  renderClients(s.clients);
}
async function refresh() {
  try {
    const response = await fetch('/status.json', {cache: 'no-store'});
    if (!response.ok) throw new Error('status');
    render(await response.json());
  } catch (_) {
    render({phase: 'error', message: 'Overlay connection lost'});
  }
}
refresh(); setInterval(refresh, 250);
</script>
</body>
</html>
"""


class OverlayError(RuntimeError):
    code = "overlay_unavailable"


class _ClientSlotRegistry:
    """Persist an opaque identity-hash to visual-slot assignment."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._slots: dict[str, int] = {}
        if path is not None and path.exists():
            self._load()

    def assignment(self, peer_id: str) -> tuple[str, int, float]:
        normalized_peer_id = peer_id.strip().casefold()
        digest = hashlib.sha256(normalized_peer_id.encode("utf-8")).digest()
        identity_hash = digest.hex()
        slot = self._slots.get(identity_hash)
        if slot is None:
            slot = self._next_slot(digest)
            self._slots[identity_hash] = slot
            self._save()
        hue = int.from_bytes(digest[:8], "big") / float(1 << 64) * 360.0
        return identity_hash, slot, round(hue, 3)

    def _next_slot(self, digest: bytes) -> int:
        used = set(self._slots.values())
        preferred = int.from_bytes(digest[8:16], "big") % _CLIENT_SLOT_BLOCK_SIZE
        block = 0
        while True:
            start = block * _CLIENT_SLOT_BLOCK_SIZE
            for offset in range(_CLIENT_SLOT_BLOCK_SIZE):
                candidate = start + (preferred + offset) % _CLIENT_SLOT_BLOCK_SIZE
                if candidate not in used:
                    return candidate
            block += 1

    def _load(self) -> None:
        assert self.path is not None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            slots = payload.get("slots") if isinstance(payload, dict) else None
            if (
                not isinstance(payload, dict)
                or payload.get("version") != 1
                or not isinstance(slots, dict)
            ):
                raise ValueError("unsupported registry format")
            loaded: dict[str, int] = {}
            for identity_hash, raw_slot in slots.items():
                if (
                    not isinstance(identity_hash, str)
                    or len(identity_hash) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in identity_hash
                    )
                    or not isinstance(raw_slot, int)
                    or isinstance(raw_slot, bool)
                    or raw_slot < 0
                ):
                    raise ValueError("invalid registry entry")
                loaded[identity_hash] = raw_slot
            if len(set(loaded.values())) != len(loaded):
                raise ValueError("duplicate registry slot")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise OverlayError(
                f"Could not read the overlay client registry {self.path}: {exc}. "
                "Run 'resolve-vote clear-overlay-clients' to reset it."
            ) from exc
        self._slots = loaded

    def _save(self) -> None:
        if self.path is None:
            return
        parent = self.path.parent
        temporary: Path | None = None
        try:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(parent, 0o700)
            descriptor, raw_temporary = tempfile.mkstemp(
                prefix=".overlay-clients-",
                suffix=".tmp",
                dir=parent,
            )
            temporary = Path(raw_temporary)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(
                    {"version": 1, "slots": self._slots},
                    handle,
                    ensure_ascii=True,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            temporary = None
            os.chmod(self.path, 0o600)
        except OSError as exc:
            raise OverlayError(
                f"Could not persist the overlay client registry {self.path}: {exc}"
            ) from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass


def clear_client_registry(path: Path = DEFAULT_CLIENT_REGISTRY_PATH) -> bool:
    """Remove persisted overlay client slots, returning whether a file existed."""

    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


class OverlayStatus:
    """Thread-safe projection of coordinator events for the HTTP handler."""

    def __init__(self, *, client_registry_path: Path | None = None) -> None:
        self._lock = Lock()
        self._client_registry = _ClientSlotRegistry(client_registry_path)
        self._clients: dict[str, dict[str, Any]] = {}
        self._client_poll_code: str | None = None
        self._value: dict[str, Any] = {
            "phase": "waiting",
            "message": "Waiting for Resolve…",
            "clip_name": None,
            "poll_code": None,
            "vote_count": 0,
            "mean": None,
            "stddev": None,
            "rounded_rating": None,
            "clients": [],
            "updated_at": time.time(),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            snapshot = dict(self._value)
            snapshot["clients"] = [
                dict(client) for client in self._value.get("clients", [])
            ]
            return snapshot

    def emit(self, event: VotingEvent) -> None:
        fields = event.fields
        now = time.time()
        with self._lock:
            if event.name == "waiting":
                self._value.update(
                    phase="waiting",
                    message=_waiting_message(fields.get("reason")),
                    clip_name=None,
                    poll_code=None,
                    vote_count=0,
                    mean=None,
                    stddev=None,
                    rounded_rating=None,
                )
                self._reset_client_round()
            elif event.name == "round_snapshot":
                code = str(fields.get("code") or "")
                self._value.update(
                    phase=str(fields.get("phase") or "open"),
                    message=None,
                    clip_name=str(fields.get("clip_name") or ""),
                    poll_code=code,
                    vote_count=int(fields.get("vote_count") or 0),
                    mean=_optional_float(fields.get("mean")),
                    stddev=_optional_float(fields.get("stddev")),
                    rounded_rating=_optional_int(fields.get("rounded_mean")),
                )
                self._apply_client_snapshot(fields.get("clients"), code, now)
            elif event.name == "round_closing":
                self._value["phase"] = "closing"
            elif event.name == "round_finalized":
                self._value.update(
                    phase="finalized",
                    vote_count=int(fields.get("vote_count") or 0),
                    mean=_optional_float(fields.get("mean")),
                    stddev=_optional_float(fields.get("stddev")),
                    rounded_rating=_optional_int(fields.get("rounded_mean")),
                )
            elif event.name in {"participant_known", "client_registered"}:
                self._apply_participant_event(fields, now)
            elif event.name == "vote_recorded":
                self._apply_fresh_vote(fields, now)
            elif event.name == "host_failed":
                self._value.update(
                    phase="error",
                    message=str(fields.get("detail") or "Voting host stopped"),
                )
            else:
                return
            self._publish_clients()
            self._value["updated_at"] = now

    def _apply_client_snapshot(
        self,
        raw_clients: object,
        code: str,
        now: float,
    ) -> None:
        self._ensure_client_round(code)
        if not isinstance(raw_clients, (list, tuple)):
            return
        for raw_client in raw_clients:
            if not isinstance(raw_client, Mapping):
                continue
            peer_id = str(raw_client.get("peer_id") or "")
            if not peer_id:
                continue
            client = self._upsert_client(peer_id, raw_client.get("nickname"))
            rating = _client_rating(raw_client.get("rating"))
            revision = max(0, int(raw_client.get("vote_revision") or 0))
            if revision > int(client.get("vote_revision") or 0):
                client["fresh_vote_at"] = now
            client["vote_revision"] = revision
            client["rating"] = rating
            if revision == 0:
                client["fresh_vote_at"] = None

    def _apply_participant_event(
        self,
        fields: Mapping[str, object],
        now: float,
    ) -> None:
        peer_id = str(fields.get("peer_id") or "")
        if not peer_id:
            return
        client = self._upsert_client(peer_id, fields.get("nickname"))
        code = str(fields.get("code") or "")
        if code:
            self._ensure_client_round(code)
            rating = _client_rating(fields.get("rating"))
            revision = max(0, int(fields.get("vote_revision") or 0))
            if revision > int(client.get("vote_revision") or 0):
                client["fresh_vote_at"] = now
            client["vote_revision"] = revision
            client["rating"] = rating

    def _apply_fresh_vote(
        self,
        fields: Mapping[str, object],
        now: float,
    ) -> None:
        peer_id = str(fields.get("peer_id") or "")
        if not peer_id:
            return
        code = str(fields.get("code") or "")
        if code:
            self._ensure_client_round(code)
        client = self._upsert_client(peer_id, fields.get("nickname"))
        client["rating"] = _client_rating(fields.get("rating"))
        client["vote_revision"] = max(
            int(client.get("vote_revision") or 0),
            int(fields.get("revision") or 0),
        )
        client["fresh_vote_at"] = now

    def _ensure_client_round(self, code: str) -> None:
        if code == self._client_poll_code:
            return
        self._client_poll_code = code
        for client in self._clients.values():
            client.update(rating=None, vote_revision=0, fresh_vote_at=None)

    def _reset_client_round(self) -> None:
        self._client_poll_code = None
        for client in self._clients.values():
            client.update(rating=None, vote_revision=0, fresh_vote_at=None)

    def _upsert_client(self, peer_id: str, raw_nickname: object) -> dict[str, Any]:
        client = self._clients.get(peer_id)
        if client is None:
            identity_hash, slot, hue = self._client_registry.assignment(peer_id)
            client = {
                "key": f"client-{identity_hash[:12]}",
                "slot": slot,
                "label": _client_label(raw_nickname, peer_id),
                "hue": hue,
                "rating": None,
                "vote_revision": 0,
                "fresh_vote_at": None,
            }
            self._clients[peer_id] = client
        elif raw_nickname:
            client["label"] = _client_label(raw_nickname, peer_id)
        return client

    def _publish_clients(self) -> None:
        self._value["clients"] = [
            {
                "key": client["key"],
                "slot": client["slot"],
                "label": client["label"],
                "hue": client["hue"],
                "rating": client["rating"],
                "fresh_vote_at": client["fresh_vote_at"],
            }
            for client in sorted(
                self._clients.values(),
                key=lambda value: int(value["slot"]),
            )
        ]


class _OverlayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], status: OverlayStatus) -> None:
        self.status = status
        super().__init__(address, _OverlayHandler)


class _OverlayHandler(BaseHTTPRequestHandler):
    server: _OverlayHTTPServer

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        path = self.path.partition("?")[0]
        if path in {"/", "/index.html"}:
            self._send(200, "text/html; charset=utf-8", _OVERLAY_HTML.encode())
        elif path == "/status.json":
            body = json.dumps(
                self.server.status.snapshot(),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
            self._send(200, "application/json; charset=utf-8", body)
        else:
            self._send(404, "text/plain; charset=utf-8", b"Not found\n")

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class OverlayServer:
    """Own the localhost endpoint and optional native macOS panel process."""

    def __init__(
        self,
        port: int,
        *,
        open_window: bool = True,
        client_registry_path: Path | None = None,
    ) -> None:
        self.port = port
        self.open_window = open_window
        self.status = OverlayStatus(client_registry_path=client_registry_path)
        self._server: _OverlayHTTPServer | None = None
        self._thread: Thread | None = None
        self._panel: subprocess.Popen[bytes] | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        try:
            server = _OverlayHTTPServer(("127.0.0.1", self.port), self.status)
        except OSError as exc:
            raise OverlayError(f"Could not start overlay at {self.url}: {exc}") from exc
        self._server = server
        self.port = int(server.server_port)
        self._thread = Thread(
            target=server.serve_forever,
            name="resolve-vote-overlay-http",
            daemon=True,
        )
        self._thread.start()
        if self.open_window:
            try:
                self._launch_window()
            except Exception:
                self.close()
                raise

    def emit(self, event: VotingEvent) -> None:
        self.status.emit(event)

    def close(self) -> None:
        panel, self._panel = self._panel, None
        if panel is not None and panel.poll() is None:
            panel.terminate()
            try:
                panel.wait(timeout=2)
            except subprocess.TimeoutExpired:
                panel.kill()
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2)

    def _launch_window(self) -> None:
        if sys.platform != "darwin":
            raise OverlayError(
                "The always-on-top overlay window currently supports macOS only; "
                "use --overlay-no-window for the portable localhost page."
            )
        helper = Path(__file__).with_name("overlay_panel.swift")
        if not helper.is_file():
            raise OverlayError(f"Overlay window helper is missing: {helper}")
        try:
            self._panel = subprocess.Popen(
                ["/usr/bin/swift", str(helper), self.url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise OverlayError(f"Could not launch the macOS overlay window: {exc}") from exc


def _optional_float(value: object) -> float | None:
    return None if value is None else float(value)


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)


def _client_rating(value: object) -> int | None:
    if value is None:
        return None
    rating = int(value)
    return rating if 1 <= rating <= 5 else None


def _client_label(raw_nickname: object, peer_id: str) -> str:
    nickname = " ".join(str(raw_nickname or "").split())
    if nickname:
        return nickname[:48]
    suffix = "".join(character for character in peer_id if character.isalnum())[-4:]
    return f"Client {suffix.upper() or '?'}"


def _waiting_message(reason: object) -> str:
    labels: Mapping[str, str] = {
        "no_project": "Waiting for an open Resolve project…",
        "no_selection": "Select one Media Pool clip…",
        "multiple_selection": "Select exactly one Media Pool clip…",
    }
    return labels.get(str(reason), "Waiting for Resolve…")


__all__ = [
    "DEFAULT_CLIENT_REGISTRY_PATH",
    "OverlayError",
    "OverlayServer",
    "OverlayStatus",
    "clear_client_registry",
]
