# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Atri10
"""v3 Atomic Statement Graph: epistemic validation, typed edge matrix,
redraft-safe fold application, surgical blast radius, repo-drift checks, and
minimal context slicing.

Pure Python 3.11+ standard library only.
"""
from __future__ import annotations

import subprocess
from collections import defaultdict, deque
from pathlib import Path

from .paths import STATEMENT_PREFIXES, statement_id
from .schemas import (REL_KINDS, SOURCE_TYPES, STATEMENT, STATEMENT_KINDS,
                      STATEMENT_REF, STATEMENT_SCOPE, STATEMENT_SOURCE,
                      STATEMENT_STATUSES, validate)
from .store import Rejection

# Formal (from_kind, rel) -> allowed to_kinds edge matrix.
# Any edge outside this table is rejected structurally at ingest time.
ALLOWED_EDGES: dict[tuple[str, str], frozenset[str]] = {
    ("argument", "based_on"):    frozenset({"fact", "assumption", "argument", "decision", "requirement"}),
    ("argument", "supports"):    frozenset({"argument", "decision", "requirement"}),
    ("argument", "assumes"):     frozenset({"assumption"}),
    ("argument", "contradicts"): frozenset({"fact", "assumption", "argument", "decision", "constraint"}),
    ("argument", "satisfies"):   frozenset({"requirement", "constraint"}),

    ("decision", "based_on"):    frozenset({"fact", "assumption", "argument", "decision", "requirement"}),
    ("decision", "assumes"):     frozenset({"assumption"}),
    ("decision", "satisfies"):   frozenset({"requirement", "constraint"}),
    ("decision", "resolves"):    frozenset({"fact", "assumption", "argument", "decision", "constraint", "risk"}),

    ("fact", "supports"):        frozenset({"argument", "decision", "requirement", "assumption"}),
    ("fact", "contradicts"):     frozenset({"fact", "assumption", "argument", "decision", "constraint"}),

    ("requirement", "based_on"): frozenset({"fact", "assumption", "argument", "decision", "requirement"}),
    ("requirement", "assumes"):  frozenset({"assumption"}),
    ("requirement", "satisfies"): frozenset({"requirement", "constraint"}),

    ("constraint", "based_on"):  frozenset({"fact", "assumption", "argument", "decision", "constraint"}),
    ("constraint", "assumes"):   frozenset({"assumption"}),
    ("constraint", "contradicts"): frozenset({"fact", "assumption", "argument", "decision"}),

    ("risk", "based_on"):        frozenset({"fact", "assumption", "argument", "decision", "requirement", "constraint"}),
    ("risk", "assumes"):         frozenset({"assumption"}),

    ("task", "implements"):      frozenset({"requirement", "constraint", "decision"}),
    ("task", "based_on"):        frozenset({"fact", "argument", "decision", "risk"}),
    ("task", "assumes"):         frozenset({"assumption"}),

    ("criterion", "verifies"):   frozenset({"requirement", "constraint", "assumption", "risk"}),
    ("criterion", "based_on"):   frozenset({"fact", "decision", "requirement", "constraint"}),
}

ACYCLIC_RELS = frozenset({"based_on", "supersedes"})
BLAST_RELS = frozenset({"based_on", "supports", "assumes", "satisfies",
                        "implements", "verifies"})


def _check_source(src: dict, field: str) -> None:
    stype = src["type"]
    if stype == "repo":
        for req_k in ("path", "commit"):
            if not src.get(req_k):
                raise Rejection("missing_source_field", f"{field}.{req_k}",
                                "present for repo source", "missing")
        if "lines" in src and (len(src["lines"]) != 2 or src["lines"][1] < src["lines"][0]):
            raise Rejection("invalid_lines", f"{field}.lines",
                            "[start, end] with end >= start", str(src["lines"]))
    elif stype == "command":
        for req_k in ("cmd", "observed"):
            if not src.get(req_k):
                raise Rejection("missing_source_field", f"{field}.{req_k}",
                                "present for command source", "missing")
    elif stype == "doc":
        if not (src.get("ref") or src.get("url")):
            raise Rejection("missing_source_field", f"{field}.ref",
                            "ref or url for doc source", "missing")
    elif stype == "ruling":
        if not src.get("ref"):
            raise Rejection("missing_source_field", f"{field}.ref",
                            "ruling id (e.g. R01)", "missing")


