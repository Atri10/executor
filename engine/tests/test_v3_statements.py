# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Atri10
"""End-to-end and unit tests for the v3 Atomic Statement Graph."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _live import Live
from executor import engine as E
from executor import paths as P
from executor import schemas as S
from executor import statements as ST
from executor.store import Initiative, Rejection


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


class SourceFieldRefusalTests(unittest.TestCase):
    """Each source type names its own evidence fields; the refusal names the
    field so a worker can repair the atom without guessing."""

    def refuses(self, code: str, stmt: dict) -> None:
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement(stmt)
        self.assertEqual(ctx.exception.code, code)

    def test_repo_source_needs_path_and_commit(self):
        base = {"id": "F01", "kind": "fact", "text": "Measured."}
        for source in ({"type": "repo", "commit": "4fc0ac3"},
                       {"type": "repo", "path": "db/pool.py"}):
            with self.subTest(source=source):
                self.refuses("missing_source_field", {**base, "source": source})

    def test_repo_lines_must_be_one_ordered_pair(self):
        base = {"id": "F01", "kind": "fact", "text": "Measured."}
        for lines in ([20, 10], [10]):
            with self.subTest(lines=lines):
                self.refuses("invalid_lines", {
                    **base,
                    "source": {"type": "repo", "path": "db/pool.py",
                               "commit": "4fc0ac3", "lines": lines}})

    def test_command_source_needs_its_invocation_and_output(self):
        base = {"id": "F02", "kind": "fact", "text": "Observed."}
        for source in ({"type": "command", "cmd": "pytest -q"},
                       {"type": "command", "observed": "5 passed"}):
            with self.subTest(source=source):
                self.refuses("missing_source_field", {**base, "source": source})
        ST.validate_statement({**base, "source": {
            "type": "command", "cmd": "pytest -q", "observed": "5 passed"}})

    def test_doc_source_needs_a_ref_or_url(self):
        base = {"id": "F03", "kind": "fact", "text": "Documented."}
        self.refuses("missing_source_field", {**base, "source": {"type": "doc"}})
        ST.validate_statement({**base, "source": {"type": "doc",
                                                  "url": "https://example.com/doc"}})

    def test_ruling_source_needs_a_ref(self):
        base = {"id": "F04", "kind": "fact", "text": "Ruled."}
        self.refuses("missing_source_field", {**base, "source": {"type": "ruling"}})
        ST.validate_statement({**base, "source": {"type": "ruling", "ref": "R01"}})


class KindInvariantTests(unittest.TestCase):
    """The epistemic rules: a decision prices its failure, a requirement is
    observable, a risk names its mitigation, a criterion verifies something."""

    def refuses(self, code: str, stmt: dict) -> None:
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement(stmt)
        self.assertEqual(ctx.exception.code, code)

    def test_a_decision_names_its_cost_and_cites_grounds(self):
        base = {"id": "D01", "kind": "decision", "text": "Use cells."}
        self.refuses("required", base)
        self.refuses("floating_decision",
                     {**base, "cost_if_wrong": "cross-tenant read"})
        ST.validate_statement({**base, "cost_if_wrong": "cross-tenant read",
                               "refs": [{"to": "INIT-0001-BRN-01#F01",
                                         "rel": "based_on"}]})

    def test_a_requirement_declares_observable_and_priority(self):
        base = {"id": "R01", "kind": "requirement", "text": "Deterministic."}
        self.refuses("required", base)
        self.refuses("required", {**base, "observable": "same input, same cell"})
        ST.validate_statement({**base, "observable": "same input, same cell",
                               "priority": "must"})

    def test_a_constraint_declares_observable_and_enforcement(self):
        base = {"id": "C01", "kind": "constraint", "text": "No shared state."}
        self.refuses("required", base)
        self.refuses("required", {**base, "observable": "no module counter"})
        ST.validate_statement({**base, "observable": "no module counter",
                               "enforced_by": "review"})

    def test_a_risk_declares_likelihood_impact_and_mitigation(self):
        base = {"id": "K01", "kind": "risk", "text": "Pool exhaustion."}
        self.refuses("required", base)
        self.refuses("required", {**base, "likelihood": "high", "impact": "high"})
        ST.validate_statement({**base, "likelihood": "high", "impact": "high",
                               "mitigation": None})

    def test_a_criterion_declares_its_procedure_and_what_it_verifies(self):
        base = {"id": "V01", "kind": "criterion", "text": "Placement is stable."}
        self.refuses("required", base)
        self.refuses("missing_verifies_ref",
                     {**base, "procedure": "run twice and diff"})
        ST.validate_statement({
            **base, "procedure": "run twice and diff",
            "refs": [{"to": "INIT-0001-CHTR-01#R01", "rel": "verifies"}]})


class StatementAddressingTests(unittest.TestCase):
    def test_a_duplicate_statement_id_in_one_artifact_is_refused(self):
        stmt = {"id": "F01", "kind": "fact", "text": "Same.",
                "source": {"type": "ruling", "ref": "R01"}}
        payload = {"sections": [
            {"id": "s1", "title": "S1", "statements": [stmt]},
            {"id": "s2", "title": "S2", "statements": [stmt]},
        ]}
        with self.assertRaises(Rejection) as ctx:
            ST.extract_statements("INIT-0001-BRN-01", payload)
        self.assertEqual(ctx.exception.code, "duplicate")

    def test_a_legacy_projection_yields_to_an_explicit_section_statement(self):
        recs = ST.extract_statements("INIT-0001-CHTR-01", {
            "sections": [{"id": "s1", "title": "S1", "statements": [
                {"id": "R01", "kind": "requirement", "text": "Deterministic.",
                 "observable": "same input, same cell", "priority": "must"}]}],
            "requirements": [{"id": "R01", "requirement": "Deterministic.",
                              "observable": "same input, same cell"}],
        })
        self.assertEqual([r["id"] for r in recs], ["INIT-0001-CHTR-01#R01"])
        self.assertEqual(recs[0]["section"], "s1")

    def test_superseding_an_id_not_yet_folded_keeps_going(self):
        s = {"statements": {}, "statement_edges": []}
        ST.apply_statements(s, "INIT-0001-BRN-01", {"sections": [{
            "id": "s1", "title": "S1", "statements": [{
                "id": "F03", "kind": "fact", "text": "Newer.",
                "source": {"type": "ruling", "ref": "R02"},
                "refs": [{"to": "INIT-0001-BRN-01#F99", "rel": "supersedes"}]}]}]})
        self.assertEqual(s["statement_edges"], [
            {"from": "INIT-0001-BRN-01#F03", "to": "INIT-0001-BRN-01#F99",
             "rel": "supersedes"}])
        self.assertEqual(s["statements"]["INIT-0001-BRN-01#F03"]["status"],
                         "active")


class GraphRefusalTests(unittest.TestCase):
    def base(self):
        return ({
            "INIT-0001-BRN-01#F01": {
                "id": "INIT-0001-BRN-01#F01", "artifact": "INIT-0001-BRN-01",
                "kind": "fact", "status": "active"},
            "INIT-0001-ARCH-01#G01": {
                "id": "INIT-0001-ARCH-01#G01", "artifact": "INIT-0001-ARCH-01",
                "kind": "argument", "status": "active"},
        }, [])

    def test_a_statement_may_not_cite_itself(self):
        stmts, edges = self.base()
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(stmts, edges, "INIT-0001-BRN-01", [{
                "id": "INIT-0001-BRN-01#F02", "artifact": "INIT-0001-BRN-01",
                "kind": "fact", "status": "active",
                "refs": [{"to": "INIT-0001-BRN-01#F02", "rel": "based_on"}]}])
        self.assertEqual(ctx.exception.code, "self_ref")

    def test_a_target_nobody_authored_is_dangling(self):
        stmts, edges = self.base()
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(stmts, edges, "INIT-0001-ARCH-01", [{
                "id": "INIT-0001-ARCH-01#G02", "artifact": "INIT-0001-ARCH-01",
                "kind": "argument", "status": "active",
                "refs": [{"to": "INIT-0001-BRN-01#F99", "rel": "based_on"}]}])
        self.assertEqual(ctx.exception.code, "dangling_ref")

    def test_supersedes_cannot_cross_kinds(self):
        stmts, edges = self.base()
        with self.assertRaises(Rejection) as ctx:
            ST.validate_statement_graph(stmts, edges, "INIT-0001-BRN-01", [{
                "id": "INIT-0001-BRN-01#F02", "artifact": "INIT-0001-BRN-01",
                "kind": "fact", "status": "active",
                "refs": [{"to": "INIT-0001-ARCH-01#G01", "rel": "supersedes"}]}])
        self.assertEqual(ctx.exception.code, "edge_type_mismatch")

    def test_a_clean_graph_passes_and_leaves_the_fold_to_the_caller(self):
        stmts, edges = self.base()
        self.assertIsNone(ST.validate_statement_graph(
            stmts, edges, "INIT-0001-ARCH-01", [{
                "id": "INIT-0001-ARCH-01#G02", "artifact": "INIT-0001-ARCH-01",
                "kind": "argument", "status": "active",
                "refs": [{"to": "INIT-0001-BRN-01#F01", "rel": "based_on"}]}]))

    def test_supersedes_within_one_kind_is_allowed(self):
        stmts, edges = self.base()
        self.assertIsNone(ST.validate_statement_graph(
            stmts, edges, "INIT-0001-DSGN-01", [{
                "id": "INIT-0001-DSGN-01#G02", "artifact": "INIT-0001-DSGN-01",
                "kind": "argument", "status": "active",
                "refs": [{"to": "INIT-0001-ARCH-01#G01",
                          "rel": "supersedes"}]}]))

    def test_a_diamond_dependency_visits_each_statement_once(self):
        stmts, edges = self.base()

        def arg(local: str, to: str) -> dict:
            return {"id": f"INIT-0001-ARCH-01#{local}",
                    "artifact": "INIT-0001-ARCH-01", "kind": "argument",
                    "status": "active",
                    "refs": [{"to": to, "rel": "based_on"}]}

        recs = [arg("G02", "INIT-0001-ARCH-01#G03"),
                arg("G03", "INIT-0001-BRN-01#F01"),
                arg("G04", "INIT-0001-BRN-01#F01")]
        self.assertIsNone(ST.validate_statement_graph(
            stmts, edges, "INIT-0001-ARCH-01", recs))


class BlastRadiusWalkTests(unittest.TestCase):
    def test_unknown_seeds_are_dropped_and_non_blast_edges_ignored(self):
        stmts = {"INIT-0001-BRN-01#F01": {"artifact": "INIT-0001-BRN-01",
                                          "kind": "fact"}}
        edges = [{"from": "INIT-0001-ARCH-01#G01",
                  "to": "INIT-0001-BRN-01#F01", "rel": "contradicts"}]
        res = ST.statement_blast_radius(
            stmts, edges, {"INIT-0001-BRN-01#F99", "INIT-0001-BRN-01#F01"})
        self.assertEqual(res["seeds"], ["INIT-0001-BRN-01#F01"])
        self.assertEqual(set(res["statements"]), {"INIT-0001-BRN-01#F01"})

    def test_a_shared_dependent_is_recorded_once(self):
        stmts = {
            "INIT-0001-BRN-01#F01": {"artifact": "INIT-0001-BRN-01", "kind": "fact"},
            "INIT-0001-ARCH-01#G01": {"artifact": "INIT-0001-ARCH-01", "kind": "argument"},
            "INIT-0001-ARCH-01#G02": {"artifact": "INIT-0001-ARCH-01", "kind": "argument"},
            "INIT-0001-ARCH-01#G03": {"artifact": "INIT-0001-ARCH-01", "kind": "argument"},
        }
        edges = [
            {"from": "INIT-0001-ARCH-01#G01", "to": "INIT-0001-BRN-01#F01",
             "rel": "based_on"},
            {"from": "INIT-0001-ARCH-01#G02", "to": "INIT-0001-BRN-01#F01",
             "rel": "based_on"},
            {"from": "INIT-0001-ARCH-01#G03", "to": "INIT-0001-ARCH-01#G01",
             "rel": "based_on"},
            {"from": "INIT-0001-ARCH-01#G03", "to": "INIT-0001-ARCH-01#G02",
             "rel": "based_on"},
        ]
        res = ST.statement_blast_radius(stmts, edges, {"INIT-0001-BRN-01#F01"})
        self.assertEqual(res["statements"]["INIT-0001-ARCH-01#G03"],
                         {"hop": 2, "via": "based_on"})
        self.assertEqual(len(res["statements"]), 4)


class IntegrityFindingTests(unittest.TestCase):
    def stmt(self, kind: str, **kw) -> dict:
        return {"artifact": "INIT-0001-CHTR-01", "kind": kind, **kw}

    def test_superseded_and_retracted_statements_are_history(self):
        stmts = {
            "INIT-0001-BRN-01#A01": self.stmt("assumption", status="superseded"),
            "INIT-0001-BRN-01#A02": self.stmt("assumption", status="retracted"),
        }
        self.assertEqual(ST.check_graph_integrity(stmts, []), [])

    def test_an_assumption_nobody_has_assumed_is_not_a_finding(self):
        stmts = {"INIT-0001-BRN-01#A01": self.stmt("assumption",
                                                   status="unverified")}
        self.assertEqual(ST.check_graph_integrity(stmts, []), [])

    def test_legacy_must_requirements_are_not_flagged_without_edges(self):
        stmts = {"INIT-0001-CHTR-01#R01": {
            **self.stmt("requirement", status="active",
                        meta={"priority": "must"}),
            "section": "_legacy"}}
        self.assertEqual(ST.check_graph_integrity(stmts, []), [])

    def test_a_v3_must_requirement_without_a_verifier_is_a_finding(self):
        stmts = {"INIT-0001-CHTR-01#R01": {
            **self.stmt("requirement", status="active",
                        meta={"priority": "must"}),
            "section": "charter"}}
        findings = ST.check_graph_integrity(stmts, [])
        self.assertEqual([f["code"] for f in findings], ["unverified_requirement"])

    def test_a_contradiction_is_cleared_only_by_a_resolving_edge(self):
        stmts = {
            "INIT-0001-BRN-01#F01": self.stmt("fact", status="active"),
            "INIT-0001-BRN-01#F02": self.stmt("fact", status="active"),
        }
        edges = [{"from": "INIT-0001-BRN-01#F01",
                  "to": "INIT-0001-BRN-01#F02", "rel": "contradicts"}]
        self.assertEqual([f["code"] for f in
                          ST.check_graph_integrity(stmts, edges)],
                         ["unresolved_contradiction"])
        edges.append({"from": "INIT-0001-ARCH-01#D01",
                      "to": "INIT-0001-BRN-01#F01", "rel": "resolves"})
        self.assertEqual(ST.check_graph_integrity(stmts, edges), [])

    def test_an_unrunnable_git_binary_is_not_drift(self):
        with mock.patch.object(ST.subprocess, "run", side_effect=OSError("no git")):
            self.assertFalse(ST._repo_file_drifted(Path("/nowhere"), "4fc0ac3",
                                                   "db/pool.py"))


class ContextSliceTests(unittest.TestCase):
    def test_hops_bound_the_slice_and_unknown_neighbours_are_ignored(self):
        stmts = {f"INIT-0001-BRN-01#{x}": {
            "id": f"INIT-0001-BRN-01#{x}", "artifact": "INIT-0001-BRN-01",
            "kind": "fact"} for x in ("F01", "F02", "F03")}
        edges = [
            {"from": "INIT-0001-BRN-01#F01", "to": "INIT-0001-BRN-01#F02"},
            {"from": "INIT-0001-BRN-01#F01", "to": "INIT-0001-BRN-01#F03"},
            {"from": "INIT-0001-BRN-01#F02", "to": "INIT-0001-BRN-01#F03"},
            {"from": "INIT-0001-BRN-01#F01", "to": "INIT-0001-BRN-01#F99"},
        ]
        one = ST.context_slice(stmts, edges, seed_ids=["INIT-0001-BRN-01#F01"],
                               hops=1)
        self.assertEqual({s["id"] for s in one["statements"]},
                         {f"INIT-0001-BRN-01#{x}" for x in ("F01", "F02", "F03")})
        zero = ST.context_slice(stmts, edges, seed_ids=["INIT-0001-BRN-01#F01"],
                                hops=0)
        self.assertEqual([s["id"] for s in zero["statements"]],
                         ["INIT-0001-BRN-01#F01"])


class StatementRenderingTests(unittest.TestCase):
    def test_a_source_anchor_renders_every_source_type(self):
        self.assertEqual(
            E._source_anchor({"type": "repo", "path": "a.py",
                              "commit": "4fc0ac3", "lines": [10, 20],
                              "symbol": "f"}),
            " [4fc0ac3 a.py:10#f](a.py:10#f)")
        self.assertEqual(
            E._source_anchor({"type": "repo", "path": "a.py",
                              "commit": "4fc0ac3"}),
            " [4fc0ac3 a.py](a.py)")
        self.assertEqual(
            E._source_anchor({"type": "command", "cmd": "pytest -q",
                              "observed": "ok"}),
            " [command pytest -q](pytest -q)")
        self.assertEqual(
            E._source_anchor({"type": "doc", "url": "https://e.com/d"}),
            " [doc https://e.com/d](https://e.com/d)")
        self.assertEqual(
            E._source_anchor({"type": "ruling", "ref": "R01"}),
            " [ruling R01](R01)")

    def test_a_statement_without_a_source_renders_one_line(self):
        line = E._statement_line({"id": "F01", "kind": "fact", "text": "Plain."},
                                 "INIT-0001-BRN-01")
        self.assertEqual(line, [
            '- <a id="INIT-0001-BRN-01#F01"></a>[`#F01`]'
            '(#INIT-0001-BRN-01#F01) **fact** — Plain.'])


class StatementPromptAndChangeTests(unittest.TestCase):
    def test_a_dispatch_prompt_carries_the_statement_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            init = Initiative("INIT-0001", Path(tmp),
                              Path(tmp) / ".executor" / "INIT-0001")
            s = {
                "policy": {"values": {"deadline_s": 600}},
                "tasks": {"INIT-0001-P01-T01": {
                    "title": "Router", "goal": "Verify JWT", "files": ["a.py"],
                    "accepts": ["pytest"],
                    "requirements": ["INIT-0001-CHTR-01#R01",
                                     "INIT-0001-CHTR-01#R99"],
                    "constraints": ["INIT-0001-CHTR-01#C01"]}},
                "statements": {
                    "INIT-0001-CHTR-01#R01": {
                        "id": "INIT-0001-CHTR-01#R01", "kind": "requirement",
                        "text": "Deterministic.", "scope": {}},
                    "INIT-0001-CHTR-01#C01": {
                        "id": "INIT-0001-CHTR-01#C01", "kind": "constraint",
                        "text": "No shared state.", "scope": {}},
                    "INIT-0001-BRN-01#F01": {
                        "id": "INIT-0001-BRN-01#F01", "kind": "fact",
                        "text": "Measured.", "scope": {"component": "storage"}},
                },
                "statement_edges": [],
            }
            sl = {"dispatch_id": "D00001", "entity": "INIT-0001-P01-T01",
                  "role": "impl", "schema": "report", "respond_to": "p.json",
                  "base": None,
                  "context": {"component": "storage",
                              "change_targets": {"statements": [
                                  "INIT-0001-BRN-01#F01",
                                  "INIT-0001-BRN-01#F99"]}}}
            text = E._render_prompt(init, s, sl)
        self.assertIn("## Statement context", text)
        self.assertIn("`INIT-0001-CHTR-01#C01` (constraint): No shared state.", text)
        self.assertNotIn("F99", text)

    def test_change_radius_names_criteria_and_drops_unknown_tasks(self):
        stmts = {
            "INIT-0001-CHTR-01#R01": {
                "id": "INIT-0001-CHTR-01#R01", "artifact": "INIT-0001-CHTR-01",
                "kind": "requirement", "scope": {}},
            "INIT-0001-P01#T99": {
                "id": "INIT-0001-P01#T99", "artifact": "INIT-0001-P01",
                "kind": "task"},
            "INIT-0001-VRFY-01#V01": {
                "id": "INIT-0001-VRFY-01#V01", "artifact": "INIT-0001-VRFY-01",
                "kind": "criterion"},
        }
        edges = [
            {"from": "INIT-0001-P01#T99", "to": "INIT-0001-CHTR-01#R01",
             "rel": "implements"},
            {"from": "INIT-0001-VRFY-01#V01", "to": "INIT-0001-CHTR-01#R01",
             "rel": "verifies"},
        ]
        fold_ = {"artifacts": {}, "edges": [], "plan_order": [], "tasks": {},
                 "statements": stmts, "statement_edges": edges}
        radius = E._blast_radius(
            fold_, {"statements": ["INIT-0001-CHTR-01#R01"]})
        self.assertEqual(radius["criteria"], ["V01"])
        self.assertEqual(radius["tasks"], [])


class VerifyFactsCheckTests(unittest.TestCase):
    def test_check_reports_statement_integrity_findings(self):
        live = Live()
        self.addCleanup(live.close)
        with mock.patch.object(E, "check_graph_integrity", return_value=[{
                "code": "stale_fact", "id": "INIT-0001-BRN-01#F01",
                "detail": "a.py changed"}]):
            report = E.check(live.init, verify_facts=True)
        self.assertIn("statement stale_fact (INIT-0001-BRN-01#F01): a.py changed",
                      report["problems"])


if __name__ == "__main__":
    unittest.main()
