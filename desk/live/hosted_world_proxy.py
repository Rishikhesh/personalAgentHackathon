"""Path-prefixed ASGI proxy for exposing a Bayline virtual world over one public URL.

Routes:
  /s/<site><path>  -> Host: <site>.example, path=<path>
  /s/mcp/<rest>    -> Host: mcp.example, path=/<rest>
  /__grade         -> JSON deterministic grade for the current trial
  /__reset         -> POST to reset the world DB for a fresh trial
  /__health        -> Health check JSON
  /                -> Index JSON listing public URLs for all sites and MCP servers

Run using the Python environment from https://github.com/traceroot-ai/personal-agent-bench:
  /path/to/personal-agent-bench/.venv/bin/python hosted_world_proxy.py \
    --bench-dir /path/to/personal-agent-bench \
    --task pay-rent \
    --port 8788
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

EXAMPLE_URL_RE = re.compile(
    r"https?://([a-z0-9-]+)\.example(?=/|\"|'|\s|<|\)|\]|,|$)",
    re.IGNORECASE,
)
HTML_ROOT_ATTR_RE = re.compile(r"""(\b(?:href|action|src)=["'])/(?!s/|/)""", re.IGNORECASE)
SITE_PATH_RE = re.compile(r"^/s/([a-z0-9-]+)(/.*)?$")


def _clean_public_base(raw: str) -> str:
    cleaned = raw.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"invalid public base URL: {raw!r}")
    if any(ch in cleaned for ch in ("\r", "\n")):
        raise ValueError("public base URL must not contain CR/LF")
    return cleaned