def validate_statement(stmt: dict, field: str = "$") -> None:
    """Validate one statement atom structurally and enforce kind-specific
    epistemic invariants (concrete facts require source, no floating arguments)."""
    validate(stmt, STATEMENT, field)
    kind = stmt["kind"]
    want_prefix = STATEMENT_PREFIXES[kind]
    if not stmt["id"].startswith(want_prefix):
        raise Rejection(
            "prefix_mismatch", f"{field}.id",
            f"prefix '{want_prefix}' for kind '{kind}'", stmt["id"],
            f"a {kind} statement must use the '{want_prefix}' prefix (e.g. {want_prefix}01)",
        )
    if "source" in stmt:
        _check_source(stmt["source"], f"{field}.source")

    refs = stmt.get("refs") or []
    if kind == "fact" and "source" not in stmt:
        raise Rejection(
            "missing_source", f"{field}.source",
            "repo, command, doc, or ruling source", "missing",
            "a fact must cite verifiable evidence; use kind='assumption' if unverified",
        )
    if kind == "assumption" and not stmt.get("verify_by"):
        raise Rejection(
            "missing_verify_by", f"{field}.verify_by",
            "phase or criterion id", "missing",
            "every assumption must declare when or how it will be verified",
        )
    if kind == "argument" and len(refs) == 0:
        raise Rejection(
            "floating_argument", f"{field}.refs",
            ">= 1 typed reference", "0 refs",
            "arguments must cite at least one fact, assumption, or upstream claim",
        )
    if kind == "decision":
        if not stmt.get("cost_if_wrong"):
            raise Rejection("required", f"{field}.cost_if_wrong",
                            "cost_if_wrong", "missing")
        if len(refs) == 0:
            raise Rejection("floating_decision", f"{field}.refs",
                            ">= 1 typed reference", "0 refs")
    if kind == "requirement":
        for k in ("observable", "priority"):
            if not stmt.get(k):
                raise Rejection("required", f"{field}.{k}", k, "missing")
    if kind == "constraint":
        for k in ("observable", "enforced_by"):
            if not stmt.get(k):
                raise Rejection("required", f"{field}.{k}", k, "missing")
    if kind == "risk":
        for k in ("likelihood", "impact"):
            if not stmt.get(k):
                raise Rejection("required", f"{field}.{k}", k, "missing")
        if "mitigation" not in stmt:
            raise Rejection("required", f"{field}.mitigation",
                            "mitigation (string or null)", "missing")
    if kind == "criterion":
        if not stmt.get("procedure"):
            raise Rejection("required", f"{field}.procedure",
                            "verification procedure", "missing")
        if not any(r.get("rel") == "verifies" for r in refs):
            raise Rejection("missing_verifies_ref", f"{field}.refs",
                            "at least one ref with rel='verifies'", "none")


# ------------------------------------------------------------ extraction & fold

def extract_statements(aid: str, payload: dict) -> list[dict]:
    """Extract canonical statement records from a v3 artifact payload, and
    auto-project legacy v1/v2 requirements, constraints, criteria, and plan
    tasks so older journals participate seamlessly in the statement graph."""
    records: list[dict] = []
    seen_local: set[str] = set()

    for sec in payload.get("sections") or []:
        sec_id = sec.get("id", "")
        for st in sec.get("statements") or []:
            lid = st["id"]
            if lid in seen_local:
                raise Rejection("duplicate", f"$.sections.{sec_id}.statements",
                                "unique statement id within artifact", lid)
            seen_local.add(lid)
            cid = statement_id(aid, lid)
            records.append({
                "id": cid,
                "local_id": lid,
                "artifact": aid,
                "section": sec_id,
                "kind": st["kind"],
                "text": st["text"],
                "status": st.get("status") or ("unverified" if st["kind"] == "assumption" else "active"),
                "refs": list(st.get("refs") or []),
                "source": st.get("source"),
                "scope": st.get("scope") or {},
                "meta": {k: v for k, v in st.items()
                         if k not in ("id", "kind", "text", "status", "refs", "source", "scope")},
            })

    def _legacy_add(local_id: str, kind: str, text: str, refs: list[dict],
                    meta: dict, scope: dict | None = None):
        if local_id in seen_local:
            return
        seen_local.add(local_id)
        records.append({
            "id": statement_id(aid, local_id),
            "local_id": local_id,
            "artifact": aid,
            "section": "_legacy",
            "kind": kind,
            "text": text,
            "status": "active",
            "refs": refs,
            "source": None,
            "scope": scope or {},
            "meta": meta,
        })

    for r in payload.get("requirements") or []:
        _legacy_add(r["id"], "requirement", r["requirement"], [],
                    {"observable": r.get("observable", ""), "priority": "must"})
    for c in payload.get("constraints") or []:
        _legacy_add(c["id"], "constraint", c["constraint"], [],
                    {"observable": c.get("observable", ""), "enforced_by": "review"})
    for v in payload.get("criteria") or []:
        _legacy_add(v["id"], "criterion", v["criterion"], [],
                    {"procedure": v.get("procedure", "")})
    for t in payload.get("tasks") or []:
        _legacy_add(t["id"], "task", t.get("goal") or t.get("title", ""), [],
                    {"title": t.get("title", ""), "files": list(t.get("files") or [])},
                    scope={"file": (t.get("files") or [""])[0]} if t.get("files") else {})
    return records


