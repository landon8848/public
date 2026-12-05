# skill-scout

Finds recurring Claude Code workflows that would make good skills, from the transcripts Claude Code already writes. Design: [SPEC.md](SPEC.md).

Status: phase 1. Extractor and local-mode (no LLM) report, run by hand. The capture hook (phase 2), scheduler (phase 3) and remote analysis are not built yet.

## Use

Requires Python ≥ 3.9 (stdlib only).

```bash
python3 -I scripts/run.py init --account-label personal      # writes $CLAUDE_CONFIG_DIR/skill-scout/config.json, then runs check
python3 -I scripts/run.py check                              # prerequisites; never changes anything
python3 -I scripts/run.py run --since 2026-08-01             # backfill: digest and report
python3 -I scripts/run.py run                                # last window_days (default 7)
```

Output lives under `${CLAUDE_CONFIG_DIR:-~/.claude}/skill-scout/{digests,reports}/<account>/<host>/` (mode 700/600). Nothing leaves the machine in local mode.

Tune detection in `config.json` under `heuristics` (thresholds, generic tools, correction phrases, automation prompt prefixes, project excludes); defaults live in `scripts/scout/config.py`.

## Test

```bash
python3 -I -m unittest discover -s tests -v
```

Covers acceptance criteria AC2 (account isolation), AC3 (no network), AC4 (redaction), AC5 (schema drift) and AC7 (evidence resolves).
