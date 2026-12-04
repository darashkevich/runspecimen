"""Loopback HTTP/CONNECT proxy that records outbound hosts.

The proxy does not decrypt HTTPS. It records the CONNECT target or absolute-form
HTTP Host and, when forwarding is enabled, tunnels bytes. Tests exercise the
ledger on loopback without requiring a successful remote dial.
"""

from __future__ import annotations

import json
import select
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


class LedgerIntegrityError(Exception):
    """Tripwire ledger is missing, unreadable, or malformed — fail closed."""


# Start marker written when the proxy begins listening. Distinguishes "proxy
# ran, no outbound contacts" from a truncated/zero-byte ledger.
LEDGER_START_EVENT = "ledger_start"


class OutboundLedger:
    """Append-only host ledger written as JSON lines."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def mark_started(self) -> None:
        """Write the ledger_start header so an empty file is never 'clean'."""
        entry = {"event": LEDGER_START_EVENT, "v": 1}
        line = json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def record(self, *, host: str, port: int, method: str) -> None:
        entry = {"host": host.lower(), "port": int(port), "method": method}
        line = json.dumps(entry, separators=(",", ":"), sort_keys=True) + "\n"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def read_hosts(self) -> list[dict[str, Any]]:
        """Return host contact entries, or raise ``LedgerIntegrityError``.

        A missing, unreadable, empty, or malformed ledger must not be treated
        as an empty contact set (that would yield a false-clean tripwire).
        A valid ledger always contains a ``ledger_start`` header written when
        the proxy starts; host lines may follow. Blank lines are allowed.
        """
        if not self.path.is_file():
            raise LedgerIntegrityError(f"tripwire ledger missing: {self.path}")
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise LedgerIntegrityError(
                f"tripwire ledger unreadable: {self.path}: {exc}"
            ) from exc
        except UnicodeError as exc:
            raise LedgerIntegrityError(
                f"tripwire ledger not valid UTF-8: {self.path}: {exc}"
            ) from exc
        if not text.strip():
            raise LedgerIntegrityError(
                f"tripwire ledger empty (no start record): {self.path}"
            )
        out: list[dict[str, Any]] = []
        saw_start = False
        for lineno, raw in enumerate(text.splitlines(), start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise LedgerIntegrityError(
                    f"tripwire ledger malformed at line {lineno}: {exc}"
                ) from exc
            if not isinstance(item, dict):
                raise LedgerIntegrityError(
                    f"tripwire ledger malformed at line {lineno}: "
                    "entry must be a JSON object"
                )
            if item.get("event") == LEDGER_START_EVENT:
                saw_start = True
                continue
            if not isinstance(item.get("host"), str):
                raise LedgerIntegrityError(
                    f"tripwire ledger malformed at line {lineno}: "
                    "entry must be an object with a string host"
                )
            out.append(item)
        if not saw_start:
            raise LedgerIntegrityError(
                f"tripwire ledger missing start record: {self.path}"
            )
        return out

    def unique_hosts(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for item in self.read_hosts():
            host = str(item["host"]).lower()
            if host not in seen:
                seen.add(host)
                ordered.append(host)
        return ordered


def parse_authority(value: str, *, default_port: int) -> tuple[str, int]:
    """Parse ``host`` or ``host:port`` from a CONNECT target or Host header."""
    text = value.strip()
    if not text:
        raise ValueError("empty authority")
    if text.startswith("["):
        # IPv6 literal: [addr]:port
        end = text.find("]")
        if end < 0:
            raise ValueError("invalid IPv6 authority")
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":"):
            return host.lower(), int(rest[1:])
        return host.lower(), default_port
    if ":" in text:
        host, _, port_s = text.rpartition(":")
        if host and port_s.isdigit():
            return host.lower(), int(port_s)
    return text.lower(), default_port


def _relay(left: socket.socket, right: socket.socket, *, idle_sec: float = 30.0) -> None:
    sockets = [left, right]
    try:
        while True:
            readable, _, errored = select.select(sockets, [], sockets, idle_sec)
            if errored or not readable:
                break
            for src in readable:
                dst = right if src is left else left
                try:
                    chunk = src.recv(65536)
                except OSError:
                    return
                if not chunk:
                    return
                try:
                    dst.sendall(chunk)
                except OSError:
                    return
    finally:
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


class _ProxyHandler(BaseHTTPRequestHandler):
    ledger: OutboundLedger
    forward: bool
    connect_timeout_sec: float

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def do_CONNECT(self) -> None:  # noqa: N802
        try:
            host, port = parse_authority(self.path, default_port=443)
        except ValueError:
            self.send_error(400, "bad CONNECT authority")
            return
        self.ledger.record(host=host, port=port, method="CONNECT")
        if not self.forward:
            self.send_response(502, "forward disabled")
            self.end_headers()
            return
        try:
            remote = socket.create_connection((host, port), timeout=self.connect_timeout_sec)
        except OSError:
            self.send_error(502, "upstream connect failed")
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        _relay(self.connection, remote)

    def do_GET(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_POST(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_PUT(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_HEAD(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_DELETE(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._proxy_http()

    def do_PATCH(self) -> None:  # noqa: N802
        self._proxy_http()

    def _proxy_http(self) -> None:
        target = self.path
        host_header = self.headers.get("Host", "")
        try:
            if target.startswith("http://") or target.startswith("https://"):
                parts = urlsplit(target)
                host = (parts.hostname or "").lower()
                if not host:
                    raise ValueError("missing host")
                port = parts.port or (443 if parts.scheme == "https" else 80)
            else:
                host, port = parse_authority(host_header, default_port=80)
        except ValueError:
            self.send_error(400, "bad absolute-form or Host")
            return
        self.ledger.record(host=host, port=port, method=self.command)
        if not self.forward:
            self.send_error(502, "forward disabled")
            return
        # Absolute-form forwarding is intentionally minimal; CONNECT covers HTTPS.
        self.send_error(501, "plain HTTP forward not implemented; use CONNECT")


class TripwireProxy:
    """Threading loopback proxy bound to 127.0.0.1."""

    def __init__(
        self,
        ledger_path: Path,
        *,
        forward: bool = True,
        connect_timeout_sec: float = 5.0,
    ) -> None:
        self.ledger = OutboundLedger(ledger_path)
        self.forward = forward
        self.connect_timeout_sec = connect_timeout_sec
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("proxy is not running")
        return int(self._httpd.server_address[1])

    @property
    def listen_host(self) -> str:
        return "127.0.0.1"

    def start(self) -> int:
        if self._httpd is not None:
            return self.port

        # Header first so a later empty/truncated file cannot look like
        # "proxy ran with zero contacts".
        self.ledger.mark_started()

        ledger = self.ledger
        forward = self.forward
        timeout = self.connect_timeout_sec

        class Handler(_ProxyHandler):
            pass

        Handler.ledger = ledger
        Handler.forward = forward
        Handler.connect_timeout_sec = timeout

        httpd = ThreadingHTTPServer((self.listen_host, 0), Handler)
        httpd.daemon_threads = True
        self._httpd = httpd
        thread = threading.Thread(
            target=httpd.serve_forever,
            name="runspecimen-tripwire-proxy",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return self.port

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

    def proxy_env(self) -> dict[str, str]:
        url = f"http://{self.listen_host}:{self.port}"
        return {
            "http_proxy": url,
            "https_proxy": url,
            "HTTP_PROXY": url,
            "HTTPS_PROXY": url,
            "ALL_PROXY": url,
            "all_proxy": url,
            "NO_PROXY": "",
            "no_proxy": "",
        }
