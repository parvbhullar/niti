# Niti MCP server

`niti.mcpserver` exposes Niti's CA tools to outside agents over MCP (streamable HTTP).
It works on the bundled synthetic sample office only.

| Tool | Effect | Suggested approval |
|---|---|---|
| `list_clients` | Client list with tracker status | none |
| `reconcile_client` | Form 16 / AIS / bank mismatches | none |
| `compute_tax` | Draft old/new regime tax | none |
| `outbox_status` | Outbox counts by status | none |
| `queue_email` | Stage a local draft; sends nothing | none |
| `send_email` | Sends a drafted email. Irreversible | **ask** |

## Guarantees

- Every request needs `Authorization: Bearer $NITI_MCP_TOKEN` (32+ characters). `/health` is open.
- `send_email` refuses a call without `_meta.idempotency_key`. A repeated key returns the first
  result with `replayed: true` and sends nothing; a message already sent is never sent again.
- By default sends go to a file sink (`$NITI_MCP_SINK_DIR`, one `.eml` per message), so nothing
  leaves the machine.

## Run

```bash
cd services/agent
uv sync --extra mcp
NITI_MCP_TOKEN=... NITI_MCP_PORT=8643 NITI_MCP_PATH=/mcp \
NITI_MCP_ALLOWED_HOSTS=your.public.host uv run python -m niti.mcpserver
```

`NITI_MCP_DATA_DIR` holds the SQLite outbox, the send ledger and the audit log
(default `data/local/mcp`).

## Geneffic plugin

`plugins/geneffic/` is a Geneffic plugin bundle: `geneffic.plugin.json` (one `mcp` hook,
`send_email` suggested `ask`) and the `niti-ca` skill, which says where the agent must stop
for a person. Zip the folder's contents and publish it from Settings → Plugins.
