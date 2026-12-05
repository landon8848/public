"""Acceptance tests (SPEC §14). Run: python3 -I -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from scout import config, extract, shell, transcripts  # noqa: E402
from scout.analyze_local import IsolationError, analyze  # noqa: E402
from scout.redact import Redactor  # noqa: E402

# Fake secrets, assembled so the repo itself never contains a scanner-shaped token.
FAKE = {
    "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "sk": "sk-" + "ant-api03-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3",
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlLXZhbHVl",
    "password": "hunter2-" + "Sup3rS3cret",
    "email": "someone" + "@" + "example.org",
    "vault": "hvs." + "CAESIJ7kq9Xn2LmPqRsTuVwXyZ0123456",
    "pem": "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH " + "PRIVATE KEY-----",
}

BASE = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)


def rec_user(sid, ts, text, **kw):
    r = {"type": "user", "uuid": str(uuid.uuid4()), "sessionId": sid, "timestamp": ts.isoformat().replace("+00:00", "Z"),
         "cwd": kw.pop("cwd", "/work/proj-a"), "version": "2.1.300", "isSidechain": False,
         "promptSource": "typed", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}
    r.update(kw)
    return r


def rec_tools(sid, ts, tools):
    content = []
    for name, inp in tools:
        content.append({"type": "tool_use", "id": "t" + uuid.uuid4().hex[:8], "name": name, "input": inp})
    return {"type": "assistant", "uuid": str(uuid.uuid4()), "sessionId": sid, "isSidechain": False,
            "timestamp": ts.isoformat().replace("+00:00", "Z"), "message": {"role": "assistant", "content": content}}


PATTERN = [
    ("Bash", {"command": "kubectl -n media get pods"}),
    ("Bash", {"command": "kubectl logs deploy/sonarr --tail 50"}),
    ("Edit", {"file_path": "/work/proj-a/values.yaml"}),
    ("Bash", {"command": "helm upgrade sonarr ./chart -f values.yaml"}),
]


def write_session(root: Path, sid: str, records):
    d = root / "projects" / "-work-proj-a"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"{sid}.jsonl", "w") as f:
        for r in records:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
    return sid


def build_fixture(root: Path):
    sids = []
    for day in range(4):  # same workflow on 4 different days
        sid = str(uuid.uuid4())
        t = BASE + timedelta(days=day)
        recs = [rec_user(sid, t, f"check why sonarr pods are crashlooping in media namespace and fix values {day}"),
                rec_tools(sid, t + timedelta(seconds=5), PATTERN)]
        if day == 0:  # seeded secrets and a correction
            recs.append(rec_user(sid, t + timedelta(minutes=1),
                                 f"no, use token {FAKE['github']} and password={FAKE['password']} mail {FAKE['email']} "
                                 f"jwt {FAKE['jwt']} key {FAKE['sk']} vault {FAKE['vault']}\n{FAKE['pem']}"))
        if day == 1:  # schema drift
            recs += ['{"type": "brand-new-record", "x": 1}', "{not json", '{"type": "user", "uuid": "u-missing-msg"}']
        sids.append(write_session(root, sid, recs))
    for k in range(3):  # templated automation sessions (like a hook running claude -p)
        sid = str(uuid.uuid4())
        write_session(root, sid, [rec_user(sid, BASE + timedelta(hours=k), "You maintain a changelog. Update it.",
                                           promptSource="sdk", origin=None),
                                  rec_tools(sid, BASE + timedelta(hours=k, seconds=3), PATTERN)])
    return sids


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sids = build_fixture(self.root)
        self.cfg = config.from_dict({"account_label": "personal", "host_id": "testhost",
                                     "sources": {"shell": {"adapter": "off"}}})
        self.since, self.until = BASE - timedelta(days=1), BASE + timedelta(days=10)

    def tearDown(self):
        self.tmp.cleanup()

    def digest(self):
        return extract.build(self.cfg, self.root, self.since, self.until, "test")


class TestAcceptance(Base):
    def test_ac4_redaction(self):
        blob = json.dumps(self.digest())
        for name, secret in FAKE.items():
            probe = secret.split("\n")[1] if name == "pem" else secret
            self.assertNotIn(probe, blob, f"{name} leaked into digest")
        self.assertIn("[REDACTED:", blob)

    def test_ac5_schema_drift(self):
        d = self.digest()
        sk = d["skipped_records"]
        self.assertGreater(sk.get("type:brand-new-record", 0), 0)
        self.assertGreater(sk.get("_bad_json", 0), 0)
        self.assertGreater(sk.get("_malformed", 0), 0)

    def test_ac2_isolation(self):
        d = self.digest()
        other = config.from_dict({"account_label": "work-acme", "host_id": "testhost"})
        with self.assertRaises(IsolationError):
            analyze(d, other)

    def test_ac3_no_network(self):
        def boom(*a, **k):
            raise AssertionError("network access attempted")
        with mock.patch.object(socket.socket, "connect", boom), mock.patch.object(socket, "create_connection", boom):
            analyze(self.digest(), self.cfg)

    def test_ac7_evidence_resolves(self):
        res = analyze(self.digest(), self.cfg)
        self.assertTrue(res["candidates"], "expected the repeated workflow to surface")
        files = {p.stem for p in (self.root / "projects").rglob("*.jsonl")}
        for c in res["candidates"]:
            self.assertGreaterEqual(len(c["evidence"]), 3)
            for e in c["evidence"]:
                self.assertIn(e["session"], files)

    def test_tool_sequence_found(self):
        res = analyze(self.digest(), self.cfg)
        seqs = [c["pattern"] for c in res["candidates"] if c["kind"] == "tool-sequence"]
        self.assertIn(["Bash:kubectl get", "Bash:kubectl logs", "Edit:.yaml", "Bash:helm upgrade"], seqs)

    def test_automation_excluded(self):
        d = self.digest()
        self.assertEqual(d["excluded_sessions"].get("automated"), 3)
        self.assertNotIn("maintain a changelog", json.dumps(d["sessions"]))

    def test_correction_flagged(self):
        d = self.digest()
        flagged = [t for s in d["sessions"] for t in s["turns"] if t["correction"]]
        self.assertEqual(len(flagged), 1)

    def test_project_exclude(self):
        self.cfg["projects"]["exclude"] = ["/work/*"]
        d = self.digest()
        self.assertEqual(d["sessions"], [])
        self.assertGreater(d["excluded_sessions"]["project_filter"], 0)


class TestUnits(unittest.TestCase):
    def test_bash_head(self):
        st = set(config.DEFAULTS["heuristics"]["subcommand_tools"])
        cases = {
            "kubectl -n media get pods": "kubectl get",
            "cd /x && git -C repo status": "git status",
            "FOO=1 sudo helm upgrade a b": "helm upgrade",
            "python3 -I run.py": "python3",
            "cat <<'EOF' > f": "cat",
            "": "sh",
        }
        for cmd, want in cases.items():
            self.assertEqual(transcripts.bash_head(cmd, st), want, cmd)

    def test_config_rules(self):
        with self.assertRaises(config.ConfigError):
            config.from_dict({})
        with self.assertRaises(config.ConfigError):
            config.from_dict({"account_label": "me@example.org"})
        with self.assertRaises(config.ConfigError):
            config.from_dict({"account_label": "personal", "analysis": {"mode": "remote"}})
        ok = config.from_dict({"account_label": "personal", "egress": "anthropic-via-claude-cli", "analysis": {"mode": "remote"}})
        self.assertEqual(ok["analysis"]["mode"], "remote")

    def test_uuid_survives_redaction(self):
        u = str(uuid.uuid4())
        self.assertEqual(Redactor().redact(f"session {u}"), f"session {u}")

    def test_zsh_history(self):
        with tempfile.NamedTemporaryFile("wb", delete=False) as f:
            f.write(b": 1764000000:0;git status\n: 1764000010:0;echo a\\\nb\nplain line no ts\n")
        try:
            events, dropped = shell.read_zsh(Path(f.name))
        finally:
            os.unlink(f.name)
        self.assertEqual([c for _, c in events], ["git status", "echo a\nb"])
        self.assertEqual(dropped, 1)


if __name__ == "__main__":
    unittest.main()