def apply_statements(s: dict, aid: str, payload: dict) -> None:
    """Fold an artifact's statements into `s['statements']` and
    `s['statement_edges']`: prunes removed statements on redraft and marks
    targets of `rel='supersedes'` as superseded."""
    prefix = aid + "#"
    for sid in [k for k in s["statements"] if k.startswith(prefix)]:
        del s["statements"][sid]
    s["statement_edges"] = [ed for ed in s["statement_edges"]
                            if not ed["from"].startswith(prefix)]

    for st in extract_statements(aid, payload):
        s["statements"][st["id"]] = st
        for ref in st.get("refs") or []:
            tid, rel = ref["to"], ref["rel"]
            s["statement_edges"].append({"from": st["id"], "to": tid, "rel": rel})
            if rel == "supersedes" and tid in s["statements"]:
                s["statements"][tid]["status"] = "superseded"
                s["statements"][tid]["superseded_by"] = st["id"]


def validate_statement_graph(existing: dict[str, dict], existing_edges: list[dict],
                             aid: str, new_records: list[dict]) -> None:
    """Validate cross-document references, typed edge matrix, superseded-target
    rules, and DAG acyclicity before accepting a payload into the journal."""
    prefix = aid + "#"
    # On redraft, replace aid's prior statements & outgoing edges before checking.
    merged = {k: v for k, v in existing.items() if not k.startswith(prefix)}
    for rec in new_records:
        merged[rec["id"]] = rec
    prior_edges = [e for e in existing_edges if not e["from"].startswith(prefix)]

    new_edges: list[dict] = []
    for rec in new_records:
        fid = rec["id"]
        fkind = rec["kind"]
        for i, ref in enumerate(rec.get("refs") or []):
            tid = ref["to"]
            rel = ref["rel"]
            field = f"$.statements[{fid}].refs[{i}]"
            if tid == fid:
                raise Rejection("self_ref", field, "another statement id", tid)
            target = merged.get(tid)
            if target is None:
                raise Rejection("dangling_ref", field,
                                "an authored statement id", tid,
                                "cite only statements that exist in this initiative")
            if target.get("status") in ("superseded", "retracted") and rel != "supersedes":
                raise Rejection("stale_target", field,
                                "an active statement", f"{tid} ({target.get('status')})",
                                "cannot cite a superseded or retracted statement")
            tkind = target["kind"]
            if rel == "supersedes":
                if tkind != fkind:
                    raise Rejection("edge_type_mismatch", field,
                                    f"same kind ({fkind}) for supersedes", tkind)
            else:
                allowed = ALLOWED_EDGES.get((fkind, rel))
                if not allowed or tkind not in allowed:
                    raise Rejection(
                        "edge_type_mismatch", field,
                        f"valid target for ({fkind}, {rel})", tkind,
                        f"{fkind} cannot link to {tkind} via '{rel}'",
                    )
            new_edges.append({"from": fid, "to": tid, "rel": rel})

    # Cycle detection on ACYCLIC_RELS
    adj: dict[str, list[str]] = defaultdict(list)
    for e in prior_edges + new_edges:
        if e.get("rel") in ACYCLIC_RELS:
            adj[e["from"]].append(e["to"])

    color: dict[str, int] = {}

    def dfs(u: str) -> None:
        color[u] = 1
        for nxt in adj.get(u, ()):
            st = color.get(nxt, 0)
            if st == 1:
                raise Rejection("cycle", f"$.statements[{u}]",
                                "acyclic dependency graph", f"cycle via {nxt}")
            if st == 0:
                dfs(nxt)
        color[u] = 2

    for rec in new_records:
        if color.get(rec["id"], 0) == 0:
            dfs(rec["id"])


# ------------------------------------------------------------ surgical blast radius

