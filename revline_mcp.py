#!/usr/bin/env python3
"""Revline MCP server (milestone M1, read-only, file-backed).

Exposes the data already on disk — recorded `.revline` drives and the Revline
data folder — as MCP tools, so an LLM agent (Claude, OpenCode) can read a car's
identity, fault codes, freeze frame, readiness, module scan and live data
without the app running and without any cloud service.

Transport: stdio (a local sidecar). Every tool is read-only.

Data sources (see docs/session-format.md and app/lib/data/.../data_folder.dart):
    <data dir>/drives/*.revline   JSON Lines, one object per line
    <data dir>/packs/*.pack       (future: DTC / adaptation lookup)
    <data dir>/debug/*            debug log

The data dir defaults to ~/Documents/Revline (the app's desktop default) and
can be overridden with the REVLINE_DATA_DIR environment variable.

Run:
    pip install mcp
    python revline_mcp.py            # stdio server (for an MCP client)
    python revline_mcp.py --selftest # verify parsing on a sample drive

Install as a package (any MCP client): `pip install .` or `uvx revline-mcp`.

Only the `.revline` format is parsed; the packet/CSV paths are not touched.
"""

import argparse
import json
import os
import sys
from pathlib import Path

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # pragma: no cover - printed help path
    FastMCP = None

DATA_DIR = Path(os.environ.get("REVLINE_DATA_DIR") or Path.home() / "Documents" / "Revline")

mcp = FastMCP("revline")

# Every M1 tool is read-only: it only reads local files, never the car or an adapter.
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


# --------------------------------------------------------------------------
# .revline parsing (JSON Lines, format 1)
# --------------------------------------------------------------------------


def drives_dir(data_dir: Path) -> Path:
    return data_dir / "drives"


