# niti-mcp

Niti's CA tools as an MCP server (streamable HTTP), packaged as a Geneffic plugin
with the one irreversible tool, `send_email`, behind a person's approval.

This is a standalone wrapper. It depends on [Niti](https://github.com/atharhive/niti),
pinned to the commit in `NITI_REV`, and changes nothing in Niti's own source. Everything
it needs to build, test and run is in this directory, so it can move to its own repository
(`unpod-ai/niti-mcp`) unchanged.

## Tools

| Tool | Effect | Approval in the plugin |
|---|---|---|
| `list_clients` | Client list with tracker status | none |
| `reconcile_client` | Form 16 / AIS / bank mismatches | none |
| `compute_tax` | Draft old/new regime tax | none |
| `outbox_status` | Outbox counts by status | none |
| `queue_email` | Stage a local draft; sends nothing | none |
| `send_email` | Sends a drafted email. Irreversible | **ask** |

All tools work on Niti's synthetic sample office (`client_01` … `client_20`).

## Guarantees

- Every request needs `Authorization: Bearer $NITI_MCP_TOKEN` (32+ characters). `/health` is open.
- `send_email` refuses a call without `_meta.idempotency_key` (Geneffic forwards its approval
  id there). A repeated key returns the first result with `replayed: true` and sends nothing.
  A message already sent is never sent again.
- Sends go to a file sink (`$NITI_MCP_SINK_DIR`, default `$NITI_MCP_DATA_DIR/sent`, one `.eml`
  per message). Nothing leaves the machine.

## Develop

Needs Python 3.12, `git` and [`uv`](https://docs.astral.sh/uv/).

```bash
make test   # fetches Niti at NITI_REV into .niti/, uv sync, pytest
make lint   # ruff check, ruff format --check, mypy --strict
```

`scripts/fetch-niti.sh` checks Niti out into `.niti/` (or `$NITI_HOME`). The wrapper imports
the `niti` package (installed by uv from the same pinned commit) and reads the sample office
and tax rules from that checkout. To move to a newer Niti, change `NITI_REV` and the `rev` in
`pyproject.toml` together; `tests/test_pins.py` fails if they differ.

## Run

```bash
make setup
NITI_MCP_TOKEN=$(openssl rand -hex 32) uv run python -m niti_mcp   # 127.0.0.1:8643/mcp
```

| Variable | Default |
|---|---|
| `NITI_MCP_TOKEN` | required, 32+ characters |
| `NITI_HOME` | `./.niti` |
| `NITI_MCP_HOST` / `NITI_MCP_PORT` / `NITI_MCP_PATH` | `127.0.0.1` / `8643` / `/mcp` |
| `NITI_MCP_ALLOWED_HOSTS` | none; add the public host name when behind a proxy |
| `NITI_MCP_DATA_DIR` | `$NITI_HOME/data/local/mcp` (SQLite outbox, send ledger, audit log) |
| `NITI_MCP_SINK_DIR` | `$NITI_MCP_DATA_DIR/sent` |

`deploy/` has the systemd unit, the nginx location and an env example used for the pilot
on agents-server.

## Geneffic plugin

`plugin/` is the bundle: `geneffic.plugin.json` (one `mcp` hook, `send_email` pinned
`ask`, the rest `none`) and the `niti-ca` skill, which says where the agent must stop for a
person. `make bundle` writes `dist/niti-plugin.zip`; publish it from Settings → Plugins.
`AGENT.md` describes the Niti CA agent to create next to it.
