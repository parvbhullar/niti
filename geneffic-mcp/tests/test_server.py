"""The MCP server end to end over real streamable HTTP, on loopback."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from niti.tools.outbox import OutboxMessage

from niti_mcp.server import DEFAULT_NITI_HOME, Settings, build_app, default_services

TOKEN = "t" * 40
NITI_HOME = Path(os.environ.get("NITI_HOME", DEFAULT_NITI_HOME)).resolve()


class RecordingSink:
    def __init__(self) -> None:
        self.sent: list[OutboxMessage] = []

    async def send(self, message: OutboxMessage) -> None:
        self.sent.append(message)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, RecordingSink]]:
    port = _free_port()
    settings = Settings(
        token=TOKEN,
        data_dir=tmp_path,
        samples_dir=NITI_HOME / "data" / "samples",
        rules_path=NITI_HOME / "config" / "tax_rules" / "FY2025-26.yaml",
        sink_dir=tmp_path / "sent",
        port=port,
    )
    sink = RecordingSink()
    app = build_app(settings, default_services(settings), sink)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", sink
    server.should_exit = True
    thread.join(timeout=5)


async def _session_calls(
    url: str, calls: list[tuple[str, dict[str, Any], dict[str, Any] | None]]
) -> Any:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with (
        streamablehttp_client(url, headers=headers) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        results = []
        for name, args, meta in calls:
            results.append(await session.call_tool(name, args, meta=meta))
        return tools, results


def _payload(result: Any) -> Any:
    return json.loads(result.content[0].text)


def test_refuses_requests_without_the_token(served: tuple[str, RecordingSink]) -> None:
    url, _ = served
    response = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 401
    wrong = httpx.post(url, headers={"Authorization": "Bearer nope"}, json={})
    assert wrong.status_code == 401


def test_lists_tools_and_runs_a_read_only_step(served: tuple[str, RecordingSink]) -> None:
    url, sink = served
    tools, [clients, mismatches] = asyncio.run(
        _session_calls(
            url,
            [("list_clients", {}, None), ("reconcile_client", {"client_id": "client_01"}, None)],
        )
    )
    names = {tool.name for tool in tools.tools}
    assert names == {
        "list_clients",
        "reconcile_client",
        "compute_tax",
        "outbox_status",
        "queue_email",
        "send_email",
    }
    send = next(t for t in tools.tools if t.name == "send_email")
    assert send.annotations is not None and send.annotations.destructiveHint is True
    assert clients.structuredContent["result"][0]["client_id"] == "client_01"
    fields = [row["field"] for row in mismatches.structuredContent["result"]]
    assert "savings_interest" in fields
    assert sink.sent == []


def test_send_needs_a_key_and_sends_once_per_key(served: tuple[str, RecordingSink]) -> None:
    url, sink = served
    draft = {"to": "sharma@example.invalid", "subject": "Interest", "body": "Please confirm."}
    _, [queued] = asyncio.run(_session_calls(url, [("queue_email", draft, None)]))
    message_id = _payload(queued)["id"]

    _, [no_key, first, repeat, other_key, status] = asyncio.run(
        _session_calls(
            url,
            [
                ("send_email", {"id": message_id}, None),
                ("send_email", {"id": message_id}, {"idempotency_key": "approval-1"}),
                ("send_email", {"id": message_id}, {"idempotency_key": "approval-1"}),
                ("send_email", {"id": message_id}, {"idempotency_key": "approval-2"}),
                ("outbox_status", {}, None),
            ],
        )
    )
    assert no_key.isError and "idempotency key" in no_key.content[0].text
    assert not first.isError and _payload(first)["replayed"] is False
    assert not repeat.isError and _payload(repeat)["replayed"] is True
    assert other_key.isError and "already sent" in other_key.content[0].text
    assert _payload(status)["sent"] == 1
    assert len(sink.sent) == 1
