"""On-demand loopback browser session for the research asset workbench."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from threading import BoundedSemaphore, Event
from time import monotonic

from task_protocol import TaskError

MAX_REQUEST = 2 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
IDLE_SECONDS = 20 * 60
SESSION_SECONDS = 2 * 60 * 60
SOCKET_SECONDS = 6
TOKEN_HEADER = "X-Research-Assets-Token"
STATIC = {
    "/": ("assets_workbench.html", "text/html; charset=utf-8"),
    "/assets_workbench.css": ("assets_workbench.css", "text/css; charset=utf-8"),
    "/assets_workbench.js": ("assets_workbench.js", "text/javascript; charset=utf-8"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def json_bytes(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def reject_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON property")
        result[key] = value
    return result


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 12
    timeout = 0.25

    def __init__(self, dispatch, initial, opening):
        root = Path(__file__).parent
        self.static = {route: (mime, (root / name).read_bytes()) for route, (name, mime) in STATIC.items()}
        self.session = {"initial": initial, "opening": opening}
        self.dispatch = dispatch
        self.capability = secrets.token_urlsafe(32)
        self.stopping = Event()
        self.slots = BoundedSemaphore(8)
        self.last_active = monotonic()
        self.deadline = self.last_active + SESSION_SECONDS
        super().__init__(("127.0.0.1", 0), WorkbenchHandler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(SOCKET_SECONDS)
        return client, address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # Request lines, headers, capability and operation payloads stay out of logs.
        pass

    def available(self):
        now = monotonic()
        return not self.stopping.is_set() and now < self.deadline and now - self.last_active < IDLE_SECONDS


class WorkbenchHandler(BaseHTTPRequestHandler):
    server_version = "ResearchWorkbench"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self._json(code, {"error": self.responses.get(code, ("Invalid request",))[0]})

    def _send(self, status, mime, body):
        self.close_connection = True
        self.send_response(status)
        for name, value in (
            ("Content-Type", mime),
            ("Content-Length", str(len(body))),
            ("Connection", "close"),
            ("Cache-Control", "no-store"),
            ("Content-Security-Policy", CSP),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            ("Cross-Origin-Opener-Policy", "same-origin"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "no-referrer"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
        ):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, value):
        self._send(status, "application/json; charset=utf-8", json_bytes(value))

    def _trusted(self, *, post):
        if self.headers.get_all("Host") != [self.server.host]:
            self._json(403, {"error": "Untrusted host"})
            return False
        origins = self.headers.get_all("Origin")
        if (post or origins is not None) and origins != [self.server.origin]:
            self._json(403, {"error": "Untrusted origin"})
            return False
        if post:
            tokens = self.headers.get_all(TOKEN_HEADER, [])
            if (len(tokens) != 1 or len(tokens[0]) != len(self.server.capability) or not tokens[0].isascii()
                    or not secrets.compare_digest(tokens[0], self.server.capability)):
                self._json(401, {"error": "Open the workbench from the authorized terminal."})
                return False
        if not self.server.available():
            self._json(410, {"error": "This workbench session has ended."})
            return False
        return True

    def do_GET(self):
        if not self._trusted(post=False):
            return
        asset = self.server.static.get(self.path)
        if asset is None:
            self._json(404, {"error": "Page unavailable"})
        else:
            self._send(200, *asset)

    def _read_json(self):
        lengths = self.headers.get_all("Content-Length", [])
        types = self.headers.get_all("Content-Type", [])
        if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 8
                or self.headers.get_all("Transfer-Encoding") or self.headers.get_all("Expect")):
            self._json(400, {"error": "One bounded Content-Length is required."})
            return
        if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
            self._json(415, {"error": "Use an application/json request."})
            return
        length = int(lengths[0])
        if length > MAX_REQUEST:
            self._json(413, {"error": "Research asset requests are limited to 2 MiB."})
            return
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("incomplete request")
            value = json.loads(raw.decode("utf-8"), parse_constant=reject_constant, object_pairs_hook=unique_object)
            if not isinstance(value, dict):
                raise ValueError("object required")
            return value
        except (ValueError, RecursionError):
            self._json(400, {"error": "A valid UTF-8 JSON object is required."})
        except TimeoutError:
            self._json(408, {"error": "Request timed out."})

    def do_POST(self):
        if not self._trusted(post=True):
            return
        if self.path not in {"/session", "/api", "/stop"}:
            self._json(404, {"error": "Endpoint unavailable"})
            return
        value = self._read_json()
        if value is None:
            return
        if not self.server.available():
            self._json(410, {"error": "This workbench session has ended."})
            return
        self.server.last_active = monotonic()
        if self.path == "/api":
            self._operation(value)
        elif value:
            self._json(400, {"error": "Send an empty JSON object."})
        elif self.path == "/session":
            self._json(200, {"result": self.server.session})
        else:
            try:
                self._json(200, {"result": {"stopped": True}})
            finally:
                self.server.stopping.set()

    def _operation(self, value):
        domain, operation = value.get("domain"), value.get("operation")
        data, key = value.get("data", {}), value.get("key")
        if (value.keys() - {"domain", "operation", "data", "key"} or domain not in ("common", "rpg", "rkg")
                or not isinstance(operation, str) or not 0 < len(operation) <= 64 or not isinstance(data, dict)
                or key is not None and (not isinstance(key, str) or not 0 < len(key) <= 100)):
            self._json(400, {"error": "Invalid research asset operation."})
            return
        try:
            result = self.server.dispatch(domain, operation, data, key)
            body = json_bytes({"result": result})
            if len(body) > MAX_RESPONSE:
                self._json(413, {"error": "Narrow the operation. The result exceeds 8 MiB."})
                return
        except TaskError as error:
            self._json(422, {"error": str(error)[:800]})
            return
        except Exception:
            self._json(500, {"error": "Research assets unavailable. Check the current record before retrying."})
            return
        self._send(200, "application/json; charset=utf-8", body)


def serve(dispatch, initial, opening):
    """Bind a single ephemeral session and publish its capability to the invoking process."""
    if initial not in ("rpg", "rkg") or not isinstance(opening, dict):
        raise ValueError("invalid workbench opening")
    with WorkbenchServer(dispatch, initial, opening) as server:
        print(json_bytes({"ready": True, "url": f"{server.origin}/#token={server.capability}"}).decode("ascii"), flush=True)
        try:
            while server.available():
                server.handle_request()
        except KeyboardInterrupt:
            server.stopping.set()
