# skill-scout spec

Status: phase 1 implemented (extractor, local-mode report). Capture hook, scheduler, ledger, merge and remote analysis are design only.

skill-scout passively collects how you work with Claude Code (and optionally your shell), then reports recurring workflows that would make good skills. Most of the work runs without an LLM. It is packaged as a Claude Code plugin and behaves the same on any machine and any account. Everything specific to a machine or account lives in one config file (§6).

---

## 1. Problem

Some repeated work patterns would make good Claude Code skills, but nobody notices them because the evidence is spread across many sessions, machines and shell histories. The known patterns already have skills. The goal is to find the ones that don't, without manual observation, and without moving data across account boundaries.

## 2. Goals / non-goals

**Goals**
- G1. Passive capture with zero per-turn LLM cost.
- G2. A periodic, ranked report of **skill candidates**, each with evidence (session refs, dates, frequency, examples).
- G3. Each candidate classified against the installed skill inventory: `NEW` / `EXTENDS <skill>` / `COVERED-UNUSED <skill>`.
- G4. Remembered decisions, so rejected candidates stay gone.
- G5. **Portable:** install the same artifact on macOS or Linux, under any Claude account, and adjust only the config file.
- G6. **Account isolation:** data from one account never feeds another account's analysis or reports.

**Non-goals**
- Generating or installing skills automatically. The report proposes; a human decides.
- A long-running observer agent.
- Activity outside the terminal (GUI apps, browser).
- Moving data between machines. The tool reads and writes files; how files are synced is the user's choice (§9).
- First-class native Windows support in v1. WSL is supported; native Windows is best-effort (§11).

## 3. Concepts

| Term | Meaning |
|---|---|
| **Host** | One machine plus one Claude config directory (`$CLAUDE_CONFIG_DIR`, default `~/.claude`) |
| **Account label** | A human-chosen tag for the Claude account the host runs under (e.g. `personal`, `work-acme`). Every artifact is stamped with it. It must never be an email or any other identifier |
| **Scope** | `(account_label, host_id)`. The unit for capture, digests and reports |
| **Digest** | Compact, redacted, deterministic summary of a time window for one scope. The only thing that can leave the host |
| **Egress** | Sending a digest to a model API. Off by default (§7) |

## 4. Architecture

```
 CAPTURE (always on, no LLM)        EXTRACT (scheduled, no LLM)          ANALYZE (scheduled)                 REVIEW
 transcripts (built in) ─┐
 prompt hook ────────────┼──► extract ──► digest.json ──┬─► local mode: rank n-grams ──► report.md ──► ledger
 shell history adapter ──┘   (redacts)   (stamped with   └─► remote mode: claude -p ───┘   (per scope)   (per account)
                                          scope)              (only if egress allowed)
                                                ▲
                                     skill inventory and ledger
```

## 5. Packaging: Claude Code plugin

```
skill-scout/
├── .claude-plugin/plugin.json
├── hooks/hooks.json               # UserPromptSubmit → scripts/capture.py
├── commands/
│   ├── skill-scout-init.md        # interactive config creation (§6)
│   ├── skill-scout-run.md         # run extract (+ analyze) now
│   └── skill-scout-review.md      # walk the latest report, write ledger decisions
├── scripts/
│   ├── capture.py                 # hook body
│   ├── extract.py                 # §8.2
│   ├── analyze.py                 # §8.3, wraps claude -p in remote mode
│   ├── merge.py                   # §9, same-account digests only
│   ├── history/{zsh,bash,fish,atuin}.py   # shell adapters
│   └── run.py                     # entry point used by schedulers
├── scheduler/
│   ├── launchd.plist.tmpl         # macOS
│   ├── systemd.{service,timer}.tmpl  # Linux
│   └── cron.tmpl                  # fallback
├── prompts/analyze.md             # fixed analyzer prompt, versioned
└── SPEC.md
```

- Hook commands reference `${CLAUDE_PLUGIN_ROOT}`; nothing uses absolute paths.
- Runtime: **Python ≥ 3.9, stdlib only**, so the macOS system Python is enough. Every script runs as `python3 -I`. No pip and no venv.
- Distribution: the plugin directory is a single-plugin marketplace (`.claude-plugin/marketplace.json`). Install with `/plugin marketplace add <path or git URL>`, then `/plugin install skill-scout`.
- Hosts that must not pull from a personal source (work machines, managed accounts with marketplace allowlists) install from a tagged release archive with a SHA-256, vetted and placed by the user, or from an org-approved marketplace. A work host never takes a network dependency on personal infrastructure.
- Releases are semver tags. The plugin's `version` matches the tag, and `init` prints the installed version in the report header.
- Installing on a new host means: install the plugin → `/skill-scout-init` → install the scheduler unit.