def statement_blast_radius(statements: dict[str, dict], edges: list[dict],
                           seed_ids: set[str]) -> dict:
    """Compute exact transitive downstream impact from one or more changed
    statement IDs without reading prose."""
    reverse: dict[str, list[dict]] = defaultdict(list)
    for e in edges:
        if e.get("rel") in BLAST_RELS:
            reverse[e["to"]].append(e)

    hops: dict[str, int] = {}
    via: dict[str, str] = {}
    q: deque[str] = deque()
    for sid in sorted(seed_ids):
        if sid in statements:
            hops[sid] = 0
            via[sid] = "seed"
            q.append(sid)

    while q:
        cur = q.popleft()
        for e in reverse.get(cur, ()):
            nxt = e["from"]
            if nxt not in hops:
                hops[nxt] = hops[cur] + 1
                via[nxt] = e["rel"]
                q.append(nxt)

    impacted_artifacts = sorted({statements[sid]["artifact"]
                                 for sid in hops if sid in statements})
    impacted_tasks = sorted(sid for sid in hops
                            if statements.get(sid, {}).get("kind") == "task")
    impacted_criteria = sorted(sid for sid in hops
                               if statements.get(sid, {}).get("kind") == "criterion")
    return {
        "seeds": sorted(seed_ids & set(statements)),
        "statements": {sid: {"hop": hops[sid], "via": via[sid]} for sid in sorted(hops)},
        "artifacts": impacted_artifacts,
        "tasks": impacted_tasks,
        "criteria": impacted_criteria,
    }


# ------------------------------------------------------------ machine-checkable lints

def _repo_file_drifted(repo_root: Path, commit: str, rel_path: str) -> bool:
    """Return True if `rel_path` changed between `commit` and HEAD."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "--quiet", f"{commit}..HEAD", "--", rel_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        return res.returncode == 1
    except OSError:
        return False


def check_graph_integrity(statements: dict[str, dict], edges: list[dict],
                          *, repo_root: Path | None = None,
                          verify_facts: bool = False) -> list[dict]:
    """Run deterministic v3 integrity checks over the folded statement graph."""
    findings: list[dict] = []
    in_by_to: dict[str, list[dict]] = defaultdict(list)
    for e in edges:
        in_by_to[e["to"]].append(e)

    for sid, st in sorted(statements.items()):
        kind = st["kind"]
        status = st.get("status", "active")
        if status in ("superseded", "retracted"):
            continue

        src = st.get("source")
        if kind == "fact" and status == "active" and src and src.get("type") == "repo":
            if verify_facts and repo_root is not None:
                if _repo_file_drifted(repo_root, src["commit"], src["path"]):
                    findings.append({
                        "code": "stale_fact", "severity": "P0", "id": sid,
                        "detail": f"{src['path']} changed since {src['commit']}",
                    })

        if kind == "assumption" and status == "unverified":
            assumptions_in = [e["from"] for e in in_by_to.get(sid, ()) if e.get("rel") == "assumes"]
            if assumptions_in:
                findings.append({
                    "code": "unverified_assumption", "severity": "P1", "id": sid,
                    "detail": f"assumed by {', '.join(sorted(assumptions_in))}",
                })

        if kind == "requirement" and (st.get("meta") or {}).get("priority") == "must":
            # Only flag explicit v3 statements (not legacy v1/v2 projections without edges)
            if st.get("section") != "_legacy":
                verifiers = [e["from"] for e in in_by_to.get(sid, ()) if e.get("rel") == "verifies"]
                if not verifiers:
                    findings.append({
                        "code": "unverified_requirement", "severity": "P1", "id": sid,
                        "detail": "MUST requirement has no incoming verifies edge",
                    })

    resolves_targets = {e["to"] for e in edges if e.get("rel") == "resolves"}
    for e in edges:
        if e.get("rel") == "contradicts":
            if e["from"] not in resolves_targets and e["to"] not in resolves_targets:
                findings.append({
                    "code": "unresolved_contradiction", "severity": "P0", "id": e["from"],
                    "detail": f"{e['from']} contradicts {e['to']} with no resolving decision/ruling",
                })

    return findings


# ------------------------------------------------------------ scalable context slicing

def context_slice(statements: dict[str, dict], edges: list[dict], *,
                  component: str = "", seed_ids: list[str] | None = None,
                  hops: int = 2) -> dict:
    """Build a minimal, token-efficient subgraph for subagent dispatches on
    large initiatives."""
    seeds: set[str] = set(seed_ids or []) & set(statements)
    if component:
        for sid, st in statements.items():
            if (st.get("scope") or {}).get("component") == component:
                seeds.add(sid)

    adj: dict[str, set[str]] = defaultdict(set)
    for e in edges:
        adj[e["from"]].add(e["to"])
        adj[e["to"]].add(e["from"])

    kept: set[str] = set(seeds)
    frontier: set[str] = set(seeds)
    for _ in range(max(0, hops)):
        nxt: set[str] = set()
        for sid in frontier:
            for nb in adj.get(sid, ()):
                if nb not in kept and nb in statements:
                    kept.add(nb)
                    nxt.add(nb)
        frontier = nxt

    kept_edges = [e for e in edges if e["from"] in kept and e["to"] in kept]
    return {
        "seeds": sorted(seeds),
        "statements": [statements[sid] for sid in sorted(kept)],
        "edges": kept_edges,
    }
