"""Parse Claude Code transcript JSONL into sessions of turns.

The transcript format is internal to Claude Code and changes between versions
(SPEC §8.2 Robustness). Everything here is defensive: unknown record types and
malformed records are counted and skipped, never fatal.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SKIP_PREFIXES = (
    "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>",
    "<bash-stdout>", "<bash-stderr>", "<task-notification>", "<system-reminder>",
    "[Request interrupted", "[Workflow harness",
)
CMD_NAME_RE = re.compile(r"<command-name>/?([^<\s]+)\s*</command-name>")
CMD_MSG_RE = re.compile(r"<command-message>([^<\s]+)")
CMD_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.S)
BANG_RE = re.compile(r"<bash-input>(.*?)</bash-input>", re.S)
STRIP_RE = re.compile(
    r"<system-reminder>.*?</system-reminder>|<pasted_content\b[^>]*>.*?</pasted_content[^>]*>",
    re.S,
)
FLAGS_WITH_ARG = {"-C", "-n", "--namespace", "-c", "--context", "--kubeconfig", "-f", "-o", "-p", "--profile"}
WRAPPERS = {"sudo", "time", "env", "command", "exec", "nohup", "caffeinate"}
PRELUDE = {"cd", "export", "set", "source", ".", "echo", "printf", "true", ":", "sleep", "unset", "mkdir",
           "for", "while", "until", "if", "done", "fi", "esac", "}", ")"}


def parse_ts(s) -> datetime | None:
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def bash_head(cmd: str, subcommand_tools) -> str:
    """Reduce a shell command line to its command head, e.g. 'kubectl get'."""
    if not isinstance(cmd, str) or not cmd.strip():
        return "sh"
    body = cmd.strip().split("<<", 1)[0]  # ignore heredoc bodies
    segs = [s for s in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", body) if s.strip() and not s.strip().startswith("#")]
    chosen = None
    for i, seg in enumerate(segs):
        toks = seg.split()
        while toks and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]) or toks[0] in WRAPPERS or toks[0] in ("do", "then", "else", "{", "(")):
            toks = toks[1:]
        if not toks:
            continue
        t0 = os.path.basename(toks[0].strip("'\"()"))
        if t0 in PRELUDE and i < len(segs) - 1:
            continue
        chosen = (t0, toks[1:])
        break
    if chosen is None:
        return "sh"
    t0, rest = chosen
    if t0 in subcommand_tools:
        skip = False
        for tok in rest:
            if skip:
                skip = False
                continue
            if tok.startswith("-"):
                skip = tok in FLAGS_WITH_ARG
                continue
            if re.match(r"^[a-z][a-z0-9-]*$", tok):
                return f"{t0} {tok}"
            break
    return t0 or "sh"


def tool_label(name: str, inp, subcommand_tools) -> str:
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash":
        return "Bash:" + bash_head(inp.get("command", ""), subcommand_tools)
    if name.startswith("mcp__"):
        parts = name.split("__")
        server = parts[1] if len(parts) > 1 else "?"
        tool = "__".join(parts[2:]) or "?"
        if re.match(r"^[0-9a-f]{8}-", server):
            server = server[:8]
        return f"mcp:{server}:{tool}"
    if name == "Skill":
        return "Skill:" + str(inp.get("skill", "?"))
    if name in ("Agent", "Task"):
        return "Agent:" + str(inp.get("subagent_type") or "general")
    if name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        p = inp.get("file_path") or inp.get("notebook_path") or ""
        ext = os.path.splitext(str(p))[1].lower() or "(noext)"
        return f"{name}:{ext}"
    return name


def ignored(label: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(label, p) for p in patterns)


@dataclass
class Turn:
    ts: datetime | None
    kind: str  # prompt | slash | resume
    text: str = ""
    slash: str | None = None
    tools: list = field(default_factory=list)
    errors: int = 0
    correction: bool = False
    followed_by_correction: bool = False


@dataclass
class Session:
    id: str
    path: str
    cwd: str | None = None
    is_subagent: bool = False
    turns: list = field(default_factory=list)
    bang: list = field(default_factory=list)  # (ts, cmd)
    versions: Counter = field(default_factory=Counter)

    @property
    def first_prompt(self) -> str:
        for t in self.turns:
            if t.kind == "prompt":
                return t.text
        return ""


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def parse_file(path: Path, cfg: dict, stats: Counter, seen_uuids: set) -> Session | None:
    h = cfg["heuristics"]
    sub_tools = set(h["subcommand_tools"])
    known_types = set(h["known_record_types"])
    is_sub = "subagents" in path.parts or path.name.startswith("agent-")
    sess = Session(id=path.stem, path=str(path), is_subagent=is_sub)
    current: Turn | None = None
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        stats["_unreadable_file"] += 1
        return None
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                stats["_bad_json"] += 1
                continue
            if not isinstance(r, dict):
                stats["_malformed"] += 1
                continue
            rtype = r.get("type")
            if rtype not in ("user", "assistant"):
                if rtype in known_types:
                    stats["_known_non_message"] += 1
                else:
                    stats[f"type:{rtype}"] += 1
                continue
            uid = r.get("uuid")
            if uid:
                if uid in seen_uuids:
                    stats["_duplicate_uuid"] += 1
                    continue
                seen_uuids.add(uid)
            if r.get("sessionId") and not is_sub:
                sess.id = r["sessionId"]
            if r.get("cwd") and not sess.cwd:
                sess.cwd = r["cwd"]
            if r.get("version"):
                sess.versions[r["version"]] += 1
            msg = r.get("message")
            if not isinstance(msg, dict):
                stats["_malformed"] += 1
                continue
            ts = parse_ts(r.get("timestamp"))
            if r.get("isSidechain") and not is_sub:
                stats["_inline_sidechain"] += 1
                continue

            if rtype == "assistant":
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        label = tool_label(str(b.get("name", "?")), b.get("input"), sub_tools)
                        if ignored(label, h["ignore_tools"]):
                            continue
                        if current is None:
                            current = Turn(ts=ts, kind="resume" if not is_sub else "subagent")
                            sess.turns.append(current)
                        current.tools.append(label)
                continue

            # user record
            content = msg.get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                if current is not None:
                    current.errors += sum(1 for b in content if isinstance(b, dict) and b.get("is_error"))
                continue
            if is_sub:
                continue  # subagent prompts are written by Claude, not the user
            if r.get("isMeta") or r.get("isCompactSummary") or r.get("isVisibleInTranscriptOnly"):
                stats["_meta"] += 1
                continue
            origin = r.get("origin") if isinstance(r.get("origin"), dict) else {}
            if origin.get("kind") not in (None, "human"):
                stats[f"_origin:{origin.get('kind')}"] += 1
                continue
            if r.get("promptSource") == "system":
                stats["_system_prompt"] += 1
                continue
            raw = _text_of(content)
            m = BANG_RE.search(raw)
            if m:
                sess.bang.append((ts, m.group(1).strip()))
                continue
            name = CMD_NAME_RE.search(raw) or CMD_MSG_RE.search(raw)
            if name:
                args = CMD_ARGS_RE.search(raw)
                current = Turn(ts=ts, kind="slash", slash=name.group(1).lstrip("/"),
                               text=(args.group(1).strip() if args else ""))
                sess.turns.append(current)
                continue
            text = STRIP_RE.sub("", raw).strip()
            if not text or text.startswith(SKIP_PREFIXES):
                stats["_non_prompt"] += 1
                continue
            current = Turn(ts=ts, kind="prompt", text=text)
            sess.turns.append(current)
    return sess


def iter_transcripts(claude_dir: Path):
    root = claude_dir / "projects"
    if not root.is_dir():
        return
    yield from sorted(root.rglob("*.jsonl"))
