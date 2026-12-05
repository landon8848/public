"""Redaction applied to every string in a digest before it is written. SPEC §8.2 step 7."""
from __future__ import annotations

import math
import re
from collections import Counter

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

BUILTIN = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("vault_token", re.compile(r"\bhv[sbr]\.[A-Za-z0-9_-]{20,}")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("op_ref", re.compile(r"op://[^\s'\"`)]+")),
    ("url_creds", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
    ("bearer", re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/-]{10,}=*")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
]
# key=value or key: value. Keep the key, drop the value.
KV_RE = re.compile(
    r"(?i)\b((?:[a-z0-9_]*_)?(?:password|passwd|pwd|token|secret|api[_-]?key|apikey|client[_-]?secret|access[_-]?key))"
    r"(\s*[:=]\s*)([\"']?)([^\s\"',;]{4,})\3"
)
HIGH_ENTROPY_RE = re.compile(r"[A-Za-z0-9+/_=-]{32,}")


def _entropy(s: str) -> float:
    c = Counter(s)
    n = len(s)
    return -sum(v / n * math.log2(v / n) for v in c.values())


class Redactor:
    def __init__(self, extra_patterns=()):
        self.counts: Counter = Counter()
        self.patterns = list(BUILTIN)
        for i, p in enumerate(extra_patterns):
            self.patterns.append((f"extra_{i}", re.compile(p)))

    def redact(self, s: str) -> str:
        for name, rx in self.patterns:
            s, n = rx.subn(f"[REDACTED:{name}]", s)
            if n:
                self.counts[name] += n

        def kv(m):
            self.counts["key_value"] += 1
            return f"{m.group(1)}{m.group(2)}[REDACTED:key_value]"

        s = KV_RE.sub(kv, s)

        def ent(m):
            tok = m.group(0)
            if UUID_RE.match(tok) or "REDACTED" in tok:
                return tok
            has_digit = any(ch.isdigit() for ch in tok)
            has_upper = any(ch.isupper() for ch in tok)
            has_lower = any(ch.islower() for ch in tok)
            hexish = all(ch in "0123456789abcdefABCDEF" for ch in tok)
            if hexish and len(tok) >= 32:
                self.counts["hex_secret"] += 1
                return "[REDACTED:hex]"
            if has_digit and has_upper and has_lower and _entropy(tok) >= 4.0:
                self.counts["high_entropy"] += 1
                return "[REDACTED:high_entropy]"
            return tok

        return HIGH_ENTROPY_RE.sub(ent, s)

    def walk(self, obj, skip_keys=frozenset()):
        if isinstance(obj, str):
            return self.redact(obj)
        if isinstance(obj, list):
            return [self.walk(x, skip_keys) for x in obj]
        if isinstance(obj, dict):
            return {
                (self.redact(k) if isinstance(k, str) else k): (v if k in skip_keys else self.walk(v, skip_keys))
                for k, v in obj.items()
            }
        return obj