def list_drive_files(data_dir: Path = DATA_DIR):
    d = drives_dir(data_dir)
    if not d.is_dir():
        return []
    files = sorted(d.glob("*.revline"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def read_header(path: Path):
    """Parse the first line of a .revline file into its header dict, or None."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            line = f.readline()
        if not line.strip():
            return None
        obj = json.loads(line)
        return obj if obj.get("revline") == "session" else None
    except (OSError, ValueError):
        return None


def stream_drive(path: Path):
    """Yield (key, obj) for each JSON-Lines record; header first."""
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if i == 0:
                yield ("header", obj)
            elif "k" in obj:
                yield ("snapshot", obj)
            elif "e" in obj:
                yield ("event", obj)
            elif "end" in obj:
                yield ("end", obj)
            elif "s" in obj and "v" in obj:
                yield ("sample", obj)


def resolve_drive(drive, data_dir: Path = DATA_DIR):
    """Resolve a drive argument (filename or path) to a Path, or the latest."""
    if drive:
        p = Path(drive)
        if p.is_file():
            return p
        if p.suffix.lower() != ".revline":
            p = p.with_suffix(".revline")
        joined = drives_dir(data_dir) / p.name
        if joined.is_file():
            return joined
        raise FileNotFoundError(f"drive not found: {drive}")
    files = list_drive_files(data_dir)
    if not files:
        raise FileNotFoundError(f"no .revline drives in {drives_dir(data_dir)}")
    return files[0]


def car_label(header):
    car = header.get("car") or {}
    vin = car.get("vin") or ""
    ecu = car.get("ecu") or ""
    return {"vin": vin, "ecu": ecu, "calId": car.get("calId") or ""}


def channel_index(header):
    """Map channel key -> index, from the header's channels list."""
    return {
        c.get("key"): i for i, c in enumerate(header.get("channels") or [])
        if c.get("key") is not None
    }


def summarize(path: Path):
    """Stream a drive and return its summary, without decoding every sample."""
    out = {
        "file": path.name,
        "path": str(path),
        "sizeBytes": path.stat().st_size,
        "samples": 0,
        "events": [],
        "end": None,
    }
    latest = {}
    key_index = None
    last_s = 0.0
    for kind, obj in stream_drive(path):
        if kind == "header":
            out["format"] = obj.get("format")
            out["started"] = obj.get("started")
            out["source"] = obj.get("source")
            out["units"] = obj.get("units")
            out["demo"] = obj.get("demo")
            out["car"] = car_label(obj)
            out["adapter"] = obj.get("adapter") or {}
            out["channels"] = obj.get("channels") or []
            key_index = channel_index(obj)
        elif kind == "snapshot":
            latest[obj.get("k")] = obj
        elif kind == "event":
            out["events"].append(obj)
        elif kind == "end":
            out["end"] = obj
        elif kind == "sample":
            out["samples"] += 1
            last_s = obj.get("s", last_s)
    out["durationS"] = last_s
    out["snapshots"] = latest
    return out


def live_stats(path: Path, keys):
    """min/max/avg/last/count for the requested channel keys."""
    header = read_header(path)
    if not header:
        raise ValueError(f"not a Revline drive: {path.name}")
    idx = channel_index(header)
    channels = header.get("channels") or []
    wanted = list(keys) if keys else [c.get("key") for c in channels]
    acc = {k: {"min": None, "max": None, "sum": 0.0, "count": 0, "last": None} for k in wanted}
    for kind, obj in stream_drive(path):
        if kind != "sample":
            continue
        v = obj.get("v") or []
        for k in wanted:
            i = idx.get(k)
            if i is None or i >= len(v):
                continue
            x = v[i]
            if x is None:
                continue
            a = acc[k]
            a["sum"] += x
            a["count"] += 1
            a["min"] = x if a["min"] is None else min(a["min"], x)
            a["max"] = x if a["max"] is None else max(a["max"], x)
            a["last"] = x
    meta = {c.get("key"): c for c in channels}
    result = {}
    for k, a in acc.items():
        c = meta.get(k) or {}
        result[k] = {
            "name": c.get("name") or c.get("short") or k,
            "unit": c.get("unit"),
            "min": a["min"],
            "max": a["max"],
            "avg": round(a["sum"] / a["count"], 3) if a["count"] else None,
            "last": a["last"],
            "samples": a["count"],
        }
    return result


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


@mcp.tool(annotations=_READ_ONLY)
def revline_data_folder() -> str:
    """Report the resolved Revline data folder and the drives it contains."""
    d = DATA_DIR
    return json.dumps({
        "dataDir": str(d),
        "drivesDir": str(drives_dir(d)),
        "exists": d.is_dir(),
        "driveCount": len(list_drive_files(d)),
        "drives": [{"file": p.name, "started": (read_header(p) or {}).get("started")}
                   for p in list_drive_files(d)],
    })


@mcp.tool(annotations=_READ_ONLY)
def revline_list_drives() -> str:
    """List recorded .revline drives, newest first, with one-line summaries."""
    rows = []
    for p in list_drive_files():
        h = read_header(p)
        if not h:
            rows.append({"file": p.name, "error": "not a Revline drive"})
            continue
        rows.append({
            "file": p.name,
            "started": h.get("started"),
            "vin": (h.get("car") or {}).get("vin"),
            "ecu": (h.get("car") or {}).get("ecu"),
            "adapter": (h.get("adapter") or {}).get("name"),
            "channels": len(h.get("channels") or []),
        })
    return json.dumps(rows)


@mcp.tool(annotations=_READ_ONLY)
def revline_drive_summary(drive: str = "") -> str:
    """Full summary of one drive (default: the most recent).

    `drive` is a .revline file name or path. Returns identity, adapter,
    channels, duration, sample count, events, and the latest snapshot of each
    kind (identity, codes, freeze, readiness, modules).
    """
    p = resolve_drive(drive or "")
    return json.dumps(summarize(p))


@mcp.tool(annotations=_READ_ONLY)
def revline_read_codes(drive: str = "") -> str:
    """Fault codes recorded in a drive (default: most recent)."""
    p = resolve_drive(drive or "")
    s = summarize(p)
    snap = (s["snapshots"] or {}).get("codes") or {}
    return json.dumps({"file": s["file"], "codes": snap.get("dtcs") or []})


@mcp.tool(annotations=_READ_ONLY)
def revline_read_readiness(drive: str = "") -> str:
    """Emissions readiness monitors recorded in a drive (default: most recent)."""
    p = resolve_drive(drive or "")
    s = summarize(p)
    snap = (s["snapshots"] or {}).get("readiness") or {}
    return json.dumps({"file": s["file"], "readiness": snap})


@mcp.tool(annotations=_READ_ONLY)
def revline_read_modules(drive: str = "") -> str:
    """Module scan recorded in a drive (default: most recent)."""
    p = resolve_drive(drive or "")
    s = summarize(p)
    snap = (s["snapshots"] or {}).get("modules") or {}
    return json.dumps({"file": s["file"], "modules": snap.get("modules") or []})


@mcp.tool(annotations=_READ_ONLY)
def revline_read_live(drive: str = "", channels: str = "") -> str:
    """Min/max/average/last for live-data channels recorded in a drive.

    `channels` is an optional comma-separated list of channel keys (e.g.
    "0C,0D,05" for RPM, speed, coolant); omit for every channel.
    """
    p = resolve_drive(drive or "")
    keys = [k.strip() for k in channels.split(",") if k.strip()] or None
    return json.dumps({"file": p.name, "channels": live_stats(p, keys)})


# --------------------------------------------------------------------------


def selftest():
    """Write a tiny sample drive to a temp dir and exercise the parser."""
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="revline-mcp-"))
    d = tmp / "drives"
    d.mkdir()
    f = d / "revline_20261127_081000.revline"
    f.write_text(
        '{"revline":"session","format":1,"app":"0.1.9","started":"2026-11-27T08:10:04-05:00",'
        '"car":{"vin":"WVWZZZ3CZEE512345","ecu":"ECM-EngineControl","calId":"06J906026CQ"},'
        '"adapter":{"name":"OBDLink MX+","kind":"ble"},'
        '"channels":[{"key":"0C","name":"Engine speed","unit":"rpm"},{"key":"0D","name":"Speed","unit":"km/h"}]}\n'
        '{"s":0.0,"v":[800,0]}\n'
        '{"s":1.0,"v":[2100,20]}\n'
        '{"k":"codes","s":1.0,"dtcs":[{"code":"P0301","kind":"stored","ecu":"7E8"}]}\n'
        '{"end":true,"s":1.0,"rows":2}\n',
        encoding="utf-8",
    )
    # Exercise the same functions the tools call.
    assert len(list_drive_files(tmp)) == 1
    s = summarize(resolve_drive(f.name, data_dir=tmp))
    assert s["car"]["vin"].startswith("WVWZZZ"), s
    assert s["samples"] == 2 and s["durationS"] == 1.0, s
    assert (s["snapshots"]["codes"]["dtcs"][0]["code"]) == "P0301", s
    live = live_stats(resolve_drive(f.name, data_dir=tmp), ["0C", "0D"])
    assert live["0C"]["max"] == 2100 and live["0D"]["avg"] == 10.0, live
    print("selftest passed: header, snapshots, samples and live stats all parsed")
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    p = argparse.ArgumentParser(description="Revline MCP server (read-only, file-backed)")
    p.add_argument("--selftest", action="store_true", help="verify parsing and exit")
    args = p.parse_args(argv)
    if args.selftest:
        return selftest()
    if FastMCP is None:
        print("The 'mcp' package is required:  pip install mcp", file=sys.stderr)
        return 2
    mcp.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
