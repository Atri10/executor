# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Atri10
"""End-to-end and unit tests for the v3 Atomic Statement Graph."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from executor import engine as E
from executor import paths as P
from executor import schemas as S
from executor import statements as ST
from executor.store import Rejection


class StatementIdGrammarTests(unittest.TestCase):
    def test_statement_id_roundtrip(self):
        cid = P.statement_id("INIT-0001-BRN-01", "F02")
        self.assertEqual(cid, "INIT-0001-BRN-01#F02")
        self.assertEqual(P.parse_statement_id(cid), ("INIT-0001-BRN-01", "F02"))
        self.assertIsNone(P.parse_statement_id("INIT-0001-BRN-01#X02"))
        self.assertIsNone(P.parse_statement_id("bad#F02"))


class StatementValidationTests(unittest.TestCase):
    def test_fact_requires_verifiable_source(self):
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement({"id": "F01", "kind": "fact", "text": "Unbacked claim."})
        self.assertEqual(ctx.exception.code, "missing_source")

        ST.validate_statement({
            "id": "F01", "kind": "fact", "text": "Backed by repo.",
            "source": {"type": "repo", "path": "db/pool.py", "commit": "4fc0ac3", "lines": [10, 20]},
        })

    def test_v3_section_statements_validate_through_artifact_schema(self):
        payload = {
            "kind": "brainstorm", "v": "v1", "id": "INIT-0001-BRN-01",
            "title": "Baseline", "summary": "Measured facts.",
            "sections": [{
                "id": "sec-1", "title": "Telemetry",
                "lead": "Empirical production measurements.",
                "statements": [{
                    "id": "F01", "kind": "fact",
                    "text": "Pool cap is 4000.",
                    "source": {"type": "repo", "path": "db/pool.py", "commit": "4fc0ac3", "lines": [10, 20]},
                }],
            }],
        }
        S.validate(payload, S.schema_for("brainstorm"))

    def test_prefix_must_match_kind(self):
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement({
                "id": "A01", "kind": "fact", "text": "Wrong prefix.",
                "source": {"type": "ruling", "ref": "R01"},
            })
        self.assertEqual(ctx.exception.code, "prefix_mismatch")

    def test_argument_cannot_float_without_refs(self):
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement({"id": "G01", "kind": "argument", "text": "Floating opinion."})
        self.assertEqual(ctx.exception.code, "floating_argument")

    def test_assumption_requires_verify_by(self):
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement({"id": "A01", "kind": "assumption", "text": "Hope it is fast."})
        self.assertEqual(ctx.exception.code, "missing_verify_by")


class GraphValidationFoldAndBlastTests(unittest.TestCase):
    def _sample_graph(self):
        stmts = {
            "INIT-0001-CHTR-01#R01": {"id": "INIT-0001-CHTR-01#R01", "artifact": "INIT-0001-CHTR-01", "kind": "requirement", "status": "active", "scope": {"component": "runtime"}, "meta": {"priority": "must"}},
            "INIT-0001-BRN-01#F02":  {"id": "INIT-0001-BRN-01#F02",  "artifact": "INIT-0001-BRN-01",  "kind": "fact",        "status": "active", "scope": {"component": "storage"}, "source": {"type": "repo", "path": "db/pool.py", "commit": "4fc0ac3"}},
            "INIT-0001-BRN-01#A01":  {"id": "INIT-0001-BRN-01#A01",  "artifact": "INIT-0001-BRN-01",  "kind": "assumption",  "status": "unverified", "scope": {"component": "router"}},
            "INIT-0001-ARCH-01#G01": {"id": "INIT-0001-ARCH-01#G01", "artifact": "INIT-0001-ARCH-01", "kind": "argument",    "status": "active", "scope": {"component": "storage"}},
            "INIT-0001-ARCH-01#D01": {"id": "INIT-0001-ARCH-01#D01", "artifact": "INIT-0001-ARCH-01", "kind": "decision",    "status": "active", "scope": {"component": "storage"}},
            "INIT-0001-P01#T02":     {"id": "INIT-0001-P01#T02",     "artifact": "INIT-0001-P01",     "kind": "task",        "status": "complete", "scope": {"component": "storage"}},
            "INIT-0001-VRFY-01#V02": {"id": "INIT-0001-VRFY-01#V02", "artifact": "INIT-0001-VRFY-01", "kind": "criterion",   "status": "proven", "scope": {"component": "runtime"}},
        }
        edges = [
            {"from": "INIT-0001-ARCH-01#G01", "to": "INIT-0001-BRN-01#F02",  "rel": "based_on"},
            {"from": "INIT-0001-ARCH-01#D01", "to": "INIT-0001-ARCH-01#G01", "rel": "based_on"},
            {"from": "INIT-0001-ARCH-01#D01", "to": "INIT-0001-BRN-01#A01",  "rel": "assumes"},
            {"from": "INIT-0001-P01#T02",     "to": "INIT-0001-ARCH-01#D01", "rel": "implements"},
            {"from": "INIT-0001-VRFY-01#V02", "to": "INIT-0001-CHTR-01#R01", "rel": "verifies"},
        ]
        return stmts, edges

    def test_edge_matrix_rejects_invalid_target_kind(self):
        stmts, edges = self._sample_graph()
        bad_new = [{
            "id": "INIT-0001-ARCH-01#D02", "artifact": "INIT-0001-ARCH-01", "kind": "decision",
            "status": "active", "refs": [{"to": "INIT-0001-BRN-01#F02", "rel": "assumes"}],
        }]
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(stmts, edges, "INIT-0001-ARCH-01", bad_new)
        self.assertEqual(ctx.exception.code, "edge_type_mismatch")

    def test_cycle_in_based_on_is_rejected(self):
        stmts, edges = self._sample_graph()
        stmts["INIT-0001-ARCH-01#G02"] = {
            "id": "INIT-0001-ARCH-01#G02", "artifact": "INIT-0001-ARCH-01",
            "kind": "argument", "status": "active",
        }
        edges.append({"from": "INIT-0001-ARCH-01#G02", "to": "INIT-0001-ARCH-01#G01", "rel": "based_on"})
        # Put G01 and G02 in the same redraft to form a cycle
        cycle_recs = [
            {"id": "INIT-0001-ARCH-01#G01", "artifact": "INIT-0001-ARCH-01", "kind": "argument",
             "status": "active", "refs": [{"to": "INIT-0001-ARCH-01#G02", "rel": "based_on"}]},
            {"id": "INIT-0001-ARCH-01#G02", "artifact": "INIT-0001-ARCH-01", "kind": "argument",
             "status": "active", "refs": [{"to": "INIT-0001-ARCH-01#G01", "rel": "based_on"}]},
        ]
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(stmts, edges, "INIT-0001-ARCH-01", cycle_recs)
        self.assertEqual(ctx.exception.code, "cycle")

    def test_redraft_prunes_removed_statements_and_supersedes_marks_target(self):
        s = {"statements": {}, "statement_edges": []}
        round1 = {
            "sections": [{"id": "s1", "title": "S1", "statements": [
                {"id": "F01", "kind": "fact", "text": "Old fact.",
                 "source": {"type": "ruling", "ref": "R01"}},
                {"id": "F02", "kind": "fact", "text": "Temp fact.",
                 "source": {"type": "ruling", "ref": "R01"}},
            ]}]
        }
        ST.apply_statements(s, "INIT-0001-BRN-01", round1)
        self.assertIn("INIT-0001-BRN-01#F02", s["statements"])

        # Round 2 drops F02 and supersedes F01 with F03
        round2 = {
            "sections": [{"id": "s1", "title": "S1", "statements": [
                {"id": "F01", "kind": "fact", "text": "Old fact.",
                 "source": {"type": "ruling", "ref": "R01"}},
                {"id": "F03", "kind": "fact", "text": "Updated fact.",
                 "source": {"type": "ruling", "ref": "R02"},
                 "refs": [{"to": "INIT-0001-BRN-01#F01", "rel": "supersedes"}]},
            ]}]
        }
        ST.apply_statements(s, "INIT-0001-BRN-01", round2)
        self.assertNotIn("INIT-0001-BRN-01#F02", s["statements"])
        self.assertEqual(s["statements"]["INIT-0001-BRN-01#F01"]["status"], "superseded")
        self.assertEqual(s["statements"]["INIT-0001-BRN-01#F01"]["superseded_by"], "INIT-0001-BRN-01#F03")

        # Citing the superseded F01 must now be rejected
        bad_cite = [{
            "id": "INIT-0001-ARCH-01#G01", "artifact": "INIT-0001-ARCH-01",
            "kind": "argument", "status": "active",
            "refs": [{"to": "INIT-0001-BRN-01#F01", "rel": "based_on"}],
        }]
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(s["statements"], s["statement_edges"],
                                        "INIT-0001-ARCH-01", bad_cite)
        self.assertEqual(ctx.exception.code, "stale_target")

    def test_legacy_plan_tasks_project_into_statements(self):
        recs = ST.extract_statements("INIT-0001-P01", {
            "tasks": [{"id": "T01", "title": "Build router", "goal": "Verify JWT cell_id",
                       "files": ["router/middleware.py"], "accepts": ["pytest"]}]
        })
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["id"], "INIT-0001-P01#T01")
        self.assertEqual(recs[0]["kind"], "task")

    def test_surgical_blast_radius_and_engine_integration(self):
        stmts, edges = self._sample_graph()
        res = ST.statement_blast_radius(stmts, edges, {"INIT-0001-BRN-01#F02"})
        self.assertEqual(set(res["statements"]), {
            "INIT-0001-BRN-01#F02",
            "INIT-0001-ARCH-01#G01",
            "INIT-0001-ARCH-01#D01",
            "INIT-0001-P01#T02",
        })
        self.assertEqual(res["tasks"], ["INIT-0001-P01#T02"])

        # Verify engine._blast_radius integrates statement seeds
        fake_fold = {
            "artifacts": {"INIT-0001-BRN-01": {"kind": "brainstorm", "ids": []},
                          "INIT-0001-ARCH-01": {"kind": "arch", "ids": []}},
            "edges": [],
            "plan_order": ["INIT-0001-P01"],
            "tasks": {"INIT-0001-P01-T02": {"plan": "INIT-0001-P01", "depends_on": []}},
            "statements": stmts,
            "statement_edges": edges,
        }
        br = E._blast_radius(fake_fold, {"statements": ["INIT-0001-BRN-01#F02"]})
        self.assertIn("INIT-0001-ARCH-01", br["artifacts"])
        self.assertIn("INIT-0001-P01-T02", br["tasks"])

    def test_integrity_checks_and_context_slice(self):
        stmts, edges = self._sample_graph()
        findings = ST.check_graph_integrity(stmts, edges)
        codes = {f["code"] for f in findings}
        self.assertIn("unverified_assumption", codes)

        sl = ST.context_slice(stmts, edges, component="router", hops=1)
        kept_ids = {s["id"] for s in sl["statements"]}
        self.assertEqual(kept_ids, {"INIT-0001-BRN-01#A01", "INIT-0001-ARCH-01#D01"})

    def test_repo_drift_detection_with_real_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            f = root / "pool.py"
            f.write_text("MAX = 4000\n", encoding="utf-8")
            subprocess.run(["git", "add", "pool.py"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)
            sha1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()

            stmts = {
                "INIT-0001-BRN-01#F01": {
                    "id": "INIT-0001-BRN-01#F01", "artifact": "INIT-0001-BRN-01",
                    "kind": "fact", "status": "active",
                    "source": {"type": "repo", "path": "pool.py", "commit": sha1},
                }
            }
            self.assertEqual(ST.check_graph_integrity(stmts, [], repo_root=root, verify_facts=True), [])

            f.write_text("MAX = 8000\n", encoding="utf-8")
            subprocess.run(["git", "commit", "-q", "-am", "bump"], cwd=root, check=True)
            findings = ST.check_graph_integrity(stmts, [], repo_root=root, verify_facts=True)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["code"], "stale_fact")


if __name__ == "__main__":
    unittest.main()
