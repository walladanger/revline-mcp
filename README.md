# Revline MCP server

A read-only **MCP server** that exposes OBD-II data recorded by
[Revline](https://github.com/walladanger/Revline) — vehicle identity, fault
codes, freeze frame, emissions readiness, module scan and live data — to any
MCP-capable agent (Claude Desktop, OpenCode, Cursor, VS Code/Copilot, and any
other MCP client). No app running, no cloud: it reads the `.revline` drive
files already on disk.

> **Provider-agnostic.** MCP is an open standard; this server is a plain stdio
> process with no vendor-specific code. It runs locally and reads local files.

## Install

```
pip install revline-mcp          # once published to PyPI
# or, directly from this repo:
pip install .
# or run without installing:
uvx --from . revline-mcp
```

Requires Python 3.10+. The only runtime dependency is the `mcp` SDK.

## Run

```
revline-mcp                 # stdio server (attach it to an MCP client)
revline-mcp --selftest      # verify parsing
```

The data folder defaults to `~/Documents/Revline` (the desktop app's default).
Override it with the `REVLINE_DATA_DIR` environment variable.

## Connect it to a client

Add a stdio server. The snippet is the same shape everywhere; only the config
file differs.

**Claude Desktop** (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "revline": {
      "command": "python",
      "args": ["-m", "revline_mcp"],
      "env": { "REVLINE_DATA_DIR": "C:\\Users\\You\\Documents\\Revline" }
    }
  }
}
```

**OpenCode / Cursor / VS Code** (`.mcp.json` / `mcpServers`):

```json
{
  "mcpServers": {
    "revline": {
      "command": "python",
      "args": ["-m", "revline_mcp"],
      "env": { "REVLINE_DATA_DIR": "/Users/you/Documents/Revline" }
    }
  }
}
```

## Tools

| Tool | Returns | Annotations |
|---|---|---|
| `revline_data_folder` | resolved data folder + its drives | read-only |
| `revline_list_drives` | every `.revline`, newest first (started, VIN, ECU, adapter) | read-only |
| `revline_drive_summary` | one drive: identity, adapter, channels, duration, events, snapshots | read-only |
| `revline_read_codes` | DTCs (`stored` / `pending` / `permanent`) | read-only |
| `revline_read_readiness` | monitor status (MIL, DTC count, per-monitor complete/available) | read-only |
| `revline_read_modules` | module scan (address, name, part/SW/HW, coding, DTCs) | read-only |
| `revline_read_live` | min/max/avg/last per channel (e.g. `0C,0D,05` = RPM, speed, coolant) | read-only |

## Data format

Reads the `.revline` JSON-Lines format (see the Revline repo,
`docs/session-format.md`). The garage itself lives in app SharedPreferences, so
this server reads the recorded drives, which carry the same last-scan data.

## Roadmap

- **M1 (this):** read-only, file-backed.
- **M1.5:** DTC text + adaptation lookup from the `packs/*.pack` data.
- **M2:** live read via the Revline LAN Link / a JSON control plane.
- **M3:** gated writes (`revline_service_*`, long coding, adaptations), marked
  `destructiveHint`, reusing Revline's safety gates. Never SFD, immobiliser or
  odometer changes.

## License

MIT — see `LICENSE`.
