"""Niti's tools over MCP (streamable HTTP), for agents outside the desktop app.

A standalone wrapper: it imports the ``niti`` package and reads Niti's sample
office and tax rules from a Niti checkout (``NITI_HOME``). It changes nothing in
Niti itself. Read-only tools work on the synthetic sample office. ``queue_email``
stages a local draft. ``send_email`` is the only irreversible tool: a client
should gate it behind a person's approval, and it needs an idempotency key so a
repeated call sends once (see ``sending.py``).

Every request needs ``Authorization: Bearer <NITI_MCP_TOKEN>``.

Run it with::

    NITI_HOME=.niti NITI_MCP_TOKEN=... uv run python -m niti_mcp
"""

from __future__ import annotations

import hmac
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from niti.tools.outbox_sender import SmtpSender
from niti.tools.registry import ToolRegistry
from niti.tools.wiring import Services, build_default_registry
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from niti_mcp.sending import FileSink, OutboxSender, SendRefused

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
LOCAL_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
# Where scripts/fetch-niti.sh puts the pinned Niti checkout.
DEFAULT_NITI_HOME = Path(__file__).resolve().parents[2] / ".niti"

IRREVERSIBLE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


@dataclass
class Settings:
    token: str
    data_dir: Path
    samples_dir: Path
    sink_dir: Path
    rules_path: Path
    host: str = "127.0.0.1"
    port: int = 8643
    path: str = "/mcp"
    allowed_hosts: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> Settings:
        token = os.environ.get("NITI_MCP_TOKEN", "")
        if len(token) < 32:
            raise SystemExit("NITI_MCP_TOKEN must be set to at least 32 characters")
        home = Path(os.environ.get("NITI_HOME", DEFAULT_NITI_HOME)).resolve()
        if not (home / "data" / "samples").is_dir():
            raise SystemExit(f"NITI_HOME={home} is not a Niti checkout; run scripts/fetch-niti.sh")
        data_dir = Path(os.environ.get("NITI_MCP_DATA_DIR", home / "data" / "local" / "mcp"))
        hosts = tuple(h for h in os.environ.get("NITI_MCP_ALLOWED_HOSTS", "").split(",") if h)
        return cls(
            token=token,
            data_dir=data_dir,
            samples_dir=home / "data" / "samples",
            rules_path=home / "config" / "tax_rules" / "FY2025-26.yaml",
            sink_dir=Path(os.environ.get("NITI_MCP_SINK_DIR", data_dir / "sent")),
            host=os.environ.get("NITI_MCP_HOST", "127.0.0.1"),
            port=int(os.environ.get("NITI_MCP_PORT", "8643")),
            path=os.environ.get("NITI_MCP_PATH", "/mcp"),
            allowed_hosts=hosts,
        )


def _idempotency_key(ctx: Context[Any, Any, Any]) -> str | None:
    meta = ctx.request_context.meta
    if meta is None:
        return None
    value = getattr(meta, "idempotency_key", None)
    if value is None and meta.model_extra:
        value = meta.model_extra.get("idempotency_key")
    return str(value) if value else None


def _run(registry: ToolRegistry, name: str, args: dict[str, Any]) -> Any:
    result = registry.run(name, args)
    if not result.ok:
        raise ValueError(result.error or f"{name} failed")
    return result.data


