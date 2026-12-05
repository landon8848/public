"""Snapshot of skills and commands visible to this host: name and description only.

Sources: user skills (~/.claude/skills, including synced sub-folders), *installed*
plugins (plugins/installed_plugins.json, not the whole marketplace catalog), and
project .claude/ folders for projects seen in the window.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

FM_RE = re.compile(r"^---\s*\n(.*?)\n---", re.S)


def _frontmatter(path: Path) -> dict:
    try:
        head = path.read_text(errors="replace")[:6000]
    except OSError:
        return {}
    m = FM_RE.match(head)
    if not m:
        return {}
    out = {}
    for key in ("name", "description"):
        km = re.search(rf"^{key}:\s*(.*)$", m.group(1), re.M)
        if km:
            out[key] = km.group(1).strip().strip("'\"")
    return out


def _installed_plugins(claude_dir: Path):
    """Yield (plugin_name, install_path, enabled) for installed plugins."""
    reg = claude_dir / "plugins" / "installed_plugins.json"
    try:
        data = json.loads(reg.read_text())
    except (OSError, ValueError):
        return
    plugins = data.get("plugins", data) if isinstance(data, dict) else {}
    try:
        enabled_map = json.loads((claude_dir / "settings.json").read_text()).get("enabledPlugins") or {}
    except (OSError, ValueError):
        enabled_map = {}
    for key, entries in plugins.items():
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list) or not entries:
            continue
        latest = max(entries, key=lambda e: str(e.get("lastUpdated") or e.get("installedAt") or ""))
        path = latest.get("installPath")
        if not path:
            continue
        yield key.split("@", 1)[0], Path(path), enabled_map.get(key)


def snapshot(claude_dir: Path, project_dirs=()) -> list:
    found: dict = {}

    def add(name, desc, source, enabled=None):
        if not name:
            return
        found.setdefault((source, name), {"name": name, "description": (desc or "")[:300], "source": source,
                                          "enabled": enabled})

    user = claude_dir / "skills"
    if user.is_dir():
        for p in sorted(user.rglob("SKILL.md")):
            rel = p.relative_to(user).parts
            if any(part.startswith(".") for part in rel) or len(rel) > 4:
                continue
            fm = _frontmatter(p)
            add(fm.get("name") or p.parent.name, fm.get("description"), "synced" if rel[0] == "synced" else "user")
    for plugin, root, enabled in _installed_plugins(claude_dir):
        if not root.is_dir():
            continue
        for p in sorted(root.glob("skills/*/SKILL.md")):
            fm = _frontmatter(p)
            add(f"{plugin}:{fm.get('name') or p.parent.name}", fm.get("description"), f"plugin:{plugin}", enabled)
        for p in sorted(root.glob("commands/*.md")):
            fm = _frontmatter(p)
            add(f"{plugin}:{p.stem}", fm.get("description"), f"plugin:{plugin}", enabled)
    for d in project_dirs:
        root = Path(d) / ".claude"
        if not root.is_dir():
            continue
        for p in sorted(root.glob("skills/*/SKILL.md")):
            fm = _frontmatter(p)
            add(fm.get("name") or p.parent.name, fm.get("description"), "project")
        for p in sorted(root.glob("commands/*.md")):
            fm = _frontmatter(p)
            add(p.stem, fm.get("description"), "project")
    return sorted(found.values(), key=lambda x: (x["source"], x["name"]))
