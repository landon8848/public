#!/usr/bin/env python3
"""skill-scout entry point. Run with: python3 -I scripts/run.py <command>

Commands:
  init     --account-label LABEL [--host-id ID] [--shell zsh|bash|fish|atuin|off]
  check    print prerequisite status (never changes anything)
  run      [--since YYYY-MM-DD] [--until YYYY-MM-DD]   extract → analyze → report
  extract  [--since ...] [--until ...]                  digest only
  analyze  DIGEST                                       report from an existing digest
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scout import __version__, config, extract, report, shell  # noqa: E402
from scout.analyze_local import IsolationError, analyze  # noqa: E402


def cmd_init(a) -> int:
    p = config.config_path()
    if p.exists():
        print(f"config already exists: {p} (edit it directly)")
        return 1
    raw = {"account_label": a.account_label}
    if a.host_id:
        raw["host_id"] = a.host_id
    if a.shell:
        raw["sources"] = {"shell": {"adapter": a.shell}}
    try:
        cfg = config.from_dict(raw)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    raw["host_id"] = cfg["host_id"]
    raw.setdefault("schema", config.SCHEMA)
    config.write_private(p, json.dumps(raw, indent=2) + "\n")
    print(f"wrote {p}")
    return cmd_check(a)


def prerequisites(cfg: dict | None) -> list:
    rows = []
    cdir = config.claude_dir()
    settings = cdir / "settings.json"
    cpd = None
    try:
        cpd = json.loads(settings.read_text()).get("cleanupPeriodDays")
    except (OSError, ValueError):
        pass
    rows.append(("cleanupPeriodDays >= 90", cpd is not None and cpd >= 90,
                 f"current: {cpd!r}. Add \"cleanupPeriodDays\": 365 to {settings}"))
    shell_cfg = (cfg or config.DEFAULTS)["sources"]["shell"]
    adapter, events, dropped, note = shell.read_history(shell_cfg)
    ok = adapter == "off" or (note == "ok" and len(events) > 0)
    fix = {
        "zsh": "add to ~/.zshrc: setopt EXTENDED_HISTORY INC_APPEND_HISTORY HIST_IGNORE_SPACE; HISTSIZE=100000; SAVEHIST=100000",
        "bash": "add to ~/.bashrc: export HISTTIMEFORMAT='%F %T '; shopt -s histappend; HISTSIZE=100000; HISTFILESIZE=100000",
    }.get(adapter, "")
    rows.append((f"shell history timestamps ({adapter})", ok, f"{note}; {len(events)} timestamped, {dropped} without. {fix}"))
    rows.append(("python >= 3.9", sys.version_info >= (3, 9), sys.version.split()[0]))
    if cfg and cfg["analysis"]["mode"] == "remote":
        rows.append(("claude on PATH (remote mode)", shutil.which("claude") is not None, shutil.which("claude") or "not found"))
    return rows


def cmd_check(a) -> int:
    cfg = None
    try:
        cfg = config.load()
        print(f"skill-scout {__version__} · scope {cfg['account_label']}/{cfg['host_id']} · egress {cfg['egress']} · mode {cfg['analysis']['mode']}")
    except config.ConfigError as e:
        print(f"config: {e}")
    for name, ok, detail in prerequisites(cfg):
        print(f"[{'ok' if ok else 'FIX'}] {name}: {detail}")
    return 0


def _paths(cfg, label):
    home = config.scout_home()
    sub = Path(cfg["account_label"]) / cfg["host_id"]
    return home / "digests" / sub / f"digest-{label}.json", home / "reports" / sub / f"report-{label}.md"


def _extract(cfg, a):
    since, until, label = extract.window(cfg, a.since, a.until)
    d = extract.build(cfg, config.claude_dir(), since, until, label)
    dpath, _ = _paths(cfg, label)
    config.write_private(dpath, json.dumps(d, indent=1))
    return d, dpath


def cmd_extract(a) -> int:
    cfg = config.load()
    _, dpath = _extract(cfg, a)
    print(dpath)
    return 0


def _analyze(cfg, digest) -> Path:
    if cfg["analysis"]["mode"] == "remote":
        print("remote analysis is not implemented yet (phase 1b); producing a local-mode report", file=sys.stderr)
        digest["coverage"]["analysis_mode"] = "local"
    result = analyze(digest, cfg)
    _, rpath = _paths(cfg, digest["label"])
    config.write_private(rpath, report.render(digest, result))
    return rpath


def cmd_analyze(a) -> int:
    cfg = config.load()
    digest = json.loads(Path(a.digest).read_text())
    try:
        print(_analyze(cfg, digest))
    except IsolationError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    return 0


def cmd_run(a) -> int:
    cfg = config.load()
    digest, dpath = _extract(cfg, a)
    rpath = _analyze(cfg, digest)
    print(f"digest: {dpath}\nreport: {rpath}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="skill-scout")
    sp = p.add_subparsers(dest="cmd", required=True)
    i = sp.add_parser("init")
    i.add_argument("--account-label", required=True)
    i.add_argument("--host-id")
    i.add_argument("--shell", choices=["auto", "zsh", "bash", "fish", "atuin", "off"])
    sp.add_parser("check")
    for name in ("run", "extract"):
        s = sp.add_parser(name)
        s.add_argument("--since")
        s.add_argument("--until")
    an = sp.add_parser("analyze")
    an.add_argument("digest")
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        return {"init": cmd_init, "check": cmd_check, "run": cmd_run, "extract": cmd_extract, "analyze": cmd_analyze}[a.cmd](a)
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