def build_server(
    settings: Settings,
    services: Services,
    sender: SmtpSender | None = None,
) -> FastMCP:
    registry = build_default_registry(services)
    outbox_sender = OutboxSender(
        services.outbox.engine, services.outbox, sender or FileSink(settings.sink_dir)
    )
    hosts = [settings.host, f"{settings.host}:{settings.port}", *settings.allowed_hosts]
    mcp = FastMCP(
        "niti",
        instructions=(
            "Niti: draft tax work for an Indian CA firm on a synthetic sample office. "
            "Read tools are safe to call. send_email sends an email and cannot be undone."
        ),
        host=settings.host,
        port=settings.port,
        streamable_http_path=settings.path,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=[]
        ),
    )

    def client_paths(client_id: str) -> dict[str, str]:
        folder = services.client_dir(client_id)
        return {
            key: str(next(folder.glob(pattern)))
            for key, pattern in [
                ("form16_path", "Form16_*.pdf"),
                ("ais_path", "AIS_*.pdf"),
                ("bank_path", "Bank_*.pdf"),
            ]
        }

    @mcp.tool(annotations=READ_ONLY)
    def list_clients() -> list[dict[str, Any]]:
        """List the sample office's clients with their tracker status."""
        manifest = json.loads((services.samples_dir / "manifest.json").read_text())
        rows = []
        for client in manifest["clients"]:
            entry = services.tracker.get(client["client_id"])
            rows.append(
                {
                    "client_id": client["client_id"],
                    "name": client["name"],
                    "status": entry.status if entry else "Not started",
                }
            )
        return rows

    @mcp.tool(annotations=READ_ONLY)
    def reconcile_client(client_id: str) -> list[dict[str, Any]]:
        """Compare a client's Form 16, AIS and bank statement. Returns each mismatch
        with both amounts, the difference and a likely reason. Read-only."""
        data: list[dict[str, Any]] = _run(registry, "tax.reconcile", client_paths(client_id))
        return data

    @mcp.tool(annotations=READ_ONLY)
    def compute_tax(client_id: str) -> dict[str, Any]:
        """Draft FY2025-26 tax under the old and new regimes from the client's Form 16,
        with the recommended regime. Deterministic Python, not model arithmetic.
        Read-only; the result is a draft for CA review."""
        paths = client_paths(client_id)
        data: dict[str, Any] = _run(registry, "tax.compute", {"form16_path": paths["form16_path"]})
        return data

    @mcp.tool(annotations=READ_ONLY)
    def outbox_status() -> dict[str, Any]:
        """Outbox counts by status: draft, approved, sent, rejected. Read-only."""
        return dict(services.outbox.counts())

    @mcp.tool(annotations=LOCAL_WRITE)
    def queue_email(to: str, subject: str, body: str) -> dict[str, Any]:
        """Stage an email as a local draft in Niti's outbox. Nothing is sent; use the
        returned id with send_email once a person has approved the draft."""
        data: dict[str, Any] = _run(
            registry, "outbox.queue_email", {"to": to, "subject": subject, "body": body}
        )
        return data

    @mcp.tool(annotations=IRREVERSIBLE)
    async def send_email(id: int, ctx: Context[Any, Any, Any]) -> dict[str, Any]:
        """Send one drafted outbox email. IRREVERSIBLE: it cannot be recalled once
        sent. Requires an idempotency key in _meta.idempotency_key; a repeated key
        returns the first result and sends nothing."""
        try:
            return await outbox_sender.send(id, _idempotency_key(ctx))
        except SendRefused as err:
            raise ValueError(str(err)) from err

    return mcp


class BearerAuth:
    """Refuses any request without the exact bearer token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if request.url.path == "/health":
            await JSONResponse({"status": "ok"})(scope, receive, send)
            return
        supplied = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(supplied, self.expected):
            response: Response = JSONResponse({"error": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_app(settings: Settings, services: Services, sender: SmtpSender | None = None) -> Any:
    server = build_server(settings, services, sender)
    app: Starlette = server.streamable_http_app()
    return BearerAuth(app, settings.token)


def default_services(settings: Settings) -> Services:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return Services.create(
        db_path=settings.data_dir / "niti.db",
        calendar_path=settings.data_dir / "calendar.ics",
        excel_out_dir=settings.data_dir / "excel",
        audit_path=settings.data_dir / "audit.jsonl",
        samples_dir=settings.samples_dir,
        rules_path=settings.rules_path,
    )


def main() -> None:
    import uvicorn

    settings = Settings.from_env()
    app = build_app(settings, default_services(settings))
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
