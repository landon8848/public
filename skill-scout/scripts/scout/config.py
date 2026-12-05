"""Host config: load, validate, defaults. See SPEC.md §6."""
from __future__ import annotations

import copy
import json
import os
import re
import socket
from pathlib import Path

SCHEMA = 1
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

DEFAULTS: dict = {
    "schema": SCHEMA,
    "account_label": None,
    "host_id": "auto",
    "egress": "none",
    "analysis": {"mode": "local", "model": "sonnet", "max_cost_usd": 1.0},
    "window_days": 7,
    "sources": {
        "transcripts": True,
        "include_subagents": "tagged",
        "prompt_hook": True,
        "shell": {"adapter": "auto", "path": None},
    },
    "projects": {"include": ["*"], "exclude": []},
    "redaction": {"extra_patterns": []},
    "heuristics": {
        "min_occurrences": 3,
        "min_days": 2,
        "min_sessions": 2,
        "ngram_min": 3,
        "ngram_max": 6,
        "burst_gap_minutes": 5,
        "prompt_cluster_threshold": 0.6,
        "generic_labels": [
            "Read:*", "Edit:*", "Write:*", "MultiEdit:*", "Grep", "Glob", "WebSearch", "WebFetch",
            "Bash:grep", "Bash:rg", "Bash:sed", "Bash:awk", "Bash:cat", "Bash:head", "Bash:tail", "Bash:ls",
            "Bash:find", "Bash:cd", "Bash:echo", "Bash:wc", "Bash:sort", "Bash:jq", "Bash:sh", "Bash:diff",
            "Bash:python3", "Bash:python", "Bash:mkdir", "Bash:cp", "Bash:mv", "Bash:rm", "Bash:stat", "Bash:file",
            "AskUserQuestion",
        ],
        "shell_ignore": ["ls", "ll", "la", "l", "cd", "clear", "exit", "pwd", "history", "z", "sh"],
        "correction_exclude_prefixes": [
            "no worries", "no problem", "no rush", "no, that's fine", "no, that's good", "no that's fine",
            "nope, all good", "nope all good", "nope, i got it", "nope i got it", "no, all good", "don't worry",
        ],
        "known_record_types": [
            "attachment", "api-request", "api-request-blob", "api-request-shape", "last-prompt", "system",
            "mode", "permission-mode", "custom-title", "queue-operation", "agent-name", "ai-title", "atis-latch",
            "bridge-session", "file-history-snapshot", "file-history-delta", "agent-setting", "relocated",
            "data-flow-records", "data-flow-incomplete", "worktree-state", "session-owner", "frame-link",
            "tools-used", "artifact-autoreact-ledger", "artifact-comment-monitor", "cost-state", "derived-from",
            "started", "result", "history-suppression", "launched", "summary",
        ],
        "template_session_threshold": 3,
        "automation_prompt_prefixes": [],
        "correction_prefixes": [
            "no,", "no ", "nope", "wrong", "that's wrong", "thats wrong", "that's not",
            "that isn't", "not what", "i said", "i asked", "stop", "don't", "dont ",
            "undo", "revert", "actually,", "wait,", "again,", "you missed", "you forgot",
        ],
        "subcommand_tools": [
            "git", "kubectl", "helm", "docker", "podman", "tofu", "terraform", "op", "gh",
            "brew", "systemctl", "launchctl", "npm", "pnpm", "yarn", "uv", "pip", "pip3",
            "cargo", "go", "make", "tailscale", "claude", "ha", "argocd", "vault", "tmux",
            "defaults", "qm", "pct", "ansible-galaxy", "flux", "k0s",
        ],
        "ignore_tools": [
            "ToolSearch", "TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet",
            "TaskStop", "ReadNotifications", "mcp:ccd_turn:*", "mcp:ccd_session:mark_chapter",
        ],
    },
    "schedule": {"kind": "auto", "weekday": 0, "hour": 18},
    "notify": "auto",
    "capture_retention_days": 90,
}

EGRESS = ("none", "anthropic-via-claude-cli")
MODES = ("local", "remote")
SUBAGENTS = ("tagged", "include", "exclude")


class ConfigError(Exception):
    pass


def claude_dir() -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def scout_home() -> Path:
    env = os.environ.get("SKILL_SCOUT_HOME")
    return Path(env).expanduser() if env else claude_dir() / "skill-scout"


def config_path() -> Path:
    return scout_home() / "config.json"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def auto_host_id() -> str:
    name = socket.gethostname().split(".")[0].lower()
    name = re.sub(r"[^a-z0-9-]", "-", name).strip("-")
    return name or "host"


def validate(cfg: dict) -> dict:
    if cfg.get("schema") != SCHEMA:
        raise ConfigError(f"unsupported config schema {cfg.get('schema')!r} (expected {SCHEMA})")
    label = cfg.get("account_label")
    if not label or not isinstance(label, str) or not LABEL_RE.match(label):
        raise ConfigError(
            "account_label is required: 1-40 chars of lowercase letters, digits, hyphens "
            "(a tag like 'personal' or 'work-acme', never an email)"
        )
    if cfg["host_id"] == "auto":
        cfg["host_id"] = auto_host_id()
    if not LABEL_RE.match(cfg["host_id"]):
        raise ConfigError("host_id must be lowercase letters, digits, hyphens")
    if cfg["egress"] not in EGRESS:
        raise ConfigError(f"egress must be one of {EGRESS}")
    mode = cfg["analysis"]["mode"]
    if mode not in MODES:
        raise ConfigError(f"analysis.mode must be one of {MODES}")
    if mode == "remote" and cfg["egress"] == "none":
        raise ConfigError("analysis.mode 'remote' requires egress 'anthropic-via-claude-cli' (refusing to downgrade silently)")
    if cfg["sources"]["include_subagents"] not in SUBAGENTS:
        raise ConfigError(f"sources.include_subagents must be one of {SUBAGENTS}")
    return cfg


def load(path: Path | None = None) -> dict:
    p = path or config_path()
    if not p.exists():
        raise ConfigError(f"no config at {p}; run: run.py init --account-label <label>")
    raw = json.loads(p.read_text())
    return validate(_merge(DEFAULTS, raw))


def from_dict(raw: dict) -> dict:
    """Build a validated config from a partial dict (tests, init)."""
    return validate(_merge(DEFAULTS, raw))


def ensure_private_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def write_private(p: Path, text: str) -> None:
    ensure_private_dir(p.parent)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