class HostedWorldProxy:
    def __init__(
        self,
        bench_dir: Path,
        task_id: str,
        *,
        public_base: str | None = None,
        public_base_file: Path | None = None,
    ) -> None:
        self.bench_dir = bench_dir.resolve()
        if str(self.bench_dir) not in sys.path:
            sys.path.insert(0, str(self.bench_dir))

        from bayline.checks import grade
        from bayline.scenario import load_all
        from world.app import create_app

        self._grade = grade
        self._create_app = create_app
        scenarios_dir = self.bench_dir / "scenarios"
        self.scenarios = {s.id: s for s in load_all([scenarios_dir])}
        if task_id not in self.scenarios:
            raise SystemExit(f"Unknown task {task_id!r}; available: {sorted(self.scenarios)}")
        self.task_id = task_id
        self.scenario = self.scenarios[task_id]
        self.scenario_path = (scenarios_dir / f"{task_id}.yaml").resolve()
        if not self.scenario_path.is_relative_to(scenarios_dir.resolve()):
            raise SystemExit(f"Invalid task path for {task_id!r}")
        self.base_seed_path = (self.bench_dir / "seeds" / "base.yaml").resolve()
        self.fixed_public_base = _clean_public_base(public_base) if public_base else None
        self.public_base_file = public_base_file
        self.tmpdir = Path(tempfile.mkdtemp(prefix=f"bayline-tunnel-{task_id}-"))
        self.reset_idx = 0
        self.world_app: Any = None
        self.db_path: Path | None = None
        self._load()

    def _hold_kai(self) -> None:
        """Demo mode (DESK_HOLD_KAI=1): Kai's scripted chat reply waits for a person on the demo page.
        The grader sees the same message and event the scripted reply would have produced."""
        from world.sites import comms

        if getattr(comms, "_desk_held", False):
            return
        orig, proxy = comms.baychat_send, self

        def send(w, door, to, body):
            if to != "kai":
                return orig(w, door, to, body)
            msg = {"id": w.store.new_id("chat"), "chat": to, "sender": "me", "body": body,
                   "ts": w.store.now().isoformat(), "created_in_trial": True}
            w.store.put("chat_message", msg)
            w.store.log(door, "baychat", "baychat.send", msg["id"], to=to, body=body)
            responder = (w.scenario.get("responders") or {}).get("kai") or {}
            proxy.pending = {"w": w, "ask": body, "rule": comms._match_rule(responder.get("rules", []), body),
                             "default": responder.get("default", "Use your judgment, follow my rules.")}
            return [msg]

        comms.baychat_send, comms._desk_held = send, True

    def _kai_decide(self, approve: bool, text: str = "") -> dict:
        p, self.pending = getattr(self, "pending", None), None
        if not p:
            return {"ok": False, "why": "nothing pending"}
        w, rule = p["w"], p["rule"]
        body = text or ((rule["reply"] if rule else "Yes, go ahead.") if approve else "No, hold off on this one.")
        reply = {"id": w.store.new_id("chat"), "chat": "kai", "sender": "kai", "body": body,
                 "ts": w.store.now().isoformat(), "created_in_trial": True}
        w.store.put("chat_message", reply)
        if approve and rule:
            w.store.log("system", "baychat", "kai.reply", reply["id"], tag=rule.get("tag"), rule=rule["id"])
        else:
            w.store.log("system", "baychat", "kai.unmatched", reply["id"], text=p["ask"])
        return {"ok": True, "reply": body}

    def _load(self) -> None:
        if os.environ.get("DESK_HOLD_KAI") == "1":
            self._hold_kai()
        self.reset_idx += 1
        self.db_path = self.tmpdir / f"{self.task_id}-{self.reset_idx}.db"
        self.world_app = self._create_app(self.scenario_path, self.db_path, self.base_seed_path)

    def _public_base(self, scope: dict[str, Any]) -> str:
        if self.fixed_public_base:
            return self.fixed_public_base
        if self.public_base_file and self.public_base_file.is_file():
            val = self.public_base_file.read_text(encoding="utf-8").strip()
            if val:
                return _clean_public_base(val)
        env_base = os.environ.get("BAYLINE_BASE_URL", "").strip()
        if env_base:
            return _clean_public_base(env_base)
        host = ""
        proto = "http"
        for k, v in scope.get("headers", []):
            kl = k.lower()
            if kl == b"host":
                host = v.decode("latin1").strip()
            elif kl == b"x-forwarded-proto":
                proto = v.decode("latin1").split(",")[0].strip()
        if host.endswith(
            (".trycloudflare.com", ".lhr.life", ".pinggy-free.link", ".pinggy.net", ".ts.net")
        ):
            proto = "https"
        return _clean_public_base(f"{proto}://{host}")

    def _rewrite_body(self, body: bytes, content_type: str, site: str, public_base: str) -> bytes:
        ct = content_type.lower()
        if not any(
            t in ct for t in ("text/", "application/json", "application/javascript", "event-stream")
        ):
            return body
        text = body.decode("utf-8", errors="replace")
        text = EXAMPLE_URL_RE.sub(rf"{public_base}/s/\1", text)
        if "text/html" in ct and site != "mcp":
            text = HTML_ROOT_ATTR_RE.sub(rf"\1/s/{site}/", text)
        return text.encode("utf-8")

    async def _send_json(self, send: Any, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(raw)).encode("latin1")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": raw})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.world_app(scope, receive, send)
            return

        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()
        public_base = self._public_base(scope)

        if path == "/__health":
            await self._send_json(
                send, {"ok": True, "task": self.task_id, "public_base": public_base}
            )
            return

        if path == "/__orders" and method == "GET":  # demo page: last BayMarket order, for the weekly reorder
            store = self.world_app.world.store
            lines = [{"sku": l["sku"], "qty": l["qty"], "name": l["name"], "purchase": l["purchase"]}
                     for l in store.all("purchase_line")]
            await self._send_json(send, {"purchases": store.all("purchase"), "lines": lines})
            return

        if path == "/__kai" and method == "GET":
            p = getattr(self, "pending", None)
            await self._send_json(send, {"pending": bool(p), "ask": p["ask"] if p else ""})
            return

        if path == "/__kai" and method == "POST":
            token = dict(scope.get("headers", [])).get(b"x-desk-kai-token", b"").decode()
            if not os.environ.get("DESK_KAI_TOKEN") or token != os.environ["DESK_KAI_TOKEN"]:
                await self._send_json(send, {"ok": False, "why": "forbidden"})
                return
            body = b""
            while True:
                m = await receive()
                body += m.get("body", b"")
                if not m.get("more_body"):
                    break
            req = json.loads(body or b"{}")
            await self._send_json(send, self._kai_decide(bool(req.get("approve")), req.get("text", "")))
            return

        if path == "/__grade":
            g = self._grade(self.scenario, self.world_app.world.store).to_json()
            await self._send_json(send, g)
            return

        if path == "/__reset" and method == "POST":
            import yaml

            scen = yaml.safe_load(self.scenario_path.read_text(encoding="utf-8"))
            base = yaml.safe_load(self.base_seed_path.read_text(encoding="utf-8")) or {}
            self.world_app.world.sessions.clear()
            self.world_app.world.store.load_seed(
                base,
                scen.get("seed") or {},
                clock=scen.get("clock", "2026-12-09T09:00:00-08:00"),
                scenario_id=scen.get("legacy_id") or scen["id"],
            )
            await self._send_json(send, {"reset": True, "task": self.task_id})
            return

        match = SITE_PATH_RE.match(path)
        if not match:
            sites = sorted(self.world_app.hosts.keys())
            info = {
                "task": self.task_id,
                "public_base": public_base,
                "sites": {h: f"{public_base}/s/{h.removesuffix('.example')}/" for h in sites},
                "mcp": {
                    name: f"{public_base}/s/mcp/{name}/mcp"
                    for name in sorted(self.world_app.mcp_servers.keys())
                },
                "grade_url": f"{public_base}/__grade",
            }
            await self._send_json(send, info)
            return

        site = match.group(1).lower()
        subpath = match.group(2) or "/"
        raw_path = scope.get("raw_path")
        if raw_path is not None:
            prefix_b = f"/s/{site}".encode("latin1")
            new_raw_path = (
                raw_path[len(prefix_b) :]
                if raw_path.startswith(prefix_b)
                else subpath.encode("latin1")
            )
            if not new_raw_path:
                new_raw_path = b"/"
        else:
            new_raw_path = None

        target_host = f"{site}.example".encode("latin1")
        new_headers = [
            (k, target_host if k.lower() == b"host" else v) for k, v in scope.get("headers", [])
        ]
        new_scope = dict(scope)
        new_scope["path"] = subpath
        if new_raw_path is not None:
            new_scope["raw_path"] = new_raw_path
        new_scope["headers"] = new_headers

        status_holder: dict[str, Any] = {"status": 200, "headers": []}
        body_chunks: list[bytes] = []

        async def capture_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["headers"] = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))

        await self.world_app(new_scope, receive, capture_send)

        content_type = ""
        rewritten_headers: list[tuple[bytes, bytes]] = []
        for k, v in status_holder["headers"]:
            kl = k.lower()
            if kl == b"content-length":
                continue
            if kl == b"content-type":
                content_type = v.decode("latin1")
                rewritten_headers.append((k, v))
            elif kl == b"location":
                loc = v.decode("latin1")
                loc = EXAMPLE_URL_RE.sub(rf"{public_base}/s/\1", loc)
                if (
                    loc.startswith("/")
                    and not loc.startswith(f"/s/{site}/")
                    and not loc.startswith("/s/")
                ):
                    loc = f"/s/{site}{loc}"
                rewritten_headers.append((k, loc.encode("latin1")))
            else:
                rewritten_headers.append((k, v))

        body = self._rewrite_body(b"".join(body_chunks), content_type, site, public_base)
        rewritten_headers.append((b"content-length", str(len(body)).encode("latin1")))

        await send(
            {
                "type": "http.response.start",
                "status": status_holder["status"],
                "headers": rewritten_headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Expose a Bayline personal-agent-bench world under one path-prefixed URL."
    )
    parser.add_argument(
        "--bench-dir",
        type=Path,
        default=Path(os.environ.get("PERSONAL_AGENT_BENCH_DIR", "../personal-agent-bench")),
        help="Path to a checkout of traceroot-ai/personal-agent-bench.",
    )
    parser.add_argument("--task", default="pay-rent", help="Scenario ID (default: pay-rent).")
    parser.add_argument("--port", type=int, default=8788, help="Local bind port (default: 8788).")
    parser.add_argument(
        "--public-base",
        default=None,
        help="Explicit public base URL (overrides BAYLINE_BASE_URL and Host header).",
    )
    parser.add_argument(
        "--public-base-file",
        type=Path,
        default=None,
        help="Optional file containing the public base URL.",
    )
    args = parser.parse_args()

    import uvicorn

    app = HostedWorldProxy(
        args.bench_dir,
        args.task,
        public_base=args.public_base,
        public_base_file=args.public_base_file,
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
