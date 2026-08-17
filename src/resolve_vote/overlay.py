"""Loopback-only live voting overlay and macOS floating-window launcher."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Lock, Thread
import time
from typing import Any, Mapping

from .voting import VotingEvent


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
</main>
<script>
const el = id => document.getElementById(id);
function number(value, digits=2) { return value == null ? '—' : Number(value).toFixed(digits); }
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


class OverlayStatus:
    """Thread-safe projection of coordinator events for the HTTP handler."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._value: dict[str, Any] = {
            "phase": "waiting",
            "message": "Waiting for Resolve…",
            "clip_name": None,
            "poll_code": None,
            "vote_count": 0,
            "mean": None,
            "stddev": None,
            "rounded_rating": None,
            "updated_at": time.time(),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._value)

    def emit(self, event: VotingEvent) -> None:
        fields = event.fields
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
            elif event.name == "round_snapshot":
                self._value.update(
                    phase=str(fields.get("phase") or "open"),
                    message=None,
                    clip_name=str(fields.get("clip_name") or ""),
                    poll_code=str(fields.get("code") or ""),
                    vote_count=int(fields.get("vote_count") or 0),
                    mean=_optional_float(fields.get("mean")),
                    stddev=_optional_float(fields.get("stddev")),
                    rounded_rating=_optional_int(fields.get("rounded_mean")),
                )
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
            elif event.name == "host_failed":
                self._value.update(
                    phase="error",
                    message=str(fields.get("detail") or "Voting host stopped"),
                )
            else:
                return
            self._value["updated_at"] = time.time()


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

    def __init__(self, port: int, *, open_window: bool = True) -> None:
        self.port = port
        self.open_window = open_window
        self.status = OverlayStatus()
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


def _waiting_message(reason: object) -> str:
    labels: Mapping[str, str] = {
        "no_project": "Waiting for an open Resolve project…",
        "no_selection": "Select one Media Pool clip…",
        "multiple_selection": "Select exactly one Media Pool clip…",
    }
    return labels.get(str(reason), "Waiting for Resolve…")


__all__ = ["OverlayError", "OverlayServer", "OverlayStatus"]