## 6. Host config

Path: `$SCOUT_HOME/config.json`, where `SCOUT_HOME = ${CLAUDE_CONFIG_DIR:-~/.claude}/skill-scout`. The config format is JSON (no TOML parser before Python 3.11).

```json
{
  "schema": 1,
  "account_label": "personal",
  "host_id": "auto",
  "egress": "none",
  "analysis": { "mode": "local", "model": "sonnet", "max_cost_usd": 1.0 },
  "window_days": 7,
  "sources": {
    "transcripts": true,
    "include_subagents": "tagged",
    "prompt_hook": true,
    "shell": { "adapter": "auto", "path": null }
  },
  "projects": { "include": ["*"], "exclude": [] },
  "redaction": { "extra_patterns": [] },
  "schedule": { "kind": "auto", "weekday": 0, "hour": 18 },
  "notify": "auto"
}
```

| Key | Rules |
|---|---|
| `account_label` | **Required, no default.** `init` asks for it. `run` refuses to start without it. Allowed characters `[a-z0-9-]` |
| `host_id` | `auto` = hostname, lowercased |
| `egress` | `none` (default) \| `anthropic-via-claude-cli`. Only the second permits remote analysis |
| `analysis.mode` | `local` (default) \| `remote`. `remote` with `egress: none` is a config error, not a silent downgrade |
| `projects.exclude` | Globs matched against the transcript `cwd`. Excluded projects never enter the digest |
| `shell.adapter` | `auto` detects from `$SHELL`; or `zsh`/`bash`/`fish`/`atuin`/`off` |
| `schedule.kind` | `auto` → launchd on macOS, systemd user timer on Linux if available, else cron; or `none` (manual only) |
| `notify` | `auto` → `osascript` on macOS, `notify-send` on Linux, else no notification |

`init` also verifies the prerequisites in §10 and prints any fixes needed. It never edits shell rc files or `settings.json` itself; it shows the exact lines to add.

## 7. Account isolation and egress

- **I1. Everything carries its scope.** Every capture line, digest, report and ledger entry records `account_label` and `host_id`.
- **I2. No pooling across accounts.** `merge` and `analyze` reject any input whose `account_label` differs from the host config. This is enforced in code, not left to convention.
- **I3. Egress is opt-in, per host.** On a fresh install nothing leaves the machine. `local` mode still produces a useful report (§8.3).
- **I4. When egress is enabled, remote analysis uses the account the host is logged into,** via `claude -p`. skill-scout never holds API keys or tokens of its own.
- **I5. Remote analysis runs with no tools beyond Read** and with no MCP servers: `--allowedTools Read --strict-mcp-config --mcp-config <empty>`. It only ever sees the digest, never raw transcripts.
- **I6. Org policy wins.** If managed settings disable user hooks or headless runs, skill-scout degrades (transcripts-only, local mode) and says so in the report header. It never tries to work around the policy.
- **Guidance for work accounts:** use their own `account_label`, keep `egress: none` unless the org's policy allows sending session summaries to its own Claude tenant, and never point `merge` at a personal account's digests.

## 8. Components

### 8.1 Capture
**Prompt hook** (`UserPromptSubmit` → `capture.py`): appends `{v, ts, scope, session_id, project, prompt[:2KB], slash_command?}` to `$SCOUT_HOME/capture/prompts-YYYY-MM.jsonl`.
- Must: run in under 100 ms (budget includes Python startup), always exit 0, write nothing to stdout, append atomically (`O_APPEND` with a single write of at most `PIPE_BUF`, or a lock file).
- It coexists with other `UserPromptSubmit` hooks the user has. Plugin hooks merge with user hooks; it never edits the user's `settings.json`.
- Records `project` as the cwd **after** applying `projects.exclude`. An excluded cwd writes nothing at all.

**Transcripts**: read in place from `$CLAUDE_CONFIG_DIR/projects/**.jsonl`. Retention is controlled by Claude Code's `cleanupPeriodDays`; see §10.

