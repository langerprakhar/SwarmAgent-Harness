"""REST API and dashboard.  Every route needs a bearer token except the static page itself."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from .core.coordinator import Coordinator
from .core.store import StoreError
from .ops import OPS, call

STATUS = {"not_authorized": 403, "not_found": 404, "bad_request": 400, "bad_message": 400, "lease_lost": 409,
          "exists": 409, "idempotency_conflict": 409, "approval_required": 403, "nothing_ready": 409}


class Tokens:
    """Bearer tokens, stored only as hashes.  An agent token is bound to one project and one agent."""

    def __init__(self, home: Path):
        self.path = Path(home) / "tokens.json"

    def _read(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def issue(self, role: str, project: str | None = None, agent: str | None = None) -> str:
        t = secrets.token_urlsafe(32)
        d = self._read()
        d[hashlib.sha256(t.encode()).hexdigest()] = {"role": role, "project": project, "agent": agent}
        self.path.touch(mode=0o600)
        self.path.write_text(json.dumps(d))
        return t

    def check(self, header: str | None) -> dict | None:
        if not header or not header.startswith("Bearer "):
            return None
        h = hashlib.sha256(header[7:].encode()).hexdigest()
        return next((v for k, v in self._read().items() if hmac.compare_digest(k, h)), None)


def build(co: Coordinator, results: Path | None = None) -> Starlette:
    tokens = Tokens(co.home)
    page = Path(__file__).parent / "web" / "index.html"

    def fail(code, msg):
        return JSONResponse({"error": {"code": code, "message": msg}}, STATUS.get(code, 400))

    async def handle(req):
        who = tokens.check(req.headers.get("authorization"))
        if who is None:
            return JSONResponse({"error": {"code": "unauthenticated", "message": "missing or unknown token"}}, 401)
        project, op = req.path_params["project"], req.path_params["op"]
        if who["project"] not in (None, project):
            return fail("not_authorized", "this token belongs to another project")
        if op in OPS and (OPS[op].who == "any") != (req.method == "GET"):
            return JSONResponse({"error": {"code": "method", "message": "read with GET, change with POST"}}, 405)
        try:
            if req.method == "GET":
                args = {k: int(v) for k, v in req.query_params.items()}
            else:
                raw = await req.body()
                if len(raw) > 1_000_000:
                    return JSONResponse({"error": {"code": "too_large", "message": "body over 1 MB"}}, 413)
                args = json.loads(raw or b"{}")
                if not isinstance(args, dict):
                    raise ValueError
        except ValueError:
            return fail("bad_request", "arguments must be a JSON object")
        try:
            out = await run_in_threadpool(call, co, op, project, args, who["agent"], who["role"] == "human")
            return JSONResponse(out)
        except StoreError as e:
            return fail(e.code, str(e))

    async def projects(req):
        who = tokens.check(req.headers.get("authorization"))
        if who is None:
            return JSONResponse({"error": {"code": "unauthenticated", "message": "missing or unknown token"}}, 401)
        rows = co.store.rows("SELECT id, name, goal FROM projects ORDER BY created DESC")
        return JSONResponse({"projects": [r for r in rows if who["project"] in (None, r["id"])]})

    async def study(req):
        if tokens.check(req.headers.get("authorization")) is None:
            return JSONResponse({"error": {"code": "unauthenticated", "message": "missing or unknown token"}}, 401)
        f = (results or Path("results")) / "summary.json"
        return JSONResponse(json.loads(f.read_text()) if f.exists() else {})

    async def index(req):
        return FileResponse(page, headers={"Content-Security-Policy":
                                           "default-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
                                           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})

    return Starlette(routes=[Route("/", index), Route("/api/projects", projects), Route("/api/study", study),
                             Route("/api/{project}/{op}", handle, methods=["GET", "POST"])])
