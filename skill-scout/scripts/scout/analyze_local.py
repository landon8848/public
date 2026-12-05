"""Deterministic local-mode analysis (SPEC §8.3). No network, no LLM."""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .transcripts import ignored

STOP = set("""
a an and are as at be but by can could did do does doing for from had has have how i if in into is it its
just let me my need no not of on or our please should so some than that the their them then there these this
those to up us use using was we were what when where which while who why will with would you your yeah yes ok
okay sure thanks thank also want like get got make go going one now here any all about more out just its i'm
it's that's what's don't can't let's we're you're there's doing check status another pull think see look
know still good right back lets work thing things way bit really well maybe first next how's hey hi can you
""".split())
WORD_RE = re.compile(r"[a-z][a-z0-9_-]{1,}")


class IsolationError(Exception):
    pass


def tokens(text: str) -> set:
    text = re.sub(r"https?://\S+|\[REDACTED:[a-z_0-9]+\]|[~/][\w./-]+", " ", text.lower())
    return {w for w in WORD_RE.findall(text) if w not in STOP}


def collapse(seq):
    out = []
    for x in seq:
        if not out or out[-1] != x:
            out.append(x)
    return out


def _day(ts: str) -> str:
    return ts[:10]


def check_scope(digest: dict, cfg: dict) -> None:
    sc = digest.get("scope") or {}
    if sc.get("account_label") != cfg["account_label"]:
        raise IsolationError(
            f"digest account_label {sc.get('account_label')!r} != host config {cfg['account_label']!r}; refusing (SPEC §7 I2)"
        )


def _evidence(occ, limit=5):
    seen, out = set(), []
    for o in sorted(occ, key=lambda o: o["ts"], reverse=True):
        if o["session"] in seen:
            continue
        seen.add(o["session"])
        out.append(o)
        if len(out) >= limit:
            break
    return out


def _passes(occ, h):
    return (len(occ) >= h["min_occurrences"]
            and len({_day(o["ts"]) for o in occ}) >= h["min_days"]
            and len({o["session"] for o in occ}) >= h["min_sessions"])


def tool_ngrams(digest: dict, h: dict, subagent: bool):
    occ = defaultdict(list)
    for s in digest["sessions"]:
        if s["subagent"] != subagent:
            continue
        for i, t in enumerate(s["turns"]):
            seq = collapse(t["tools"])
            grams = set()
            for n in range(h["ngram_min"], h["ngram_max"] + 1):
                for j in range(len(seq) - n + 1):
                    grams.add(tuple(seq[j:j + n]))
            for g in grams:
                occ[g].append({"session": s["id"], "project": s["project"], "ts": t["ts"], "turn": i,
                               "prompt": t["text"], "correction": t["followed_by_correction"],
                               "errors": t["errors"]})
    kept = {g: o for g, o in occ.items() if _passes(o, h)}
    # keep maximal patterns: drop g if a longer kept pattern containing it covers >=80% of its occurrences
    def contains(big, small):
        n = len(small)
        return any(big[i:i + n] == small for i in range(len(big) - n + 1))
    maximal = {}
    for g, o in kept.items():
        if any(len(b) > len(g) and contains(b, g) and len(kept[b]) >= 0.8 * len(o) for b in kept):
            continue
        maximal[g] = o
    cands = []
    for g, o in maximal.items():
        n = len(o)
        corr = sum(1 for x in o if x["correction"]) / n
        err = sum(1 for x in o if x["errors"]) / n
        cands.append({
            "kind": "tool-sequence",
            "pattern": list(g),
            "occurrences": n,
            "days": len({_day(x["ts"]) for x in o}),
            "sessions": len({x["session"] for x in o}),
            "projects": [p for p, _ in Counter(x["project"] for x in o).most_common(4)],
            "steps": len(g),
            "correction_rate": round(corr, 2),
            "error_rate": round(err, 2),
            "score": round(n * len(g) * (1 + corr + err), 1),
            "evidence": _evidence(o),
            "terms": sorted({w for lab in g for w in WORD_RE.findall(lab.lower().replace(":", " ").replace("_", " "))}),
        })
    return sorted(cands, key=lambda c: -c["score"])