**Shell history**: adapters normalise to `{ts, cmd, cwd?}`.
| Adapter | Timestamps require | cwd |
|---|---|---|
| zsh | `setopt EXTENDED_HISTORY` | no |
| bash | `HISTTIMEFORMAT` set and `histappend` | no |
| fish | built in | no |
| atuin | built in (reads its SQLite read-only) | yes |
Lines without timestamps are counted and dropped, never guessed. A leading-space command (`HIST_IGNORE_SPACE` / `ignorespace`) stays out of history and is the user's escape hatch.

### 8.2 Extract (deterministic)
Input: the window (`window_days`, or `--since` for backfill). Output: `$SCOUT_HOME/digests/<account>/<host>/digest-YYYY-Www.json`.
1. **Prompts**: user-typed only. Drop tool results, hook output, system-reminder and pasted-content blocks. Keep ts, project and the first 500 chars.
2. **Tool sequences**: per turn, tool names, with Bash reduced to its command head (first one or two tokens and the subcommand), MCP tools reduced to `server:tool`, and file paths reduced to extension or project-relative directory. Emit counts of the 3- to 6-grams across sessions.
3. **Corrections**: user prompts within 2 turns of an assistant turn that match configurable correction heuristics.
4. **Shell bursts**: commands grouped by gap (under 5 min), then n-grams.
5. **Skill usage**: invocation counts for each installed skill.
6. **Inventory snapshot**: name and description of every skill visible to this host: user skills, enabled plugin skills, and project `.claude/skills/` for projects in the window.
7. **Redaction (last step, mandatory)**: built-in patterns (common token prefixes, JWTs, PEM blocks, `op://`/`vault:` references, long high-entropy strings, the value after `password|token|secret|key=`), plus `redaction.extra_patterns`. Counts of redactions go into the digest header.

Robustness: the transcript schema is an internal Claude Code format and changes between versions. Unknown record types are counted and skipped, never fatal. The digest header records the Claude Code versions seen and the skip counts, so drift shows up.

