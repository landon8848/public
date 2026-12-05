"""Render the markdown report (SPEC §8.4)."""
from __future__ import annotations

MAX_CANDIDATES = 25


def _line(s: str, n: int = 110) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def render(digest: dict, result: dict) -> str:
    sc, cov = digest["scope"], digest["coverage"]
    acct, label = sc["account_label"], digest["label"]
    L = []
    L.append(f"# skill-scout report · {acct}/{sc['host_id']} · {label}")
    L.append("")
    L.append(f"- Window: {digest['window']['since']} → {digest['window']['until']}")
    L.append(f"- Mode: **{cov['analysis_mode']}** (no LLM; candidates are evidence, not named skills)" if cov["analysis_mode"] == "local" else f"- Mode: {cov['analysis_mode']}")
    n_turns = sum(len(s["turns"]) for s in digest["sessions"])
    n_main = sum(1 for s in digest["sessions"] if not s["subagent"])
    L.append(f"- Sessions in window: {n_main} main, {len(digest['sessions']) - n_main} subagent · {n_turns} turns")
    L.append(f"- Excluded sessions: {digest['excluded_sessions'] or 'none'}")
    shell = cov["shell"]
    L.append(f"- Coverage: transcripts on · prompt hook: {cov['prompt_hook']} · subagents: {cov['subagents']} · "
             f"shell: {shell['adapter']} ({shell['status']}; {shell['kept']} kept, {shell['dropped_no_timestamp']} dropped for no timestamp)")
    unknown = {k[5:]: v for k, v in digest["skipped_records"].items() if k.startswith("type:")}
    L.append(f"- Claude Code versions seen: {len(digest['claude_versions'])} · "
             f"unknown record types (format drift): {unknown or 'none'}")
    L.append(f"- Redactions: {digest.get('redactions') or 'none'}")
    L.append(f"- skill-scout {digest['tool_version']}")
    L.append("")

    cands = result["candidates"][:MAX_CANDIDATES]
    L.append(f"## Skill candidates ({len(result['candidates'])} found, top {len(cands)})")
    L.append("")
    if not cands:
        L.append("_Nothing met the thresholds in this window._")
    for i, c in enumerate(cands, 1):
        cid = f"SC-{acct}-{label}-{i:02d}"
        if c["kind"] == "tool-sequence":
            title = " → ".join(c["pattern"])
        else:
            title = "prompts about: " + ", ".join(c["pattern"])
        L.append(f"### {cid} · score {c['score']} · {c['classification']}")
        L.append(f"**{c['kind']}:** {_line(title, 200)}")
        L.append("")
        L.append(f"- Evidence: {c['occurrences']} occurrences · {c['days']} days · {c['sessions']} sessions · "
                 f"projects {', '.join(c['projects'])}")
        L.append(f"- Steps (median tool calls, collapsed): {c['steps']} · followed by a correction: {int(c['correction_rate']*100)}% · "
                 f"had tool errors: {int(c['error_rate']*100)}%")
        L.append("- Examples:")
        for e in c["evidence"]:
            L.append(f"  - `{e['session']}` {e['ts'][:10]} {e['project']}: {_line(e['prompt'], 100) or '(no prompt text)'}")
        L.append("")

    L.append("## Skill usage in window")
    L.append("")
    if result["skill_usage"]:
        L.append("| Skill / command | Uses | Installed |")
        L.append("|---|---:|---|")
        for u in result["skill_usage"]:
            L.append(f"| `{u['name']}` | {u['count']} | {'yes' if u['installed'] else 'built-in / not in inventory'} |")
    else:
        L.append("_No skill or slash-command invocations._")
    L.append("")
    unused = result["unused_skills"]
    L.append(f"## Installed but unused in window ({len(unused)})")
    L.append("")
    L.append("These may be **COVERED-UNUSED**. A skill that exists for a pattern above but never triggered has a description problem, not a missing skill.")
    L.append("")
    for s in unused[:60]:
        L.append(f"- `{s['name']}` ({s['source']}): {_line(s['description'], 90)}")
    if len(unused) > 60:
        L.append(f"- … {len(unused) - 60} more")
    L.append("")

    L.append("## Shell-only patterns")
    L.append("")
    if result["shell_patterns"]:
        for p in result["shell_patterns"]:
            L.append(f"- {' → '.join(p['pattern'])} · {p['occurrences']}× over {p['days']} days")
    else:
        L.append(f"_None ({shell['adapter']}: {shell['status']}, {shell['kept']} timestamped commands)._")
    L.append("")

    L.append("## Repeated corrections (candidates for a CLAUDE.md / memory rule, not a skill)")
    L.append("")
    corr = result["corrections"]
    if corr:
        for c in corr[:20]:
            L.append(f"- {c['ts'][:10]} {c['project']} `{c['session'][:8]}`: {_line(c['prompt'], 120)}")
        if len(corr) > 20:
            L.append(f"- … {len(corr) - 20} more")
    else:
        L.append("_None detected._")
    L.append("")

    if result.get("mechanics"):
        L.append("## Generic mechanics (filtered out of candidates)")
        L.append("")
        L.append("Sequences made only of generic tools (read/edit/grep/web). Shown so the filter can be checked, not as skill ideas.")
        L.append("")
        for c in result["mechanics"]:
            L.append(f"- {' → '.join(c['pattern'])} · {c['occurrences']}× · {c['days']} days")
        L.append("")

    if result["subagent_patterns"]:
        L.append("## Subagent patterns (what Claude repeats, tagged separately)")
        L.append("")
        for c in result["subagent_patterns"]:
            L.append(f"- {' → '.join(c['pattern'])} · {c['occurrences']}× · {c['sessions']} subagent runs")
        L.append("")
    return "\n".join(L)
