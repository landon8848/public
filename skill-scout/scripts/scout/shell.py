"""Shell history adapters. Lines without timestamps are counted and dropped (SPEC §8.1)."""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ZSH_EXT = re.compile(rb"^: (\d+):\d+;(.*)$", re.S)


def _unmetafy(b: bytes) -> bytes:
    out = bytearray()
    it = iter(b)
    for c in it:
        if c == 0x83:
            nxt = next(it, None)
            if nxt is not None:
                out.append(nxt ^ 0x20)
        else:
            out.append(c)
    return bytes(out)


def _ts(epoch) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def read_zsh(path: Path):
    events, dropped = [], 0
    data = _unmetafy(path.read_bytes())
    entries: list = []
    for raw in data.split(b"\n"):
        if raw.startswith(b": ") and ZSH_EXT.match(raw):
            entries.append(raw)
        elif entries and entries[-1].endswith(b"\\"):
            entries[-1] = entries[-1][:-1] + b"\n" + raw
        elif raw.strip():
            dropped += 1
    for e in entries:
        m = ZSH_EXT.match(e)
        ts = _ts(m.group(1))
        if ts is None:
            dropped += 1
            continue
        events.append((ts, m.group(2).decode("utf-8", "replace")))
    return events, dropped


def read_bash(path: Path):
    events, dropped, pending = [], 0, None
    for line in path.read_text(errors="replace").splitlines():
        if re.match(r"^#\d{9,}$", line):
            pending = _ts(line[1:])
            continue
        if not line.strip():
            continue
        if pending is None:
            dropped += 1
        else:
            events.append((pending, line))
            pending = None
    return events, dropped


def read_fish(path: Path):
    events, dropped, cmd = [], 0, None
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("- cmd: "):
            if cmd is not None:
                dropped += 1
            cmd = line[7:].replace("\\n", "\n")
        elif line.strip().startswith("when:") and cmd is not None:
            ts = _ts(line.split(":", 1)[1].strip())
            if ts:
                events.append((ts, cmd))
            else:
                dropped += 1
            cmd = None
    return events, dropped


def read_atuin(path: Path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute("select timestamp, command from history where deleted_at is null").fetchall()
    finally:
        con.close()
    return [(_ts(ns // 1_000_000_000), cmd) for ns, cmd in rows if ns], 0


DEFAULT_PATHS = {
    "zsh": "~/.zsh_history",
    "bash": "~/.bash_history",
    "fish": "~/.local/share/fish/fish_history",
    "atuin": "~/.local/share/atuin/history.db",
}
READERS = {"zsh": read_zsh, "bash": read_bash, "fish": read_fish, "atuin": read_atuin}


def detect_adapter() -> str:
    sh = os.path.basename(os.environ.get("SHELL", ""))
    return sh if sh in READERS else "off"


def read_history(shell_cfg: dict):
    """Returns (adapter, events[(ts, cmd)], dropped, note)."""
    adapter = shell_cfg.get("adapter", "auto")
    if adapter == "auto":
        adapter = detect_adapter()
    if adapter == "off":
        return adapter, [], 0, "off"
    if adapter not in READERS:
        return adapter, [], 0, f"unknown adapter {adapter!r}"
    path = Path(os.path.expanduser(shell_cfg.get("path") or DEFAULT_PATHS[adapter]))
    if not path.exists():
        return adapter, [], 0, f"no history file at {path}"
    try:
        events, dropped = READERS[adapter](path)
    except (OSError, sqlite3.Error) as e:
        return adapter, [], 0, f"unreadable: {e.__class__.__name__}"
    return adapter, [(t, c) for t, c in events if t], dropped, "ok"