### 8.3 Analyze
- **Local mode (default):** a deterministic ranking. Keep n-grams and prompt clusters (normalised token-set similarity) with **≥3 occurrences on ≥2 distinct days**. Score them (below), match them to the inventory by keyword overlap, and render the report. No candidate names or skill shapes; just evidence.
- **Remote mode:** `claude -p --model <analysis.model>` with `prompts/analyze.md`, the digest, the inventory and the ledger. Adds clustering by meaning, candidate names, a draft skill shape and the classification. Stops if the estimated cost exceeds `max_cost_usd` (digest size × the model's rate).
- **Score** (the same in both modes, defined in code): `frequency × median steps × (1 + correction rate + error rate)`. The rates are fractions of occurrences, not absolute counts, so one noisy session can't dominate.
- **Generic-mechanics filter:** sequences made only of generic tools (read/edit/grep/web, configurable as `heuristics.generic_labels`) are listed separately, not as candidates. Without it, a backfill's top candidates were all "grep → Read → Edit".
- **Local-mode classification** is `NEW` or `RELATED <skill>` (keyword overlap), flagged when the related plugin is installed but disabled. `EXTENDS` and `COVERED-UNUSED` need semantic judgement, so they are remote-mode only.
- **Automated sessions** (for example, a hook that runs `claude -p`) are excluded when the same first prompt starts ≥3 sessions (`template_session_threshold`). Entrypoint alone is not reliable: desktop-hosted automation records as `claude-desktop`.

### 8.4 Report
`$SCOUT_HOME/reports/<account>/<host>/report-YYYY-Www.md`. The header shows the scope, window, mode, source coverage (what was on, off or degraded), the Claude Code versions seen, and redaction counts. Each candidate:
```
### SC-<account>-<YYYYWww>-NN · <name>      score N · NEW | EXTENDS <skill> | COVERED-UNUSED <skill>
Pattern / Evidence (N occ, D days, projects, 3+ session refs) / Typical steps / Skill shape* / Why not covered*
                                                                         * remote mode only
```
Then: the skill usage table, shell-only patterns, and corrections that suggest a CLAUDE.md or memory rule rather than a skill.

### 8.5 Ledger
`$SCOUT_HOME/ledger/<account>.json`: one file per **account**, not per host, so it can be synced between machines on the same account. `{id: {decision: accept|reject|defer, note, date, host}}`. Rejected candidates are suppressed; accepted ones are marked "in progress"; deferred ones resurface only if their score goes up. Candidates are matched to past decisions by their evidence signature (top n-grams), not only by ID, because IDs differ across hosts.

### 8.6 Scheduler
`run.py` is the single entry point: extract → analyze → notify. Scheduler templates are rendered by `/skill-scout-init` and installed by the user (one command printed for them). They run as the user, never root. Missed runs (laptop asleep) catch up on next wake (launchd `StartCalendarInterval` and systemd `Persistent=true` both do this; with cron, the next window simply covers the gap).

## 9. Multiple machines (same account)
- Each host writes its own digests and reports.
- **Combining is opt-in:** `merge.py <digest>...` produces an account-level digest and report from digests that share `account_label`. Any mismatch aborts the merge (I2).
- Transport is out of scope: Syncthing, a git repo, rsync, or a shared folder. Only `digests/` and `ledger/` are meant to be synced. `capture/` (raw prompts) stays on the host.

## 10. Prerequisites (checked by `init`; never applied automatically)
| Check | Why | Suggested fix |
|---|---|---|
| `cleanupPeriodDays` ≥ 90 | Default cleanup deletes transcripts, which are the dataset | Add it to the user `settings.json` |
| Shell timestamps | Untimestamped shell history can't be put in a window | Adapter-specific line from §8.1 |
| `python3` ≥ 3.9 | Runtime | OS package |
| `claude` on `PATH` for the scheduler's environment | Only needed in remote mode | Absolute path in the rendered unit |
| Hooks allowed by managed settings | I6 | None. Report it as degraded |

## 11. Platform support
| Platform | Status |
|---|---|
| macOS 13+ | First-class (launchd, osascript notify) |
| Linux (systemd user session) | First-class |
| Linux without systemd / containers | Supported via cron or `schedule.kind: none` |
| WSL | Supported as Linux. Reads the WSL-side Claude config only |
| Native Windows | Best-effort: capture and extract are expected to work; there is no scheduler template in v1 (Task Scheduler is the v2 candidate) |

## 12. Data at rest and removal
- `$SCOUT_HOME` is created with mode 700; files with 600.
- `capture/` keeps a rolling `capture_retention_days` (default 90). Digests and reports are kept until deleted.
- Uninstall: remove the plugin, remove the scheduler unit (`init --print-uninstall` gives the exact commands), then `rm -rf $SCOUT_HOME`.

## 13. Rollout (per host)
| Phase | Work | Done when |
|---|---|---|
| 0 | Install the plugin, `/skill-scout-init`, apply prerequisite fixes | `init` reports all checks green or explicitly degraded |
| 1 | `run --since <oldest transcript>` backfill, local mode; remote mode if egress allowed | First report reviewed, ledger has decisions |
| 2 | Leave the capture hook on | 3 days of capture with no visible latency and nothing added to context |
| 3 | Install the scheduler | Two consecutive scheduled reports; the second respects the ledger |
| 4 (opt) | Second host on the same account, then `merge` | Merged report deduplicates the same pattern across hosts |

## 14. Acceptance criteria
- AC1. **Portability:** the same plugin commit installs and completes phase 1 on one macOS host and one Linux host with **only** `config.json` differing.
- AC2. **Isolation:** `merge`/`analyze` given a digest with a different `account_label` exit non-zero and write nothing.
- AC3. **Egress default:** on a fresh install with `egress: none`, a full run makes no network connections (verified with the network disabled, or by checking that no `claude` process is spawned).
- AC4. **Redaction:** a fixture transcript containing seeded secrets produces a digest in which none of them appear.
- AC5. **Schema drift:** a fixture with unknown record types and missing fields produces a digest, with non-zero skip counts in the header.
- AC6. **Hook safety:** with the hook installed, prompts show no added context, and p95 hook time is under 100 ms over 100 prompts.
- AC7. **Evidence:** every candidate's session refs resolve to transcript files on the host that produced it.

## 15. Open questions
1. Default `analysis.model` for remote mode (Sonnet vs Opus for backfills).
2. Whether subagent transcripts count toward scoring or are only reported (default: `tagged`, reported separately).
3. Whether to ship an optional HTML view of the report (phone reading) or stay markdown-only.

