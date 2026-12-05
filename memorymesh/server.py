"""Live interactive local web server and static HTML exporter for MemoryMesh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import sync
from .curator import Curator, CuratorError
from .db import MemoryDB
from .demo import load_snh_demo
from .sensitive import SecretRefused


def open_in_browser(path: Path | str) -> bool:
    s = str(path)
    target = s if s.startswith(("http://", "https://")) else str(Path(path).resolve())
    try:
        if sys.platform.startswith("win"):
            os.startfile(target)  # type: ignore[attr-defined]
            return True
        cmd = "open" if sys.platform == "darwin" else "xdg-open"
        if not shutil.which(cmd):
            return False
        subprocess.Popen([cmd, target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False

STATIC = Path(__file__).resolve().parent / "static"
DASHBOARD_TEMPLATE = STATIC / "dashboard.html"
CYTOSCAPE = STATIC / "cytoscape.min.js"


def state_payload(db: MemoryDB, db_label: str = "memory", *, live: bool = False) -> dict[str, Any]:
    return {
        "live": live,
        "db": db_label,
        "times": db.timeline(),
        "rows": [r.to_dict() for r in db.all_rows()],
        "edges": db.all_edges(),
        "questions": db.questions(),
        "events": db.events(1000),
        "sessions": db.list_sessions(limit=100),
        "projects": db.projects(),
    }


def render_dashboard(db: MemoryDB, db_label: str = "memory", *, live: bool = False) -> str:
    data = state_payload(db, db_label, live=live)
    payload = (
        json.dumps(data, separators=(",", ":"), default=str)
        .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )
    return (
        DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
        .replace("__CYTOSCAPE__", CYTOSCAPE.read_text(encoding="utf-8"), 1)
        .replace("__MEMORYMESH_DATA__", payload, 1)
    )


def write_dashboard(db: MemoryDB, out: Path, db_label: str = "personal memory") -> Path:
    out = Path(out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(render_dashboard(db, db_label, live=False))
    os.replace(tmp, out)
    return out


class DashboardApp:
    """HTTP route handler for the live MemoryMesh dashboard (transport-independent for testing)."""

    def __init__(
        self,
        db: MemoryDB,
        *,
        db_label: str = "personal memory",
        curator: Curator | None = None,
        claude_dir: Path | None = None,
    ):
        self.db = db
        self.db_label = db_label
        self.curator = curator or Curator()
        self.claude_dir = claude_dir

    @staticmethod
    def _json(body: Any, status: int = HTTPStatus.OK) -> tuple[int, str, bytes]:
        return status, "application/json; charset=utf-8", json.dumps(body, default=str).encode("utf-8")

    def handle(self, method: str, raw_path: str, raw_body: bytes = b"") -> tuple[int, str, bytes]:
        parsed = urlparse(raw_path)
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}

        if method == "GET":
            if parsed.path in ("/", "/index.html"):
                return HTTPStatus.OK, "text/html; charset=utf-8", render_dashboard(self.db, self.db_label, live=True).encode("utf-8")
            if parsed.path == "/api/state":
                return self._json(state_payload(self.db, self.db_label, live=True))
            if parsed.path == "/api/search":
                hits = self.db.search(qs.get("q", ""), project=qs.get("project") or None, limit=int(qs.get("limit", 10)))
                return self._json({"results": hits})
            if parsed.path == "/api/query":
                subj, attr, mode = qs.get("subject", ""), qs.get("attribute", ""), qs.get("mode", "current")
                proj, ctx, dt = qs.get("project") or None, qs.get("context") or None, qs.get("date") or ""
                try:
                    if mode == "as_of" and dt:
                        ans = self.db.as_of(subj, attr, dt, context=ctx, project=proj)
                    elif mode == "believed_at" and dt:
                        ans = self.db.believed_at(subj, attr, dt, context=ctx, project=proj)
                    else:
                        ans = self.db.current(subj, attr, context=ctx, project=proj)
                    return self._json(ans)
                except ValueError as e:
                    return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)

        if method == "POST":
            try:
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                if parsed.path == "/api/ingest":
                    if "op" in body and isinstance(body["op"], dict):
                        return self._json(self.db.apply_op(body["op"]))
                    if note := (body.get("note") or "").strip():
                        res = self.curator.curate(
                            self.db, note, project=body.get("project") or "",
                            source=body.get("source") or "user", mode="note",
                        )
                        return self._json(res)
                    return self._json({"error": "provide either 'note' or 'op'"}, HTTPStatus.BAD_REQUEST)
                if parsed.path == "/api/resolve":
                    res = self.db.resolve_question(
                        int(body["question_id"]), str(body["chosen_id"]),
                        mode=body.get("mode") or "correct", note=body.get("note") or "",
                    )
                    return self._json(res)
                if parsed.path == "/api/sync":
                    return self._json(sync.sync_all(self.db, self.curator, claude_dir=self.claude_dir))
                if parsed.path == "/api/demo":
                    if self.db.all_rows() and self.db.get_meta("demo") != "1":
                        return self._json(
                            {"error": "Database already holds personal memories; start `memorymesh serve --demo` for an isolated demo."},
                            HTTPStatus.CONFLICT,
                        )
                    return self._json({"loaded": len(load_snh_demo(self.db))})
                return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except (ValueError, KeyError, SecretRefused, CuratorError, json.JSONDecodeError) as e:
                return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)

        return self._json({"error": "method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)


def make_http_server(
    db: MemoryDB,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    db_label: str = "personal memory",
    curator: Curator | None = None,
    claude_dir: Path | None = None,
) -> ThreadingHTTPServer:
    app = DashboardApp(db, db_label=db_label, curator=curator, claude_dir=claude_dir)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _dispatch(self, method: str) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n > 0 else b""
            status, ctype, raw = app.handle(method, self.path, body)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

    return ThreadingHTTPServer((host, port), Handler)


def serve(
    db: MemoryDB,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    db_label: str = "personal memory",
    open_browser: bool = True,
) -> None:
    httpd = make_http_server(db, host, port, db_label=db_label)
    actual_port = httpd.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"MemoryMesh live dashboard ({db_label}): {url}  (Ctrl-C to stop)")
    if open_browser:
        open_in_browser(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
