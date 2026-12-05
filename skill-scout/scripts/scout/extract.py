"""Build a redacted, deterministic digest for one scope and window. SPEC §8.2."""
from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__, inventory, shell, transcripts
from .redact import Redactor

PROMPT_CHARS = 500


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())[:200]


def _tilde(p: str | None) -> str:
    if not p:
        return "(unknown)"
    home = str(Path.home())
    return "~" + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def project_allowed(cwd: str | None, projects: dict) -> bool:
    cands = [cwd or "", _tilde(cwd)]
    inc = projects.get("include") or ["*"]
    exc = projects.get("exclude") or []
    if not any(fnmatch.fnmatchcase(c, p) for c in cands for p in inc):
        return False
    return not any(fnmatch.fnmatchcase(c, p) for c in cands for p in exc)


def is_correction(text: str, prefixes, exclude=()) -> bool:
    t = text.strip().lower().lstrip("*_>\"' ").replace("’", "'")
    if any(t.startswith(p) for p in exclude):
        return False
    return any(t.startswith(p) for p in prefixes)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def build(cfg: dict, claude_dir: Path, since: datetime, until: datetime, label: str) -> dict:
    h = cfg["heuristics"]
    stats: Counter = Counter()
    seen: set = set()
    sessions = []
    for path in transcripts.iter_transcripts(claude_dir):
        s = transcripts.parse_file(path, cfg, stats, seen)
        if s is not None:
            sessions.append(s)

    excluded: Counter = Counter()
    versions: Counter = Counter()

    # Automated sessions: templated first prompts (e.g. a hook running `claude -p`).
    firsts = Counter(_norm(s.first_prompt) for s in sessions if not s.is_subagent and s.first_prompt)
    auto_prefixes = [p.lower() for p in h["automation_prompt_prefixes"]]
    sub_mode = cfg["sources"]["include_subagents"]

    kept = []
    for s in sessions:
        versions.update(s.versions)
        if not project_allowed(s.cwd, cfg["projects"]):
            excluded["project_filter"] += 1
            continue
        if s.is_subagent:
            if sub_mode == "exclude":
                excluded["subagent"] += 1
                continue
        else:
            fp = _norm(s.first_prompt)
            if fp and (firsts[fp] >= h["template_session_threshold"] or any(fp.startswith(p) for p in auto_prefixes)):
                excluded["automated"] += 1
                continue
        kept.append(s)

    out_sessions = []
    skill_usage: Counter = Counter()
    bang_events = []
    for s in kept:
        turns = []
        prev = None
        for t in s.turns:
            if t.kind == "prompt" and is_correction(t.text, h["correction_prefixes"], h["correction_exclude_prefixes"]):
                t.correction = True
                if prev is not None:
                    prev.followed_by_correction = True
            prev = t
        for t in s.turns:
            if t.ts is None or not (since <= t.ts < until):
                continue
            for lab in t.tools:
                if lab.startswith("Skill:"):
                    skill_usage[lab[6:]] += 1
            if t.slash:
                skill_usage["/" + t.slash] += 1
            turns.append({
                "ts": _iso(t.ts),
                "kind": t.kind,
                "slash": t.slash,
                "text": t.text[:PROMPT_CHARS],
                "tools": t.tools,
                "errors": t.errors,
                "correction": t.correction,
                "followed_by_correction": t.followed_by_correction,
            })
        for ts, cmd in s.bang:
            if ts and since <= ts < until:
                bang_events.append((ts, cmd))
        if turns:
            out_sessions.append({
                "id": s.id,
                "project": _tilde(s.cwd),
                "subagent": s.is_subagent,
                "turns": turns,
            })

    # Shell: history adapter and `!` commands typed inside Claude Code sessions.
    adapter, hist, dropped, note = shell.read_history(cfg["sources"]["shell"])
    sub_tools = set(h["subcommand_tools"])
    shell_events = [
        {"ts": _iso(ts), "head": transcripts.bash_head(cmd, sub_tools), "source": adapter}
        for ts, cmd in hist if since <= ts < until
    ] + [
        {"ts": _iso(ts), "head": transcripts.bash_head(cmd, sub_tools), "source": "claude-bang"}
        for ts, cmd in bang_events
    ]
    shell_events.sort(key=lambda e: e["ts"])

    project_dirs = sorted({s.cwd for s in kept if s.cwd and not s.is_subagent})
    inv = inventory.snapshot(claude_dir, project_dirs)

    digest = {
        "schema": 1,
        "tool_version": __version__,
        "scope": {"account_label": cfg["account_label"], "host_id": cfg["host_id"]},
        "label": label,
        "window": {"since": _iso(since), "until": _iso(until)},
        "generated_at": _iso(datetime.now(timezone.utc)),
        "coverage": {
            "transcripts": "on",
            "prompt_hook": "not yet installed (phase 2)",
            "subagents": sub_mode,
            "shell": {"adapter": adapter, "status": note, "kept": len(hist), "dropped_no_timestamp": dropped},
            "analysis_mode": cfg["analysis"]["mode"],
        },
        "claude_versions": dict(versions.most_common()),
        "skipped_records": dict(stats.most_common()),
        "excluded_sessions": dict(excluded),
        "sessions": out_sessions,
        "shell": shell_events,
        "skill_usage": dict(skill_usage.most_common()),
        "inventory": inv,
    }
    r = Redactor(cfg["redaction"]["extra_patterns"])
    digest = r.walk(digest, skip_keys=frozenset({"scope", "window", "generated_at", "claude_versions", "skipped_records"}))
    digest["redactions"] = dict(r.counts)
    return digest


def window(cfg: dict, since: str | None, until: str | None):
    now = datetime.now(timezone.utc)
    end = datetime.fromisoformat(until).replace(tzinfo=timezone.utc) if until else now
    if since:
        start = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
        label = f"range-{start:%Y%m%d}-{end:%Y%m%d}"
    else:
        start = end - timedelta(days=cfg["window_days"])
        iso = end.isocalendar()
        label = f"{iso[0]}W{iso[1]:02d}"
    return start, end, label