def prompt_clusters(digest: dict, h: dict):
    items = []
    for s in digest["sessions"]:
        if s["subagent"]:
            continue
        for t in s["turns"]:
            if t["kind"] != "prompt":
                continue
            tk = tokens(t["text"])
            if len(tk) < 2:
                continue
            items.append((tk, {"session": s["id"], "project": s["project"], "ts": t["ts"], "prompt": t["text"],
                               "steps": len(collapse(t["tools"])), "correction": t["followed_by_correction"],
                               "errors": t["errors"]}))
    clusters = []  # [seed_tokens, term_counter, members]
    thr = h["prompt_cluster_threshold"]
    for tk, meta in items:
        best, best_sim = None, 0.0
        for c in clusters:
            shared = len(tk & c[0])
            sim = shared / min(len(tk), len(c[0])) if shared >= 2 else 0.0
            if sim > best_sim:
                best, best_sim = c, sim
        if best is not None and best_sim >= thr:
            best[1].update(tk)
            best[2].append(meta)
        else:
            clusters.append([tk, Counter(tk), [meta]])
    cands = []
    for seed, terms, members in clusters:
        if not _passes(members, h):
            continue
        n = len(members)
        steps = statistics.median([m["steps"] for m in members]) or 1
        corr = sum(1 for m in members if m["correction"]) / n
        err = sum(1 for m in members if m["errors"]) / n
        top = [w for w, c in terms.most_common(8) if c >= max(2, n // 2)] or [w for w, _ in terms.most_common(5)]
        cands.append({
            "kind": "prompt-cluster",
            "pattern": top,
            "occurrences": n,
            "days": len({_day(m["ts"]) for m in members}),
            "sessions": len({m["session"] for m in members}),
            "projects": [p for p, _ in Counter(m["project"] for m in members).most_common(4)],
            "steps": steps,
            "correction_rate": round(corr, 2),
            "error_rate": round(err, 2),
            "score": round(n * steps * (1 + corr + err), 1),
            "evidence": _evidence(members),
            "terms": top,
        })
    return sorted(cands, key=lambda c: -c["score"])


def shell_ngrams(digest: dict, h: dict):
    gap = timedelta(minutes=h["burst_gap_minutes"])
    ignore = set(h["shell_ignore"])
    bursts, cur, last = [], [], None
    for e in digest["shell"]:
        ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00"))
        if last is not None and ts - last > gap and cur:
            bursts.append(cur)
            cur = []
        if e["head"].split()[0] not in ignore:
            cur.append((e["ts"], e["head"]))
        last = ts
    if cur:
        bursts.append(cur)
    occ = defaultdict(list)
    for bi, b in enumerate(bursts):
        seq = collapse([x[1] for x in b])
        grams = set()
        for n in range(h["ngram_min"], h["ngram_max"] + 1):
            for j in range(len(seq) - n + 1):
                grams.add(tuple(seq[j:j + n]))
        for g in grams:
            occ[g].append({"session": f"burst-{bi}", "ts": b[0][0]})
    out = []
    for g, o in occ.items():
        if len(o) >= h["min_occurrences"] and len({_day(x["ts"]) for x in o}) >= h["min_days"]:
            out.append({"pattern": list(g), "occurrences": len(o), "days": len({_day(x["ts"]) for x in o}),
                        "score": len(o) * len(g)})
    out.sort(key=lambda c: -c["score"])
    # drop sub-patterns of higher-ranked ones
    final = []
    for c in out:
        if any(" ".join(c["pattern"]) in " ".join(f["pattern"]) for f in final):
            continue
        final.append(c)
    return final[:15]


def match_inventory(cands, inv):
    inv_terms = []
    for s in inv:
        t = tokens(f"{s['name'].replace(':', ' ').replace('-', ' ')} {s['description']}")
        inv_terms.append((s, t))
    for c in cands:
        ct = set(c["terms"])
        best, best_score = None, 0.0
        for s, t in inv_terms:
            if not ct:
                break
            ov = len(ct & t)
            score = ov / len(ct)
            if ov >= 2 and score > best_score:
                best, best_score = s, score
        if best is not None and best_score >= 0.34:
            disabled = " (installed, DISABLED)" if best.get("enabled") is False else ""
            c["classification"] = f"RELATED {best['name']}{disabled}"
        else:
            c["classification"] = "NEW"
    return cands


def corrections(digest: dict):
    items = []
    for s in digest["sessions"]:
        for t in s["turns"]:
            if t.get("correction"):
                items.append({"session": s["id"], "project": s["project"], "ts": t["ts"], "prompt": t["text"]})
    items.sort(key=lambda x: x["ts"], reverse=True)
    return items


def analyze(digest: dict, cfg: dict) -> dict:
    check_scope(digest, cfg)
    h = cfg["heuristics"]
    all_tools = tool_ngrams(digest, h, subagent=False)
    generic = [c for c in all_tools if all(ignored(lab, h["generic_labels"]) for lab in c["pattern"])]
    tools = match_inventory([c for c in all_tools if c not in generic], digest["inventory"])
    prompts = match_inventory(prompt_clusters(digest, h), digest["inventory"])
    sub = tool_ngrams(digest, h, subagent=True) if digest["coverage"]["subagents"] != "exclude" else []
    def short(n):
        return n.lstrip("/").rsplit(":", 1)[-1]
    used = digest["skill_usage"]
    used_short = Counter()
    for k, v in used.items():
        used_short[short(k)] += v
    inv_short = {short(s["name"]) for s in digest["inventory"]}
    unused = [s for s in digest["inventory"] if used_short[short(s["name"])] == 0 and s.get("enabled") is not False]
    return {
        "candidates": sorted(prompts + tools, key=lambda c: -c["score"]),
        "subagent_patterns": sub[:10],
        "shell_patterns": shell_ngrams(digest, h),
        "skill_usage": [{"name": k, "count": v, "installed": short(k) in inv_short} for k, v in used.items()],
        "mechanics": generic[:8],
        "unused_skills": unused,
        "corrections": corrections(digest),
    }
