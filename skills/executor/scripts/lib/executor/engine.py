# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Atri10
"""The kernel: fold the journal, decide the next action, ingest payloads.

fold       pure: journal -> state. The only interpretation of events.
emit_next  decides exactly one action and writes only when the run moves: a
           phase is entered, a gate opens, a worker is dispatched, a dispatch
           is abandoned, a preflight verdict is recorded, or the run escalates.
           A repeated poll returns the same instruction and writes nothing.
ingest     validates one payload against the schema, the state, the open
           dispatch it answers and git, then commits exactly one event. A
           rejection writes nothing.
check      read-only audit of the chain, edges, liveness, dispatches and layout.

Every write holds the store lock from the first read of the journal to the
last write, so the state a payload is validated against is the state it is
committed against.
"""
from __future__ import annotations

import calendar
import contextlib
import re
import subprocess
import threading
import time
from pathlib import Path

from .paths import (ARTIFACT_SEGMENTS, artifact_file, audit_file,
                    change_file, classify,
                    dispatch_id, dispatch_key, dispatches_dir,
                    docs_artifact_file, docs_artifact_md, docs_change_md,
                    docs_export_journal, docs_index_file, docs_index_md,
                    docs_init_dir, docs_plan_dir, docs_plan_file, docs_plan_md,
                    docs_report_file, docs_root, docs_task_md,
                    docs_verdict_file, fix_package_file, fix_report_file,
                    is_dispatch_id, journal_file, payload_file,
                    plan_audit_file, plan_file, plan_repair_file, preflight_file,
                    prompt_file, repair_file, review_package_file, run_root,
                    state_file, task_impl_report, task_spec_file,
                    view_task_file,
                    verdict_file, autonomy_file)
from .policy import default_state, effective_policy, normalize_autonomy, policy_sha
from .schemas import ARTIFACT_KINDS, schema_for, validate
from .statements import (apply_statements, check_graph_integrity,
                         extract_statements, statement_blast_radius,
                         validate_statement, validate_statement_graph)
from .store import (PHASES, ExecError, Initiative, Rejection, StoreLock,
                    append_event, atomic_write, init_store, json_text,
                    make_event,
                    next_seq, read_events, read_json, scan_journal, sha256,
                    verify_chain, write_json, write_json_if_changed)
from .views import (render_all, render_handoff_index, render_handoff_md,
                    render_report_md, render_verdict_md)


# A human sends these: a worker cannot approve its own gate, rule on its own
# concern, or stop the run. `halt` is here because a worker that can latch a
# halt can stop every other worker (audit D09).
HUMAN_KINDS = frozenset({"gate_decision", "ruling", "resume", "halt",
                         "change_request", "abandon"})
# While the run is halted only these may land: a human ending the halt, or the
# ruling the halt may be waiting on.
HALT_OPEN_KINDS = frozenset({"ruling", "resume"})
# Kinds that answer no dispatch. A human `abandon` is the exception among
# human kinds: it binds to the open dispatch it closes.
SLOT_FREE_KINDS = (HUMAN_KINDS - {"abandon"}) | {"merge"}
# Kinds the engine writes itself; a worker can never produce these.
ENGINE_KINDS = frozenset({"created", "phase_entered", "gate_opened",
                          "task_dispatched", "abandon", "preflight", "policy",
                          "change_scoped", "change_applied"})
WORKER_KINDS = (frozenset({"report", "heartbeat", "verdict", "spawn_error",
                           "needs_context", "evidence", "audit"})
                | frozenset(ARTIFACT_KINDS))
KNOWN_KINDS = ENGINE_KINDS | SLOT_FREE_KINDS | WORKER_KINDS
# Events that carry a dispatch id but do not close that dispatch.
NON_ANSWERING = frozenset({"heartbeat", "task_dispatched"})
# Schemas whose payload must echo the engine-minted round.
ROUND_SCHEMAS = frozenset({"verdict", "audit"})

PHASE_ARTIFACTS = {
    "intake": ["charter"], "discovery": ["options", "brainstorm"],
    "architecture": ["arch", "adr", "ifce"],
    "design": ["design"], "specification": ["spec", "risk", "vrfy"],
    "planning": ["plan"], "execution": [], "review": [],
    "plan_regression": [], "verification": [], "handoff": []}

# Pick-class phases: the gate is a choice a human makes between options, so no
# automatic pass may clear it. Mirrors v1 exec-gate's is_pick_phase, kept explicit so
# the engine never infers it.
PICK_PHASES = frozenset({"design", "specification"})
# Phases whose gate the engine must never clear unattended: the pick-class
# phases, where a human chooses between options, and handoff, where a human
# signs off on the finished run. Every other gate is structural.
NEVER_AUTO = PICK_PHASES | {"handoff"}


RULES_VERSION = "v3"
SUPPORTED_RULES = frozenset({"v2", "v3"})

_held = threading.local()


# ------------------------------------------------------------ locking

@contextlib.contextmanager
def _exclusive(idir: Path):
    """The store lock, re-entrant within a thread so helpers that write may run
    inside an outer locked section. Other threads and processes wait for the
    whole outer section."""
    key = str(idir)
    if getattr(_held, "key", None) == key:
        yield
        return
    with StoreLock(idir):
        _held.key = key
        try:
            yield
        finally:
            _held.key = None


# ------------------------------------------------------------ git

def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ExecError(f"git {' '.join(args)} failed: {r.stderr.strip()}",
                        "git_error")
    return r.stdout


def _safe_rev(rev) -> bool:
    """Agent-supplied revisions reach git as arguments: a leading '-' would be
    read as an option, and anything outside a plain rev charset is refused."""
    return (isinstance(rev, str) and not rev.startswith("-")
            and re.fullmatch(r"[A-Za-z0-9._/~^@{}-]+", rev) is not None)


def rev_exists(root: Path, rev: str) -> bool:
    return _safe_rev(rev) and subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{rev}^{{commit}}"],
        capture_output=True).returncode == 0


def path_at_rev(root: Path, rev: str, path: str) -> bool:
    return (_safe_rev(rev) and not path.startswith("-")
            and subprocess.run(["git", "-C", str(root), "cat-file", "-e",
                                f"{rev}:{path}"],
                               capture_output=True).returncode == 0)


def _plan_docs_commit(root: Path, init_id: str, pid: str) -> str:
    """The first commit on the initiative branch that touched this plan's folder:
    a plan must be cut after its documents exist, but updating them later is
    legitimate."""
    branch = f"initiative/{init_id}"
    if not rev_exists(root, branch):
        return ""
    rel = docs_plan_dir(root, init_id, pid).relative_to(root).as_posix()
    done = subprocess.run(["git", "-C", str(root), "log", "--reverse",
                           "--format=%H", branch, "--", rel],
                          capture_output=True, text=True)
    lines = [line for line in done.stdout.splitlines() if line]
    return lines[0] if done.returncode == 0 and lines else ""


def _require_plan_docs(init: Initiative, pid: str, base: str) -> None:
    """G8. The plan's documents must be committed on the initiative branch before
    its branch exists. Building on documents that were never committed is how a run
    loses its plan. Lineage is not checked: nothing records the initiative tip at
    plan approval, so a fork point cannot be verified without inventing one."""
    branch = f"initiative/{init.id}"
    if not rev_exists(init.root, branch):
        raise Rejection("initiative_branch_missing", "$.plan", f"branch {branch}",
                        "absent", f"create {branch} at the base tip and commit "
                                  f"docs/executor/{init.id}/ before implementing")
    if not _plan_docs_commit(init.root, init.id, pid):
        raise Rejection("projections_uncommitted", "$.plan",
                        f"the plan document of {pid} committed on {branch}",
                        "none", f"commit docs/executor/{init.id}/plans/{pid}/ "
                                f"on {branch} before implementing")


def _deps_in_base(root: Path, heads: dict[str, str], base: str) -> list[str]:
    """The dependencies whose head is not in `base`. Empty means the base carries
    the work the task depends on."""
    return sorted(t for t, h in heads.items()
                  if h and not _is_ancestor(root, _resolve(root, h), base))


def _require_dependencies(init: Initiative, s: dict, tid: str, base: str) -> None:
    """G9. A task must not start on a base that lacks a dependency's reported
    head; otherwise parallel work silently drops what it was built on."""
    t = s["tasks"][tid]
    heads = {}
    for ref in t.get("depends_on") or []:
        dep = ref if ref in s["tasks"] else f"{t['plan']}-{ref}"
        commits = (s["reports"].get(dep) or {}).get("commits") or []
        if commits:
            heads[dep] = commits[-1]
    missing = _deps_in_base(init.root, heads, base)
    if missing:
        raise Rejection("dependency_not_contained", "$.plan",
                        "a base containing every dependency head",
                        ", ".join(missing),
                        "merge the dependency into the plan branch, then "
                        "dispatch again")


def _require_integration_complete(init: Initiative, s: dict) -> None:
    """G10. Handoff signs off a run whose plans actually reached the initiative
    branch. A plan marked merged but absent from that line is the reported
    "plan branch never merged"."""
    branch = f"initiative/{init.id}"
    missing = []
    for pid, p in sorted(s["plans"].items()):
        sha = p.get("merge_sha") or ""
        if p.get("status") != "merged" or not sha:
            missing.append(pid)
        elif branch not in _branches_containing(init.root, sha):
            missing.append(pid)
    if missing:
        raise Rejection("integration_incomplete", "$.phase",
                        f"{branch} carrying every plan merge",
                        ", ".join(missing),
                        f"merge each plan into {branch} before handoff")


def _plan_base(root: Path, pid: str) -> str:
    """The tip of `plan/<PLAN-ID>`: the one base every implementation of a plan
    starts from. A missing branch is refused, never replaced by HEAD: HEAD is
    whatever branch happens to be checked out, which is how a plan ended up with
    thirteen different bases."""
    ref = f"plan/{pid}"
    if not rev_exists(root, ref):
        raise Rejection("missing_plan_branch", "$.plan", f"branch {ref}",
                        "absent", f"create {ref} at the initiative branch tip "
                                  f"before dispatching its tasks")
    return _git(root, "rev-parse", ref).strip()


BRANCH_CONVENTION = re.compile(
    r"^(?:feat|fix|chore|docs|refactor|test|perf|build|ci)"
    r"(?:\([a-z0-9._/-]+\))?: \S.*$")


def _branches_containing(root: Path, sha: str) -> set[str]:
    """The local branches that contain a commit. Empty when git cannot answer,
    which makes every containment rule fail closed."""
    try:
        text = _git(root, "branch", "--contains", sha)
    except ExecError:
        return set()
    return {line.replace("*", "").strip() for line in text.splitlines()
            if line.strip()}


def _commit_subjects(root: Path, base: str, head: str) -> list[str]:
    try:
        text = _git(root, "log", "--format=%s", f"{base}..{head}")
    except ExecError:
        return []
    return [line for line in text.splitlines() if line.strip()]


def _branch(root: Path) -> str:
    """The branch a dispatch forked from: the integration line its work must not
    be committed on (git rule G2). A detached HEAD records an empty name and the
    G2 check skips."""
    try:
        name = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    except ExecError:
        return ""
    return "" if name == "HEAD" else name


def _resolve(root: Path, rev: str) -> str:
    return _git(root, "rev-parse", "--verify", f"{rev}^{{commit}}").strip()


def _is_ancestor(root: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", str(root), "merge-base",
                           "--is-ancestor", a, b],
                          capture_output=True).returncode == 0


# ------------------------------------------------------------ fold

def fold(events: list[dict]) -> dict:
    """Pure: journal -> folded state. The single source of truth.

    `answered` maps each dispatch id to the digest of the payload that closed
    it (None when the engine closed it without an answer). Openness, base and
    context of a dispatch live in the journal too, so a lost file costs nothing.

    Artifact *bodies* are not folded. Each artifact keeps the distilled record
    the engine decides on — kind, status, round, cites, the ids its payload
    declares, its criteria and its `more_plans` flag — while the payload itself
    stays in the journal and in its canonical file. Folding the bodies made
    `state.json` 2.4 MB and every projection rewrite all of it (audit D13)."""
    s: dict = {
        "phase": "intake", "phase_state": {},
        "artifacts": {}, "critiques": {},
        "plans": {}, "plan_order": [],
        "tasks": {}, "verdicts": {}, "reports": {},
        "rulings": [], "evidence": {},
        "dispatches": {}, "answered": {}, "lost": {},
        "needs_ruling": [], "questions": [], "changes": {},
        "halt": None, "done": False, "entities": {}, "edges": [],
        "statements": {}, "statement_edges": [],
        "resume_epoch": 0,
        "policy": default_state(),
        "seq": len(events),
        "last_ts": events[-1]["ts"] if events else "",
    }
    for ev in events:
        _apply(s, ev)
    return s


def _crit_key(s: dict, target: str) -> str:
    """Critiques belong to the phase they happened in: plan_regression re-audits
    what planning already cleared, and must not inherit that verdict."""
    return f"{s['phase']}:{target}"


def _apply(s: dict, ev: dict) -> None:
    k, d, e = ev["kind"], ev.get("data") or {}, ev["entity"]
    did = ev.get("dispatch_id")
    if did and k not in NON_ANSWERING:
        s["answered"][did] = ev.get("payload_sha")
    if k == "created":
        _node(s, e, "initiative")
    elif k == "phase_entered":
        s["phase"] = d["phase"]
        s["phase_state"][d["phase"]] = "in_progress"
    elif k == "gate_opened":
        s["phase_state"][d["phase"]] = "gate_pending"
    elif k == "gate_decision":
        _apply_gate(s, d)
    elif k == "halt":
        s["halt"] = d.get("reason", "halted")
    elif k == "resume":
        s["halt"] = None
        s["resume_epoch"] += 1
    elif k in ARTIFACT_KINDS:
        _apply_artifact(s, k, e, d)
    elif k == "audit":
        _apply_audit(s, d)
    elif k == "task_dispatched":
        _apply_dispatch(s, ev, d)
    elif k == "abandon":
        _apply_lost(s, did, "abandoned", d.get("reason", "abandoned"),
                    counted=ev.get("actor") != "human")
    elif k == "spawn_error":
        _apply_lost(s, did, "spawn_error", d["error_class"])
    elif k == "report":
        _apply_report(s, e, {**d, "_seq": ev["seq"]})
    elif k == "heartbeat":
        if did in s["dispatches"]:
            s["dispatches"][did]["last_beat"] = ev["ts"]
    elif k == "verdict":
        _apply_verdict(s, e, d)
    elif k == "needs_context":
        t = s["tasks"].get(e)
        if t is not None:
            t.update(state="needs_context", question=d["question"])
        s["questions"].append({"task": e, "question": d["question"],
                               "ruled": False})
    elif k == "ruling":
        _apply_ruling(s, d)
    elif k == "preflight":
        _apply_preflight(s, d)
    elif k == "evidence":
        s["evidence"].setdefault(d["criterion"], []).append({**d, "_epoch": s["resume_epoch"]})
    elif k == "policy":
        s["policy"] = {**d, "recorded": True}
    elif k == "merge":
        s["plans"].setdefault(d["plan"], {"status": "draft"}).update(
            status="merged", merge_sha=d["merge_sha"])
    elif k == "change_request":
        _apply_change_request(s, e, d, ev["seq"])
    elif k == "change_scoped":
        _apply_change_scoped(s, d)
    elif k == "change_applied":
        c = s["changes"].get(e)
        if c is not None:
            c.update(state="applied", reason=d.get("reason", ""))


def _apply_gate(s: dict, d: dict) -> None:
    ph = d["phase"]
    if d["decision"] == "rejected":
        s["halt"] = f"gate {ph} rejected: {d.get('note') or 'no note'}"
        return
    s["phase_state"][ph] = "passed"          # approved or waived
    if ph == "handoff":
        s["done"] = True


def _artifact_record(kind: str, d: dict) -> dict:
    """What the engine needs to decide about an artifact, and nothing more.

    `ids` is the union of the requirement, constraint, criterion and component
    ids the payload declares — exactly what `_known_ids` used to recompute from
    the whole body on every call."""
    ids: set[str] = set()
    for key in ("requirements", "constraints", "criteria"):
        ids |= {x["id"] for x in d.get(key, [])
                if isinstance(x, dict) and "id" in x}
    ids |= {c["id"] for c in d.get("components", [])
            if isinstance(c, dict) and "id" in c}
    return {"kind": kind, "status": "drafted",
            "title": d.get("title", ""), "summary": d.get("summary", ""),
            "cites": list(d.get("cites", [])), "ids": sorted(ids),
            "component": d.get("component", ""),
            "criteria": list(d.get("criteria", [])),
            "components": list(d.get("components", [])),
            "more_plans": bool(d.get("more_plans"))}


def _apply_artifact(s: dict, kind: str, aid: str, d: dict) -> None:
    rec = _artifact_record(kind, d)
    cur = s["artifacts"].get(aid)
    if cur is None:
        s["artifacts"][aid] = {**rec, "round": 1}
    else:
        cur.update(rec)
        cur["round"] = cur["round"] + 1
    _node(s, aid, "artifact")
    for c in d.get("cites", []):
        _edge(s, aid, c, "cites")
    apply_statements(s, aid, d)
    crit = s["critiques"].get(_crit_key(s, aid))
    if crit is not None and crit["status"] == "fail":
        crit["status"] = "repaired"          # a re-drafted artifact is a repair
    if kind == "plan":
        s["plans"].setdefault(aid, {"status": "draft"})
        if aid not in s["plan_order"]:
            s["plan_order"].append(aid)
        _apply_plan_tasks(s, aid, d.get("tasks", []))


def _apply_plan_tasks(s: dict, pid: str, rows: list[dict]) -> None:
    """A redrafted plan updates the tasks that have not started and drops the
    ones it no longer lists. A task already under way keeps its contract."""
    wanted = {f"{pid}-{t['id']}": t for t in rows}
    for tid, t in list(s["tasks"].items()):
        if t["plan"] == pid and tid not in wanted and t["state"] == "pending":
            del s["tasks"][tid]
    for tid, row in wanted.items():
        fields = {"title": row["title"], "goal": row["goal"],
                  "files": row["files"], "accepts": row["accepts"],
                  "depends_on": row.get("depends_on", []),
                  # the dependency data a regression pass reads (audit D15)
                  "provides": row.get("provides", []),
                  "consumes": row.get("consumes", []),
                  "requirements": row.get("requirements", []),
                  "constraints": row.get("constraints", [])}
        cur = s["tasks"].get(tid)
        if cur is None:
            s["tasks"][tid] = {"state": "pending", "round": 0, "fix_rounds": 0,
                               "plan": pid, "base": None, **fields}
            _node(s, tid, "task")
            _edge(s, pid, tid, "contains")
        elif cur["state"] == "pending":
            cur.update(fields)


def _next_change_id(s: dict) -> str:
    """Mint the next change id: CR-0001, CR-0002, ... Dense and per-initiative,
    so a change is citable and its id says nothing about the journal."""
    used = {int(cid.split("-")[1]) for cid in s["changes"]
            if cid.startswith("CR-") and cid.split("-")[1].isdigit()}
    n = 1
    while n in used:
        n += 1
    return f"CR-{n:04d}"


def _apply_change_request(s: dict, cid: str, d: dict, seq: int) -> None:
    s["changes"][cid] = {"id": cid, "title": d["title"],
                         "requested_by": d["requested_by"], "why": d["why"],
                         "change": d["change"], "note": d.get("note", ""),
                         "state": "requested", "seq": seq,
                         "radius": None, "baselines": None, "reason": ""}


def _apply_change_scoped(s: dict, d: dict) -> None:
    c = s["changes"].get(d["id"])
    if c is None:
        return
    c.update(state="scoped", radius=d["radius"], baselines=d["baselines"])
    # An affected criterion must be re-proven: dropping its evidence is what
    # makes "proven" mean "proven after the change".
    for cid in d["radius"]["criteria"]:
        s["evidence"].pop(cid, None)


def _last_report_seq(s: dict, tid: str) -> int:
    return int((s["reports"].get(tid) or {}).get("_seq", 0))


def _blast_radius(s: dict, change: dict) -> dict:
    """Who is affected by a change, from fold dependency data only.

    Owning artifacts come from the ids the artifacts declare; criteria come from
    the ids their `cites` name; tasks come from the requirement/constraint links
    their rows declare, closed over `depends_on`. No prose is read. When no task
    declares a changed id the radius falls back to the plans that cite the owning
    artifact and says `coarse`, so a reader knows the difference."""
    seeds: set[str] = set()
    for key in ("requirements", "constraints", "criteria"):
        seeds |= set(change.get(key, []))
    named_art = set(change.get("artifacts", []))
    stmt_seeds = set(change.get("statements", []))
    stmt_radius = (statement_blast_radius(s.get("statements") or {},
                                          s.get("statement_edges") or [],
                                          stmt_seeds)
                   if stmt_seeds else None)
    if stmt_radius:
        named_art |= set(stmt_radius["artifacts"])
    artifacts: dict[str, str] = {}
    for aid, a in s["artifacts"].items():
        if aid in named_art:
            artifacts[aid] = "named"
        elif set(a.get("ids", [])) & seeds:
            artifacts[aid] = "owns"
    criteria: dict[str, str] = {}
    for a in s["artifacts"].values():
        if a["kind"] != "vrfy":
            continue
        for crit in a.get("criteria", []):
            cites = set(crit.get("cites", []))
            if crit["id"] in change.get("criteria", []):
                criteria[crit["id"]] = "named"
            elif cites & seeds or cites & set(artifacts):
                criteria[crit["id"]] = "cites"
    changed = True
    while changed:                      # reverse cite closure
        changed = False
        for ed in s["edges"]:
            if ed["kind"] != "cites":
                continue
            src, dst = ed["from"], ed["to"]
            if dst in artifacts and src in s["artifacts"] and src not in artifacts:
                artifacts[src] = "cites"
                changed = True
    plans = {pid for pid in s["plan_order"]
             if set(s["artifacts"].get(pid, {}).get("cites", [])) & set(artifacts)}
    tasks: dict[str, str] = {}
    bound = [tid for tid, row in s["tasks"].items()
             if set(row.get("requirements", [])) & seeds
             or set(row.get("constraints", [])) & seeds]
    for tid in bound:
        tasks[tid] = "binds"
    coarse = not bound
    if coarse:
        for tid, row in s["tasks"].items():
            if row["plan"] in plans:
                tasks[tid] = "plan"
    if stmt_radius:
        for sid in stmt_radius["tasks"]:
            local = sid.split("#", 1)[1] if "#" in sid else sid
            plan_prefix = sid.split("#", 1)[0] if "#" in sid else ""
            full_tid = f"{plan_prefix}-{local}" if plan_prefix else sid
            if full_tid in s["tasks"]:
                tasks[full_tid] = "statement"
        for cid in stmt_radius["criteria"]:
            local = cid.split("#", 1)[1] if "#" in cid else cid
            criteria.setdefault(local, "statement")
    for tid in change.get("tasks", []):
        if tid in s["tasks"]:
            tasks[tid] = "named"
    changed = True
    while changed:                      # dependents closure
        changed = False
        for tid, row in s["tasks"].items():
            if tid in tasks:
                continue
            deps = {f"{row['plan']}-{d}" for d in row.get("depends_on", [])}
            if deps & set(tasks):
                tasks[tid] = "depends"
                changed = True
    plans |= {s["tasks"][tid]["plan"] for tid in tasks}
    return {"artifacts": sorted(artifacts), "plans": sorted(plans),
            "tasks": sorted(tasks), "criteria": sorted(criteria),
            "docs": sorted([f"artifacts/{a}" for a in artifacts]
                           + [f"plans/{p}" for p in plans]
                           + [f"plans/{s['tasks'][t]['plan']}/tasks/{t}"
                              for t in tasks]),
            "coarse": coarse,
            "reasons": {"artifacts": artifacts, "tasks": tasks}}


def _change_baselines(s: dict, radius: dict) -> dict:
    return {"artifact_round": {aid: s["artifacts"][aid]["round"]
                               for aid in radius["artifacts"]},
            "critique_round": {aid: _audit_rounds(s, aid)
                               for aid in radius["artifacts"]},
            "task_report": {tid: _last_report_seq(s, tid)
                            for tid in radius["tasks"]},
            "criteria": {cid: len(s["evidence"].get(cid, []))
                         for cid in radius["criteria"]}}


def _apply_audit(s: dict, d: dict) -> None:
    tgt = d["target"]
    c = s["critiques"].setdefault(_crit_key(s, tgt),
                                  {"round": 0, "status": None, "open": []})
    c["round"] = d["round"]
    art = s["artifacts"].get(tgt)
    if d["verdict"] == "PASS":
        c.update(status="clean", open=[])
        if art is not None:
            art["status"] = "cleared"
    else:
        c.update(status="fail",
                 open=[f for f in d.get("findings", [])
                       if f.get("status", "open") == "open"])
        if art is not None:
            art["status"] = "under_audit"


def _apply_dispatch(s: dict, ev: dict, d: dict) -> None:
    did, e = ev["dispatch_id"], ev["entity"]
    s["dispatches"][did] = {"entity": e, "role": d["role"],
                            "schema": d["schema"],
                            "respond_to": d["respond_to"],
                            "base": d.get("base"),
                            "context": d.get("context") or {}, "at": ev["ts"]}
    if d["schema"] in ARTIFACT_KINDS:
        _node(s, e, "artifact")          # the artifact this dispatch authors
    t = s["tasks"].get(e)
    if t is not None:
        t.update(prior_state=t["state"], state="dispatched", role=d["role"],
                 schema=d["schema"], dispatch_id=did, base=d.get("base"))
    _edge(s, did, e, "dispatched")


def _apply_lost(s: dict, did: str | None, key: str, value: str,
                counted: bool = True) -> None:
    """A dispatch closed without an answer: the worker never started (spawn
    error) or went silent past its deadline (abandon). The task returns to the
    state it was dispatched from. The loss counts against the retry cap only
    when a worker failure caused it; a human abandon records a decision, not
    a failure, and never consumes retry budget."""
    dsp = s["dispatches"].get(did)
    if dsp is None:
        return
    dsp[key] = value
    if counted:
        rnd = (dsp.get("context") or {}).get("round", 0)
        lk = f"{dsp['entity']}:{dsp['schema']}:{rnd}"
        s["lost"][lk] = s["lost"].get(lk, 0) + 1
    t = s["tasks"].get(dsp["entity"])
    if t is not None:
        t["state"] = t.get("prior_state", "pending")


def _apply_report(s: dict, tid: str, d: dict) -> None:
    t = s["tasks"].get(tid)
    s["reports"][tid] = d
    if t is not None:
        t["state"] = "blocked" if d["result"] == "BLOCKED" else "reported"
        if d["result"] == "BLOCKED":
            t["question"] = f"BLOCKED: {d['summary']}"
    for concern in d.get("concerns", []):
        s["needs_ruling"].append({"task": tid, "concern": concern,
                                  "ruled": False})
    if d["result"] == "BLOCKED":
        s["needs_ruling"].append({"task": tid, "ruled": False,
                                  "concern": f"BLOCKED: {d['summary']}"})


def _apply_verdict(s: dict, tid: str, d: dict) -> None:
    s["verdicts"][f"{tid}-R{d['round']:02d}"] = d
    t = s["tasks"].get(tid)
    if t is None:
        return
    t["round"] = d["round"]
    clean = (d["spec_verdict"] == "PASS"
             and d["quality_verdict"] in s["policy"]["values"]["clean_quality"])
    t["state"] = "complete" if clean else "fix_needed"
    if not clean:
        t["fix_rounds"] += 1


def _apply_ruling(s: dict, d: dict) -> None:
    """A ruling clears the concerns it names and frees the task it is about.
    A freed task resumes the state it was in before the question, so a question
    raised during review resumes review, not implementation."""
    s["rulings"].append(d)
    if d.get("stop"):
        s["halt"] = d["decision"]
    tgt, quoted = d.get("for_task"), d.get("answered")
    if tgt in s["changes"]:
        _record_change_withdrawal(s, tgt, d.get("decision", ""))
    for n in s["needs_ruling"]:
        if tgt and n["task"] == tgt:
            n["ruled"] = True
    freed = {tgt} if tgt else set()
    for q in s["questions"]:
        if (tgt and q["task"] == tgt) or (quoted and quoted in q["question"]):
            q["ruled"] = True
            freed.add(q["task"])
    for tid in freed:
        t = s["tasks"].get(tid)
        if t is not None and t["state"] in ("blocked", "needs_context"):
            t["state"] = t.get("prior_state", "pending")


def _record_change_withdrawal(s: dict, cid: str, reason: str) -> None:
    """A human ruling naming a change stops the regression lane. It does not
    undo work already dispatched: the journal is append-only, and the record
    shows both the request and the withdrawal."""
    s["changes"][cid].update(state="withdrawn", reason=reason)


def _apply_preflight(s: dict, d: dict) -> None:
    pid = d["plan"]
    s["plans"].setdefault(pid, {"status": "draft"})["preflight"] = d["verdict"]
    for c in d.get("conflicts", []):
        s["needs_ruling"].append({"task": pid, "ruled": False,
                                  "concern": f"file overlap: {c['tasks']} "
                                             f"share {c['files']}"})


def _node(s: dict, nid: str, ntype: str) -> None:
    s["entities"].setdefault(nid, {"type": ntype})


def _edge(s: dict, a: str, b: str, kind: str) -> None:
    edge = {"from": a, "to": b, "kind": kind}
    if edge not in s["edges"]:
        s["edges"].append(edge)


# ------------------------------------------------------------ small helpers

def _clock(now: float | None) -> float:
    return time.time() if now is None else now


def _iso2epoch(ts) -> float:
    """UTC ISO timestamp to epoch seconds. timegm reads it as UTC; mktime would
    read it as local time and drift on every non-UTC host. An unreadable stamp
    raises: read as epoch zero it would make every such dispatch look a billion
    seconds silent and get abandoned on the next poll."""
    try:
        return float(calendar.timegm(time.strptime(str(ts), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError) as exc:
        raise ExecError(f"unreadable timestamp {ts!r}", "bad_timestamp") from exc


def _silent_for(dsp: dict, now: float) -> float:
    """Seconds since the dispatch last showed life. A stamp that cannot be
    read — malformed, or absent entirely — counts as no silence: a dispatch
    is judged dead on evidence, never on bad data."""
    stamp = dsp.get("last_beat") or dsp.get("at")
    if not stamp:
        return 0.0
    try:
        return now - _iso2epoch(stamp)
    except ExecError:
        return 0.0


def _next_phase(ph: str) -> str | None:
    i = PHASES.index(ph) + 1
    return PHASES[i] if i < len(PHASES) else None


def _criteria_defs(s: dict) -> list[dict]:
    out: list[dict] = []
    for a in s["artifacts"].values():
        if a["kind"] == "vrfy":
            out.extend(a.get("criteria", []))
    return out


def _settled(s: dict, crit: dict) -> bool:
    """A criterion is discharged by its latest verdict when the criterion accepts
    that verdict. `proven` is the default; `unavailable` counts only when the
    artifact author declared it through `accepts`."""
    runs = s["evidence"].get(crit["id"], [])
    return bool(runs) and runs[-1]["verdict"] in crit.get("accepts", ["proven"])


def _last_findings(s: dict, tid: str) -> list[dict]:
    mine = [v for v in s["verdicts"].values() if v["task"] == tid]
    return mine[-1].get("findings", []) if mine else []


def _action(word: str, init_id: str, **kw) -> dict:
    return {"action": word, "initiative": init_id, **kw}


def _known_ids(s: dict) -> set[str]:
    """Ids a citation may name: an authored artifact, a task, a plan, a
    criterion, or a requirement or constraint inside an authored artifact. A
    dispatch that has not produced its artifact yet is not a citable id."""
    known = set(s["artifacts"]) | set(s["tasks"]) | set(s["plans"])
    for a in s["artifacts"].values():
        known |= set(a.get("ids", []))
    return known


def _kind_of(s: dict, aid: str) -> str:
    return "plan" if aid in s["plan_order"] else s["artifacts"][aid]["kind"]


def _phase_artifacts(s: dict, ph: str) -> list[str]:
    kinds = set(PHASE_ARTIFACTS.get(ph, []))
    return [aid for aid, a in s["artifacts"].items() if a["kind"] in kinds]


def _more_plans_wanted(s: dict) -> bool:
    """The planner says whether another plan is needed. No plan yet means one is."""
    if not s["plan_order"]:
        return True
    return bool(s["artifacts"][s["plan_order"][-1]].get("more_plans"))


def _write_text(path: Path, text: str) -> None:
    atomic_write(path, text.encode("utf-8"))


# ------------------------------------------------------------ journal writes

def _event(init: Initiative, actor: str, kind: str, entity: str, data: dict,
           dispatch_id_: str | None = None,
           payload_sha: str | None = None) -> dict:
    """The next chained event, not yet appended. Callers hold the lock."""
    return make_event(init.idir, actor, kind, entity, data,
                      dispatch_id=dispatch_id_, payload_sha=payload_sha)


def _append(init: Initiative, ev: dict) -> dict:
    append_event(init.idir, ev)
    init.events.append(ev)
    return ev


def _record(init: Initiative, actor: str, kind: str, entity: str, data: dict,
            dispatch_id_: str | None = None) -> dict:
    """An engine write: the caller holds the lock."""
    return _append(init, _event(init, actor, kind, entity, data, dispatch_id_))


def _sync_policy(init: Initiative) -> dict:
    """Journal the effective policy when it differs from the one in force. The
    caller holds the lock. Ingest calls this only after every check has passed,
    so a rejected payload journals no policy change."""
    values, sources, sha = effective_policy(init.root, init.id, init.idir)
    state = fold(init.events)["policy"]
    if not state["recorded"] or state["sha"] != sha:
        _record(init, "engine", "policy", init.id,
                {"values": values, "sources": sources, "sha": sha})
    return values


def _project(init: Initiative) -> None:
    """Refresh the fold cache and every projection after a journal change.

    The committed index is written on *every* projection, not only at handoff:
    it is a pure function of the fold, so it cannot drift, and a tracked store
    without it is unusable mid-run (audit D08). The journal export stays
    handoff-only — it is a durable snapshot, not a projection."""
    s = fold(init.events)
    write_json_if_changed(state_file(init.idir),
                          s | {"last_seq": len(init.events)})
    render_all(init)
    _write_changes(init, s)
    _export_index(init, s)
    if s["done"]:
        _export_journal(init)


def change_files(init: Initiative, cid: str, c: dict) -> dict:
    """Both stores' record of one change: the request, its radius and its
    state. A projection of the fold, like every other."""
    return {change_file(init.idir, cid): json_text(c),
            docs_change_md(init.root, init.id, cid): _render_change(c)}


def _write_changes(init: Initiative, s: dict) -> None:
    for cid, c in sorted(s["changes"].items()):
        _write_files(change_files(init, cid, c))


def _render_change(c: dict) -> str:
    lines = [f"# {c['id']} — {c['title']}", "",
             f"- state: **{c['state']}**",
             f"- requested by: {c['requested_by']}",
             f"- why: {c['why']}"]
    if c.get("note"):
        lines.append(f"- note: {c['note']}")
    ch = c.get("change") or {}
    for key in ("requirements", "constraints", "criteria", "artifacts",
                "tasks"):
        if ch.get(key):
            lines.append(f"- {key}: " + ", ".join(f"`{x}`" for x in ch[key]))
    r = c.get("radius")
    if r:
        scope = "coarse: no task binds a changed id" if r["coarse"] \
            else "task-scoped"
        lines += ["", f"## Blast radius ({scope})", "",
                  "| kind | ids |", "|---|---|"]
        for key in ("artifacts", "plans", "tasks", "criteria"):
            lines.append(f"| {key} | "
                         + (", ".join(f"`{x}`" for x in r[key]) or "-") + " |")
        if r.get("docs"):
            lines += ["", "**affected committed docs:**",
                      *[f"- `{d}`" for d in r["docs"]]]
    if c.get("reason"):
        lines += ["", f"reason: {c['reason']}"]
    return "\n".join(lines) + "\n"


def index_files(init: Initiative, s: dict) -> dict:
    """The committed index, machine and human forms, as text."""
    return {docs_index_file(init.root, init.id):
            json_text(render_handoff_index(init.id, s)),
            docs_index_md(init.root, init.id):
            render_handoff_md(init.id, s)}


def _export_index(init: Initiative, s: dict) -> None:
    write_json_if_changed(docs_index_file(init.root, init.id),
                          render_handoff_index(init.id, s))
    _write_text(docs_index_md(init.root, init.id),
                render_handoff_md(init.id, s))


def _export_journal(init: Initiative) -> None:
    """The durable handoff snapshot: a byte copy of the journal, deterministic,
    so a re-export rewrites identical bytes."""
    atomic_write(docs_export_journal(init.root, init.id),
                 journal_file(init.idir).read_bytes())


# ------------------------------------------------------------ dispatches

def _open_slots(s: dict) -> list[dict]:
    """Dispatches the journal records and nothing has answered, in id order.
    Openness, base and context come from the journal alone."""
    return [{"dispatch_id": did, "entity": d["entity"], "schema": d["schema"],
             "role": d["role"], "respond_to": d["respond_to"],
             "base": d["base"], "context": d["context"]}
            for did, d in sorted(s["dispatches"].items(),
                                 key=lambda kv: dispatch_key(kv[0]))
            if did not in s["answered"]]


def _open_for(s: dict, entity: str, schema: str | None = None) -> dict | None:
    for sl in _open_slots(s):
        if sl["entity"] == entity and (schema is None or sl["schema"] == schema):
            return sl
    return None


def open_dispatches(init: Initiative) -> list[dict]:
    """What a worker may still answer, in id order. Reads the journal and
    writes nothing, so it is safe at any time."""
    return _open_slots(fold(read_events(init.idir)))


def _dispatch_action(init: Initiative, sl: dict) -> dict:
    return _action("DISPATCH", init.id, entity=sl["entity"], role=sl["role"],
                   schema=sl["schema"], dispatch_id=sl["dispatch_id"],
                   respond_to=sl["respond_to"], cwd=str(init.root),
                   prompt=str(prompt_file(init.idir, sl["dispatch_id"])),
                   base=sl["base"], context=sl["context"])


# ------------------------------------------------------------ emit next

def emit_next(init: Initiative, now: float | None = None) -> dict:
    """Decide exactly one action, plus a resume manifest. Idempotent: while a
    dispatch is open, polling returns the same instruction and writes nothing."""
    with _exclusive(init.idir):
        init.reload()
        before = len(init.events)
        _sync_policy(init)
        act = _decide(init, fold(init.events), _clock(now))
        if len(init.events) != before:
            _project(init)
        act["resume"] = _manifest(init, fold(init.events))
        return act


def _manifest(init: Initiative, s: dict) -> dict:
    """What a cold pump needs to resume with no history."""
    return {
        "initiative": init.id,
        "phase": s["phase"],
        "phase_state": s["phase_state"].get(s["phase"], "-"),
        "last_event": init.events[-1]["kind"] if init.events else None,
        "last_seq": len(init.events),
        "open_concerns": sum(1 for n in s["needs_ruling"] if not n["ruled"]),
        "open_slots": len(_open_slots(s)),
        "tasks_done": sum(1 for t in s["tasks"].values()
                          if t["state"] == "complete"),
        "tasks_total": len(s["tasks"]),
    }


def _decide(init: Initiative, s: dict, now: float) -> dict:
    if s["halt"]:
        return _action("HALT", init.id, reason=s["halt"])
    if s["done"]:
        return _action("DONE", init.id)
    unruled = [n for n in s["needs_ruling"] if not n["ruled"]]
    if unruled:
        return _action("ASK", init.id, topic=unruled[0]["concern"],
                       task=unruled[0]["task"])
    # A change is absorbed by the phase's work, so it waits while the phase is
    # asking the human to approve its result: re-running work under a gate that
    # is about to pass would invalidate the decision being taken.
    if s["phase_state"].get(s["phase"]) != "gate_pending":
        lane = _change_work(init, s, now)
        if lane is not None:
            return lane
    ph = s["phase"]
    pstate = s["phase_state"].get(ph)
    if pstate == "passed":
        nxt = _next_phase(ph)
        return _enter(init, nxt) if nxt else _action("DONE", init.id)
    if pstate is None:
        return _enter(init, ph)
    if pstate == "gate_pending":
        return _action("GATE", init.id, phase=ph)
    work = _phase_work(init, s, ph, now)
    return work if work is not None else _open_gate(init, s, ph, now)


def _change_work(init: Initiative, s: dict, now: float):
    """One step of the regression lane, in change-id order. A change is a
    first-class journaled object: requested -> scoped (radius journalled) ->
    revise, re-audit, re-dispatch, re-prove -> applied. Every step is a pure
    function of the fold, so a repeated poll writes nothing new."""
    open_ = [c for c in s["changes"].values()
             if c["state"] in ("requested", "scoped")]
    for c in sorted(open_, key=lambda x: x["seq"]):
        if c["state"] == "requested":
            radius = _blast_radius(s, c["change"])
            _record(init, "engine", "change_scoped", c["id"],
                    {"id": c["id"], "radius": radius,
                     "baselines": _change_baselines(s, radius)})
            return _action("CHANGE-SCOPE", init.id, change=c["id"],
                           radius=radius)
        act = _change_advance(init, s, c, now)
        if act is not None:
            return act
    return None


def _change_advance(init: Initiative, s: dict, c: dict, now: float):
    radius, base = c["radius"], c["baselines"]
    ctx = {"change": c["id"], "change_summary": c["title"],
           "change_targets": c["change"], "note": c["note"]}
    for aid in radius["artifacts"]:
        if s["artifacts"][aid]["round"] <= base["artifact_round"][aid]:
            return _dispatch(init, s, "repair", aid, _kind_of(s, aid), now=now,
                             context={**ctx, "round": _audit_rounds(s, aid) + 1,
                                      "findings": []})
    for aid in radius["artifacts"]:
        if _audit_rounds(s, aid) <= base["critique_round"][aid]:
            return _dispatch(init, s, "audit", aid, "audit", now=now,
                             context={"round": _audit_rounds(s, aid) + 1,
                                      "findings": [], "change": c["id"]})
    # Past execution the impl/review cycle is offline: a lane cannot
    # re-implement anything, so tasks are never re-dispatched. Re-proof is the
    # criteria radius's job; a criterion that fails escalates to a human, and
    # work that genuinely needs new code is a plan redraft, not a lane.
    terminal = PHASES.index(s["phase"]) > PHASES.index("execution")
    if not terminal:
        for tid in _change_order(s, radius["tasks"]):
            row = s["tasks"].get(tid)
            if row is None or row["state"] not in ("pending", "complete"):
                continue                # in flight: the ordinary loop owns it
            if row["state"] == "complete" and _last_report_seq(s, tid) > c["seq"]:
                continue                # already redone since the change
            if not _ready(s, row):
                continue
            base = _plan_base(init.root, row["plan"])
            _require_plan_docs(init, row["plan"], base)
            _require_dependencies(init, s, tid, base)
            return _dispatch(init, s, "impl", tid, "report", now=now,
                             base=base, context=ctx)
    defs = {x["id"]: x for x in _criteria_defs(s)}
    for cid in radius["criteria"]:
        crit = defs.get(cid, {"id": cid})
        if _settled(s, crit):
            continue
        return _dispatch(init, s, "evidence", cid, "evidence", now=now,
                         context={"criterion": crit.get("criterion", ""),
                                  "procedure": crit.get("procedure", ""),
                                  "change": c["id"]})
    # Nothing left to dispatch. Close only when the work is actually done.
    for tid in radius["tasks"]:
        row = s["tasks"].get(tid)
        if row is None:
            continue
        if terminal:
            # A terminal task is satisfied where it stands; one a lane already
            # re-discharged before the upgrade counts through its fresh report.
            if row["state"] == "complete" or _last_report_seq(s, tid) > c["seq"]:
                continue
            return None                 # in flight: wait for the report
        if row["state"] != "complete" or _last_report_seq(s, tid) <= c["seq"]:
            return None                 # in flight or not redone yet
    reason = "absorbed" if (radius["tasks"] or radius["artifacts"]) else "no_impact"
    _record(init, "engine", "change_applied", c["id"],
            {"id": c["id"], "reason": reason})
    return _action("CHANGE-DONE", init.id, change=c["id"], reason=reason)


def _change_order(s: dict, tids: list[str]) -> list[str]:
    """Affected tasks in plan order, then id order: the order a reader expects
    and the order the dependency check needs."""
    return sorted(tids, key=lambda t: (s["tasks"][t]["plan"]
                                       if t in s["tasks"] else "", t))


def _ready(s: dict, row: dict) -> bool:
    for dep in row.get("depends_on", []):
        other = s["tasks"].get(f"{row['plan']}-{dep}")
        if other is not None and other["state"] != "complete":
            return False
    return True


def _enter(init: Initiative, phase: str) -> dict:
    _record(init, "engine", "phase_entered", init.id, {"phase": phase})
    return _action("PHASE-ENTER", init.id, phase=phase)


def _open_gate(init: Initiative, s: dict, ph: str, now: float) -> dict:
    """Open the gate for a phase that has no work left. A structural phase whose
    journaled autonomy mode is gate or allow clears itself here, recorded as an
    automatic decision so the record never reads as a human's. A phase in
    NEVER_AUTO never clears itself: a pick needs a human choice, and handoff is
    the human's sign-off on the finished run."""
    _record(init, "engine", "gate_opened", init.id, {"phase": ph})
    mode = normalize_autonomy(s["policy"]["values"].get("autonomy"), (ph,)).get(ph, "deny")
    if mode in ("gate", "allow") and ph not in NEVER_AUTO:
        _record(init, "engine", "gate_decision", init.id,
                {"phase": ph, "decision": "approved", "by": "auto",
                 "note": f"autonomy {mode}"})
        return _decide(init, fold(init.events), now)
    return _action("GATE", init.id, phase=ph)


def _escalate(init: Initiative, reason: str) -> dict:
    """Escalation latches: the halt is a journal event, so every later poll
    returns HALT until a human sends a resume. The engine never retries past a
    cap by itself."""
    _record(init, "engine", "halt", init.id, {"reason": reason,
                                              "source": "engine"})
    return _action("ESCALATE", init.id, reason=reason)


def _phase_work(init: Initiative, s: dict, ph: str, now: float):
    """The next dispatch, ask or escalation for this phase; None when the phase
    has nothing left to do and its gate may open."""
    if ph == "execution":
        return _execution(init, s, now)
    if ph == "verification":
        return _verification(init, s, now)
    if ph == "planning" and _more_plans_wanted(s):
        cap = s["policy"]["values"]["max_plans"]
        if len(s["plan_order"]) >= cap:
            return _escalate(init, f"the planner asked for more than "
                                   f"{cap} plans")
        return _author(init, s, "plan", now)
    for kind in PHASE_ARTIFACTS.get(ph, []):
        if _wants_instance(s, kind):
            return _author(init, s, kind, now)
    if ph == "review":
        # The whole-plan final audit: one audit per merged plan, keyed by the
        # review phase so it neither inherits nor overwrites the planning or
        # plan-regression verdict (audit D10).
        targets = [pid for pid in s["plan_order"]
                   if s["plans"][pid]["status"] == "merged"]
    elif ph == "plan_regression":
        targets = list(s["plan_order"])
    else:
        targets = _phase_artifacts(s, ph)
    for tgt in targets:
        c = s["critiques"].get(_crit_key(s, tgt))
        if c is None or c["status"] == "repaired":
            rnd = _audit_rounds(s, tgt)
            cap = s["policy"]["values"]["max_audit_rounds"]
            if rnd >= cap:
                return _escalate(init, f"{tgt} not cleared after "
                                       f"{cap} audit rounds")
            ctx = {"round": rnd + 1}
            if c is not None:
                # a re-auditor is told to confirm the prior findings and must
                # be given them (audit D21)
                ctx["findings"] = c.get("open", [])
            return _dispatch(init, s, "audit", tgt, "audit", now=now,
                             context=ctx)
        if c["status"] == "fail":
            return _dispatch(init, s, "repair", tgt, _kind_of(s, tgt), now=now,
                             context={"round": c["round"], "findings": c["open"]})
    return None


def _audit_rounds(s: dict, tgt: str) -> int:
    """Audit rounds are numbered per target across phases, so a plan audited in
    planning and again in plan_regression gets rounds 1 and 2, and each round
    keeps its own canonical file."""
    return max((c["round"] for key, c in s["critiques"].items()
                if key.split(":", 1)[1] == tgt), default=0)


def _components(s: dict) -> list[dict]:
    """The components the architecture declares. An artifact kind is not capped
    at one instance: the design phase mints one design per component (audit
    D05). An arch payload without `components` yields the single design every
    pre-existing store already has."""
    for a in s["artifacts"].values():
        if a["kind"] == "arch" and a.get("components"):
            return [c for c in a["components"] if isinstance(c, dict) and "id" in c]
    return []


def _next_artifact_id(init: Initiative, s: dict, kind: str) -> str:
    """The next free instance id for a kind: INIT-NNNN-<SEG>-NN. Minted, not
    hardcoded, so DSGN-02 is reachable without an id-shape change."""
    prefix = f"{init.id}-{ARTIFACT_SEGMENTS[kind]}-"
    used = set()
    for aid in s["artifacts"]:
        if aid.startswith(prefix):
            tail = aid[len(prefix):]
            if tail.isdigit():
                used.add(int(tail))
    n = 1
    while n in used:
        n += 1
    return f"{prefix}{n:02d}"


def _wants_instance(s: dict, kind: str) -> bool:
    """Whether the phase still needs another instance of this kind."""
    if kind == "design":
        comps = _components(s)
        if comps:
            covered = {a.get("component", "") for a in s["artifacts"].values()
                       if a["kind"] == "design"}
            return any(c["id"] not in covered for c in comps)
    return not any(a["kind"] == kind for a in s["artifacts"].values())


def _author(init: Initiative, s: dict, kind: str, now: float) -> dict:
    if kind == "plan":
        eid = f"{init.id}-P{len(s['plan_order']) + 1:02d}"
        return _dispatch(init, s, "author", eid, kind, now=now)
    ctx: dict = {}
    if kind == "design":
        covered = {a.get("component", "") for a in s["artifacts"].values()
                   if a["kind"] == "design"}
        nxt = next((c for c in _components(s) if c["id"] not in covered), None)
        if nxt is not None:
            ctx = {"component": nxt["id"], "component_title": nxt.get("title", "")}
    return _dispatch(init, s, "author", _next_artifact_id(init, s, kind), kind,
                     now=now, context=ctx or None)


def _verification(init: Initiative, s: dict, now: float):
    cap = s["policy"]["values"]["max_evidence_tries"]
    held: dict | None = None
    for crit in _criteria_defs(s):
        if _settled(s, crit):
            continue
        if _open_for(s, crit["id"], "evidence") is not None:
            # An open dispatch must not starve the walk: later criteria dispatch
            # now. It still holds the gate, so it is re-emitted once nothing else
            # can be dispatched.
            held = held or crit
            continue
        runs = s["evidence"].get(crit["id"], [])
        # Only attempts made since the last human resume count against the cap.
        tries = sum(1 for r in runs if r["_epoch"] == s["resume_epoch"])
        if tries >= cap:
            return _escalate(init, f"{crit['id']} not proven after "
                                   f"{cap} attempts")
        return _dispatch(init, s, "evidence", crit["id"], "evidence", now=now,
                         context={"criterion": crit["criterion"],
                                  "procedure": crit["procedure"]})
    if held is not None:
        return _dispatch(init, s, "evidence", held["id"], "evidence", now=now,
                         context={"criterion": held["criterion"],
                                  "procedure": held["procedure"]})
    return None


def _execution(init: Initiative, s: dict, now: float):
    pending = [pid for pid in s["plan_order"]
               if s["plans"][pid]["status"] != "merged"]
    if not pending:
        return None
    for pid in pending:
        act = _plan_step(init, s, pid, now)
        if act is not None:
            return act
    return _escalate(init, "no dispatchable work: every pending task is blocked "
                           "or its dependencies can never complete")


def _plan_step(init: Initiative, s: dict, pid: str, now: float):
    tids = sorted(tid for tid, t in s["tasks"].items() if t["plan"] == pid)
    for tid in tids:
        t = s["tasks"][tid]
        st = t["state"]
        if st == "dispatched":
            sl = _open_for(s, tid)
            if sl is None:
                return _escalate(init, f"{tid} is dispatched with no open "
                                       f"dispatch on record")
            return _dispatch(init, s, sl["role"], tid, sl["schema"], now=now,
                             base=sl["base"], context=sl["context"])
        if st == "pending":
            if not all(s["tasks"].get(f"{pid}-{dep}", {}).get("state")
                       == "complete" for dep in t["depends_on"]):
                continue
            pre = _preflight(init, s, pid)
            if pre is not None:
                return pre
            base = _plan_base(init.root, pid)
            _require_plan_docs(init, pid, base)
            _require_dependencies(init, s, tid, base)
            return _dispatch(init, s, "impl", tid, "report", now=now,
                             base=base)
        if st in ("needs_context", "blocked"):
            return _action("ASK", init.id, topic=t.get("question", tid),
                           task=tid)
        if st == "reported":
            return _review(init, s, tid, now)
        if st == "fix_needed":
            cap = s["policy"]["values"]["max_fix_rounds"]
            if t["fix_rounds"] >= cap:
                return _escalate(init, f"{tid} hit the fix-round cap "
                                       f"({cap})")
            return _dispatch(init, s, "fix", tid, "report", now=now,
                             base=t["base"],
                             context={"round": t["fix_rounds"],
                                      "findings": _last_findings(s, tid)})
    if tids and all(s["tasks"][tid]["state"] == "complete" for tid in tids):
        return _merge(init, s, pid)
    return None


def _review(init: Initiative, s: dict, tid: str, now: float) -> dict:
    t = s["tasks"][tid]
    return _dispatch(init, s, "review", tid, "verdict", now=now,
                     base=t["base"],
                     context={"round": t["round"] + 1,
                              "findings": _last_findings(s, tid)})


def _merge(init: Initiative, s: dict, pid: str) -> dict:
    """The pump performs the merge and ingests the merge record. Nothing is
    journaled here: a repeated poll returns the same MERGE instruction."""
    heads = {}
    for tid in sorted(tid for tid, t in s["tasks"].items() if t["plan"] == pid):
        commits = s["reports"].get(tid, {}).get("commits") or []
        heads[tid] = commits[-1] if commits else None
    return _action("MERGE", init.id, plan=pid, heads=heads)


def _preflight(init: Initiative, s: dict, pid: str):
    """File-ownership scan, once per plan before its first dispatch. Two tasks
    that share a file and have no dependency path between them are a plan
    defect: the verdict is recorded and each overlap becomes a ruling to make."""
    path = preflight_file(init.idir, pid)
    if path.exists():
        return None
    tasks = {tid: t for tid, t in s["tasks"].items() if t["plan"] == pid}
    conflicts = []
    ids = sorted(tasks)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if _ordered(tasks, a, b):
                continue
            shared = sorted(set(tasks[a]["files"]) & set(tasks[b]["files"]))
            if shared:
                conflicts.append({"tasks": [a, b], "files": shared})
    verdict = "conflict" if conflicts else "clear"
    write_json(path, {"plan": pid, "verdict": verdict,
                      "conflicts": conflicts})
    _record(init, "engine", "preflight", pid,
            {"plan": pid, "verdict": verdict, "conflicts": conflicts})
    if conflicts:
        return _action("ASK", init.id, task=pid,
                       topic=f"{pid}: file ownership overlaps between "
                             f"unordered tasks: {conflicts}")
    return None


def _ordered(tasks: dict, a: str, b: str) -> bool:
    """True when a depends on b or b on a, directly or through the plan."""
    return _reaches(tasks, a, b) or _reaches(tasks, b, a)


def _reaches(tasks: dict, src: str, dst: str) -> bool:
    seen, todo = set(), [src]
    while todo:
        cur = todo.pop()
        for dep in tasks.get(cur, {}).get("depends_on", []):
            nxt = f"{tasks[cur]['plan']}-{dep}"
            if nxt == dst:
                return True
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return False


def _review_package(init: Initiative, s: dict, tid: str, rnd: int,
                    base: str) -> dict:
    """What the reviewer must see: the range from the task's base to what the
    worker reported, the changed files, the diff itself and the prior findings.
    The package sha is what the verdict must echo back."""
    head = _resolve(init.root, s["reports"][tid]["commits"][-1])
    diff = _git(init.root, "diff", "--no-color", base, head)
    names = _git(init.root, "diff", "--name-only", base, head).splitlines()
    core = {"task": tid, "round": rnd, "base": base, "head": head,
            "changed_files": names, "diff_sha256": sha256(diff),
            "prior_findings": _last_findings(s, tid)}
    return {**core, "diff": diff, "package_sha": sha256(core)}


def _dispatch(init: Initiative, s: dict, role: str, entity: str, schema: str,
              *, now: float, base: str | None = None,
              context: dict | None = None) -> dict:
    """Journal a dispatch and write what the worker needs. An open dispatch for
    the same entity and schema is re-emitted, never duplicated; one silent past
    the deadline is abandoned first. The dispatch id is the seq of the event
    that records it, so the id and the journal cannot disagree."""
    pol = s["policy"]["values"]
    open_sl = _open_for(s, entity, schema)
    if open_sl is not None:
        dsp = s["dispatches"][open_sl["dispatch_id"]]
        try:
            _iso2epoch(dsp.get("last_beat") or dsp["at"])
        except ExecError:
            return _escalate(init, f"{entity}: dispatch {open_sl['dispatch_id']} has "
                                   f"an unreadable timestamp; liveness cannot be judged")
        if _silent_for(dsp, now) <= pol["deadline_s"]:
            return _dispatch_action(init, open_sl)
        _record(init, "engine", "abandon", entity,
                {"reason": f"silent past {pol['deadline_s']}s"},
                dispatch_id_=open_sl["dispatch_id"])
        s = fold(init.events)
    ctx = dict(context or {})
    rnd = ctx.get("round", 0)
    lost = s["lost"].get(f"{entity}:{schema}:{rnd}", 0)
    if lost > pol["spawn_retry_cap"]:
        return _escalate(init, f"{entity}: {schema} lost {lost} times in "
                               f"round {rnd}")
    # The git rules a dispatch is minted under. An answer is judged by the
    # rules it was asked under, so an upgrade never rejects in-flight work.
    ctx.setdefault("rules", RULES_VERSION)
    if base is not None:
        ctx.setdefault("base_branch", _branch(init.root))
    package = None
    if role == "review":
        assert base is not None, "a review is measured from its task's dispatch base"
        package = _review_package(init, s, entity, ctx["round"], base)
        ctx.update(package_sha=package["package_sha"], base=package["base"],
                   head=package["head"])
    did = dispatch_id(next_seq(init.events))
    sl = {"dispatch_id": did, "entity": entity, "role": role,
          "schema": schema,
          "respond_to": payload_file(init.idir, did).relative_to(
              init.root).as_posix(),
          "base": base, "context": ctx}
    if package is not None:
        write_json(review_package_file(init.idir, entity, ctx["round"]), package)
    if role == "fix":
        write_json(fix_package_file(init.idir, entity, ctx["round"]),
                   {"task": entity, "findings": ctx.get("findings", []),
                    "base": base})
    _write_text(prompt_file(init.idir, did), _render_prompt(init, s, sl))
    _record(init, "engine", "task_dispatched", entity,
            {"role": role, "schema": schema, "respond_to": sl["respond_to"],
             "base": base, "context": ctx}, dispatch_id_=did)
    return _dispatch_action(init, sl)


def _render_prompt(init: Initiative, s: dict, sl: dict) -> str:
    """Everything a cold worker needs: where to write, what kind to emit, the
    task contract, the findings to answer and, for review, the package."""
    ctx = sl["context"]
    e = sl["entity"]
    lines = [f"# {sl['role'].upper()} - {e}", "",
             f"Dispatch id: `{sl['dispatch_id']}`",
             f"Write your JSON payload to: `{sl['respond_to']}`",
             f"Payload kind: `{sl['schema']}` (emit exactly this kind)",
             f"Working directory: `{init.root}` (cd here; paths are "
             f"repo-relative)", ""]
    if "round" in ctx:
        echo = (" (echo it in the `round` field)"
                if sl["schema"] in ROUND_SCHEMAS else "")
        lines += [f"Round: `{ctx['round']}`{echo}", ""]
    t = s["tasks"].get(e)
    if t is not None:
        lines += ["## Task", f"- id: `{e}`", f"- {t['title']}", f"- {t['goal']}",
                  "", "## Files you may touch",
                  *[f"- `{f}`" for f in t["files"]], "",
                  "## Accept when", *[f"- {a}" for a in t["accepts"]], ""]
    if "criterion" in ctx:
        lines += ["## Criterion", f"- {ctx['criterion']}",
                  f"- procedure: {ctx['procedure']}", ""]
    if sl["role"] == "review":
        pkg = review_package_file(init.idir, e, ctx["round"])
        lines += ["## Review package",
                  f"Read `{pkg}` first. It holds the diff from `{ctx['base']}` "
                  f"to `{ctx['head']}`, the changed files and the prior "
                  f"findings. Confirm or refute each prior finding before "
                  f"hunting new ones.",
                  f"Set `reviewed_package_sha` to `{ctx['package_sha']}`, "
                  f"`commit_base` to `{ctx['base']}` and `commit_head` to "
                  f"`{ctx['head']}`.", ""]
    if ctx.get("rules"):
        lines += [f"- rules: {ctx['rules']}", ""]
    if ctx.get("change"):
        ch = ctx.get("change_targets") or {}
        named = [x for key in ("requirements", "constraints", "criteria",
                               "artifacts", "tasks") for x in ch.get(key, [])]
        lines += [f"## Change {ctx['change']}",
                  f"This work exists because `{ctx['change']}` changed the "
                  f"contract: {ctx.get('change_summary', '')}",
                  f"Changed ids: " + (", ".join(f"`{x}`" for x in named) or "-"),
                  "You are absorbing that change. Do not restate the old "
                  "contract; update it."]
        if ctx.get("note"):
            lines += [f"Requester's note: {ctx['note']}"]
        lines += [""]
    if ctx.get("component"):
        lines += ["## Component",
                  f"- id: `{ctx['component']}`",
                  f"- title: {ctx.get('component_title', '')}",
                  "Design only this component's internals.", ""]
    if ctx.get("findings"):
        lines += ["## Findings to address",
                  *[f"- {f.get('id', '?')} ({f.get('severity', '?')}): "
                    f"{f.get('claim', '')}" for f in ctx["findings"]], ""]
    req = schema_for(sl["schema"]).get("required", [])
    stmts = s.get("statements") or {}
    edges = s.get("statement_edges") or []
    if stmts:
        from .statements import context_slice
        focus = []
        if ctx.get("component"):
            focus.append(str(ctx["component"]))
        for x in (t or {}).get("requirements", []) or []:
            if x in stmts:
                focus.append(x)
        for x in (t or {}).get("constraints", []) or []:
            if x in stmts:
                focus.append(x)
        for x in (ctx.get("change_targets") or {}).get("statements", []) or []:
            if x in stmts:
                focus.append(x)
        slice_ = context_slice(stmts, edges, component=str(ctx.get("component") or ""),
                               seed_ids=focus or None, hops=1)
        if slice_["statements"]:
            lines += ["## Statement context",
                      "Use only this graph slice; cite statement ids verbatim.",
                      *[f"- `{st['id']}` ({st['kind']}): {st['text']}"
                        for st in slice_["statements"][:40]], ""]
    lines += ["## Output",
              f"Emit only JSON for `kind: {sl['schema']}`. Required keys: "
              + ", ".join(f"`{k}`" for k in req)
              + ". Prose goes in string fields; structure is yours to fill, "
                "not to invent."]
    deadline = int(s["policy"]["values"]["deadline_s"])
    lines += ["", "## Liveness",
              "Work that runs long in one stretch (cold compiles, big test "
              "suites) must prove it is alive: emit a payload of "
              f"`kind: heartbeat` with `task` set to `{e}` and a short "
              f"`note`, the same way you emit your final payload, at least "
              f"every {deadline // 2} seconds of wall-clock work. Silence "
              f"past {deadline} seconds abandons the dispatch however "
              "healthy you are; the clock measures your last heartbeat, "
              "not your effort."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------ ingest

def ingest(init: Initiative, payload: dict, actor: str = "worker") -> dict:
    """Validate one payload against the schema, the state, the open dispatch
    it answers and git, then commit exactly one event. Returns the event, or
    {"deduplicated": True} when the payload is a redelivery of an answer already
    accepted. Raises Rejection and writes nothing otherwise. Human-only kinds
    need actor "human"."""
    kind = _validated_kind(payload)
    with _exclusive(init.idir):
        init.reload()
        _authorize(kind, actor)
        s = fold(init.events)
        if s["halt"] and kind not in HALT_OPEN_KINDS:
            raise Rejection("halted", "$.kind", "ruling or resume while halted",
                            kind, f"run is halted: {s['halt']}")
        digest = sha256(payload)
        if kind in SLOT_FREE_KINDS:
            entity = _check_free(init, s, payload)
            _sync_policy(init)
            ev = _event(init, actor, kind, entity, _data_for(payload),
                        payload_sha=digest)
        else:
            try:
                sl = _bind(s, payload)
            except Rejection:
                if _duplicate(init, digest):
                    return {"deduplicated": True}
                raise
            entity = _check(init, s, payload, sl)
            _sync_policy(init)
            ev = _event(init, actor, kind, entity, _data_for(payload),
                        dispatch_id_=sl["dispatch_id"], payload_sha=digest)
            _effects(init, s, payload, sl)
        _append(init, ev)
        _project(init)
        return ev


def _validated_kind(payload) -> str:
    if not isinstance(payload, dict):
        raise Rejection("type", "$", "object", type(payload).__name__)
    if "kind" not in payload:
        raise Rejection("required", "$.kind", "present", "missing")
    if not isinstance(payload["kind"], str):
        raise Rejection("type", "$.kind", "string",
                        type(payload["kind"]).__name__)
    validate(payload, schema_for(payload["kind"]))
    return payload["kind"]


def _authorize(kind: str, actor: str) -> None:
    if kind in HUMAN_KINDS and actor != "human":
        raise Rejection("unauthorized", "$.kind", "actor human",
                        f"actor {actor}",
                        f"{kind} is human-only; pass --actor human")


def _duplicate(init: Initiative, digest: str) -> bool:
    return any(e.get("payload_sha") == digest for e in init.events)


def _data_for(p: dict) -> dict:
    return {k: v for k, v in p.items()
            if k not in ("kind", "v", "engine_version", "dispatch_id")}


def _entity_for(p: dict) -> str:
    """The entity a slot-bearing payload speaks for, read from the payload."""
    k = p["kind"]
    if k in ARTIFACT_KINDS:
        return p["id"]
    if k in ("report", "verdict", "heartbeat", "needs_context"):
        return p["task"]
    if k == "evidence":
        return p["criterion"]
    if k == "audit":
        return p["target"]
    return p.get("dispatch_id", "-")


def _bind(s: dict, p: dict) -> dict:
    """The open dispatch a slot-bearing payload answers. A payload that answers
    none is unsolicited and is refused: the engine decides what is asked."""
    kind = p["kind"]
    open_ = _open_slots(s)
    if kind in ("spawn_error", "abandon"):
        cands = [x for x in open_ if x["dispatch_id"] == p.get("dispatch_id")]
    elif kind in ("heartbeat", "needs_context"):
        cands = [x for x in open_ if x["entity"] == p["task"]]
    else:
        entity = _entity_for(p)
        cands = [x for x in open_ if x["entity"] == entity
                 and x["schema"] == kind]
    did = p.get("dispatch_id")
    if did is not None and kind != "spawn_error":
        cands = [x for x in cands if x["dispatch_id"] == did]
    if not cands:
        expected = "; ".join(sorted({f"{x['schema']} for {x['entity']}"
                                     for x in open_})) or "none"
        raise Rejection("no_open_slot", "$",
                        f"an open dispatch answered by {kind}",
                        f"{kind} for {did or _entity_for(p)}",
                        f"open: {expected}")
    return cands[0]


def _check(init: Initiative, s: dict, p: dict, sl: dict) -> str:
    """Semantic checks for slot-bearing kinds over live state and git. Returns
    the entity the event is recorded against."""
    k = p["kind"]
    if k in ARTIFACT_KINDS:
        _check_artifact(s, p)
        _check_change_absorbed(s, p, sl)
        return p["id"]
    if k == "report":
        for c in p.get("commits", []):
            if not rev_exists(init.root, c):
                raise Rejection("unknown_rev", "$.commits",
                                "resolvable commit(s)", c)
        if p["result"] != "BLOCKED":
            _check_advances(init, s, p, sl)
            _check_git_discipline(init, p, sl)
        return p["task"]
    if k == "verdict":
        _check_verdict(init, p, sl)
        return p["task"]
    if k == "evidence":
        _check_evidence(init, p)
        return p["criterion"]
    if k == "audit":
        _check_audit(p, sl)
        return p["target"]
    if k in ("spawn_error", "abandon"):
        return sl["entity"]
    return p["task"]          # heartbeat, needs_context


def _check_free(init: Initiative, s: dict, p: dict) -> str:
    """Checks for kinds that answer no dispatch."""
    k = p["kind"]
    if k == "gate_decision":
        if p["phase"] != s["phase"] or \
                s["phase_state"].get(p["phase"]) != "gate_pending":
            raise Rejection("no_open_gate", "$.phase",
                            f"{s['phase']} with its gate pending", p["phase"])
        if p["phase"] == "handoff":
            _require_integration_complete(init, s)
        return p["phase"]
    if k == "resume":
        if not s["halt"]:
            raise Rejection("not_halted", "$.kind", "a halted run", "running")
        return init.id
    if k == "ruling":
        tgt = p.get("for_task")
        if tgt and tgt not in s["tasks"] and tgt not in s["plans"] \
                and tgt not in s.get("changes", {}):
            raise Rejection("unknown_entity", "$.for_task",
                            "a known task, plan or change", tgt)
        return tgt or init.id
    if k == "merge":
        _check_merge(init, s, p)
        return p["plan"]
    if k == "change_request":
        known = _known_ids(s) | set((s.get("statements") or {}).keys())
        for key in ("requirements", "constraints", "criteria", "artifacts",
                    "tasks", "statements"):
            for x in p["change"].get(key, []):
                if x not in known:
                    raise Rejection("dangling_ref", f"$.change.{key}",
                                    "an authored id", x,
                                    "a change names ids the initiative has "
                                    "authored; a typo would scope the wrong work")
        return _next_change_id(s)
    return init.id            # halt


FOREIGN_ID = re.compile(r"INIT-\d{4}(?:-[A-Z]{3,4}-\d{2})?$")


def _own_initiative(aid: str) -> str:
    """The initiative an id was minted by: INIT-0002-CHTR-01 -> INIT-0002."""
    parts = aid.split("-")
    return "-".join(parts[:2])


def _check_artifact(s: dict, p: dict) -> None:
    known = _known_ids(s)
    for c in p.get("cites", []):
        if c == p["id"]:
            raise Rejection("dangling_ref", "$.cites",
                            "another artifact, task, or criterion", c,
                            "a payload cannot cite itself: the reference "
                            "would add nothing a reader can check")
        if c in known:
            continue
        own = _own_initiative(p["id"])
        if p["kind"] == "charter" and FOREIGN_ID.fullmatch(c) \
                and _own_initiative(c) != own:
            # The charter is the one place another initiative's id may appear.
            # It lives in another store, so the reference is shape-checked and
            # recorded, never resolved against this fold (audit D20).
            continue
        raise Rejection("dangling_ref", "$.cites", "an authored id", c,
                        "cite only artifacts, tasks or criteria that exist")
    if p["kind"] == "plan":
        if p.get("plan_id") != p["id"]:
            raise Rejection("mismatch", "$.plan_id", p["id"],
                            str(p.get("plan_id")))
        ids = [t["id"] for t in p["tasks"]]
        if len(set(ids)) != len(ids):
            raise Rejection("duplicate", "$.tasks", "unique task ids",
                            "duplicate id")
        for t in p["tasks"]:
            for dep in t.get("depends_on", []):
                if dep not in ids:
                    raise Rejection("dangling_ref",
                                    f"$.tasks.{t['id']}.depends_on",
                                    "a task id in this plan", dep)
    if p["kind"] == "plan":
        known = _known_ids(s) | {p["id"]}
        for t in p["tasks"]:
            for key in ("requirements", "constraints"):
                for x in t.get(key, []):
                    if x not in known:
                        raise Rejection("dangling_ref",
                                        f"$.tasks.{t['id']}.{key}",
                                        "an authored id", x,
                                        "a task may only bind ids the "
                                        "initiative has authored")
    if p["kind"] == "vrfy":
        ids = [c["id"] for c in p["criteria"]]
        if len(set(ids)) != len(ids):
            raise Rejection("duplicate", "$.criteria", "unique criterion ids",
                            "duplicate id")


def _check_advances(init: Initiative, s: dict, p: dict, sl: dict) -> None:
    """A worker that reports work must have added something. An implementation
    is measured from the base it was dispatched on; a fix is also measured from
    the head of the report it answers. A head equal to, or an ancestor of, either
    adds nothing."""
    refs = [sl["base"]]
    if sl["role"] == "fix":
        prior = (s["reports"].get(p["task"]) or {}).get("commits") or []
        refs += prior[-1:]
    commits = p.get("commits") or []
    if not commits:
        raise Rejection("empty_range", "$.commits", "at least one commit",
                        "none", "commit the change before reporting it")
    head = _resolve(init.root, commits[-1])
    for ref in refs:
        base = _resolve(init.root, ref)
        if head == base or _is_ancestor(init.root, head, base):
            raise Rejection("empty_range", "$.commits",
                            f"a commit after {base[:12]}", head[:12],
                            "the change is not in the repository yet")


def _check_git_discipline(init: Initiative, p: dict, sl: dict) -> None:
    """The mechanically checkable half of the branch model. A dispatch minted
    before this engine carries no `rules` marker and is judged by the rules it
    was asked under, so an upgrade never rejects the work it inherited."""
    ctx = sl["context"]
    if ctx.get("rules") not in SUPPORTED_RULES:
        return
    commits = p["commits"]          # non-empty: _check_advances ran first
    head = _resolve(init.root, commits[-1])
    base = _resolve(init.root, sl["base"]) if sl.get("base") else None
    if base is not None and not _is_ancestor(init.root, base, head):
        raise Rejection("not_descendant", "$.commits",
                        f"a commit descending from {base[:12]}", head[:12],
                        "commit on top of the dispatch base, then report "
                        "that head")
    containing = _branches_containing(init.root, head)
    on_base = ctx.get("base_branch") or ""
    if on_base and on_base != f"task/{p['task']}" and on_base in containing:
        raise Rejection("commit_on_base", "$.commits",
                        f"a commit that is not on {on_base}", head[:12],
                        f"move the work to task/{p['task']} and report that "
                        f"head; the integration branch takes merges only")
    want = f"task/{p['task']}"
    named = p.get("branch")
    if want not in containing or (named and named != want):
        raise Rejection("branch_mismatch", "$.branch", want,
                        named or (", ".join(sorted(containing)) or "none"),
                        f"create {want} at the dispatch base, commit there, "
                        f"and name it in `branch`")
    if base is not None:
        for subject in _commit_subjects(init.root, base, head):
            if not BRANCH_CONVENTION.match(subject):
                raise Rejection("bad_commit_message", "$.commits",
                                "a conventional subject "
                                "(type(scope): subject)", subject[:80],
                                "amend the subject; the convention is in "
                                "references/branches.md")


def _declared_ids(p: dict) -> set[str]:
    ids: set[str] = set()
    for key in ("requirements", "constraints", "criteria"):
        ids |= {x["id"] for x in p.get(key, [])
                if isinstance(x, dict) and "id" in x}
    return ids


def _check_change_absorbed(s: dict, p: dict, sl: dict) -> None:
    """A redraft dispatched to absorb a change must actually carry the ids the
    change names. Otherwise "the spec now says C07 differently" is asserted
    rather than true (audit D06)."""
    cid = (sl.get("context") or {}).get("change")
    if not cid:
        return
    c = s["changes"].get(cid)
    # The echo binds only while the change is open, and only for the ids this
    # artifact kind can declare. Otherwise the dispatch could never be answered.
    if c is None or c["state"] not in ("requested", "scoped"):
        return
    props = schema_for(p["kind"])["properties"]
    want = {x for key in ("constraints", "requirements") if key in props
            for x in c["change"].get(key, [])}
    missing = want - _declared_ids(p)
    if missing:
        raise Rejection("change_not_applied", "$.constraints",
                        "every changed id present",
                        ", ".join(sorted(missing)),
                        f"this draft answers {cid}: carry the ids it names")


def _check_verdict(init: Initiative, p: dict, sl: dict) -> None:
    ctx = sl["context"]
    if p["round"] != ctx.get("round"):
        raise Rejection("round_mismatch", "$.round", str(ctx.get("round")),
                        str(p["round"]), "the engine mints rounds")
    if p["reviewed_package_sha"] != ctx.get("package_sha"):
        raise Rejection("package_mismatch", "$.reviewed_package_sha",
                        str(ctx.get("package_sha")), p["reviewed_package_sha"],
                        "review the package the engine wrote for this round")
    if (p["commit_base"], p["commit_head"]) != (ctx.get("base"), ctx.get("head")):
        raise Rejection("range_mismatch", "$.commit_base",
                        f"{ctx.get('base')}..{ctx.get('head')}",
                        f"{p['commit_base']}..{p['commit_head']}",
                        "the range is the package's, not yours to choose")
    for f in p.get("findings", []):
        for path in re.findall(r"[\w./-]+\.\w+", f.get("evidence", "")):
            if "/" in path and not path_at_rev(init.root, p["commit_head"], path):
                raise Rejection("missing_evidence", "$.findings",
                                f"path exists at {p['commit_head']}",
                                f"{path} not found")


def _check_evidence(init: Initiative, p: dict) -> None:
    if not rev_exists(init.root, p["state_commit"]):
        raise Rejection("unknown_rev", "$.state_commit",
                        "a resolvable commit", p["state_commit"])
    for a in p.get("artifacts", []):
        if not path_at_rev(init.root, p["state_commit"], a):
            raise Rejection("missing_evidence", "$.artifacts",
                            f"path exists at {p['state_commit']}", a)


def _check_audit(p: dict, sl: dict) -> None:
    if p["round"] != sl["context"].get("round"):
        raise Rejection("round_mismatch", "$.round",
                        str(sl["context"].get("round")), str(p["round"]),
                        "the engine mints audit rounds")


def _check_merge(init: Initiative, s: dict, p: dict) -> None:
    pl = s["plans"].get(p["plan"])
    if pl is None:
        raise Rejection("unknown_entity", "$.plan", "a known plan", p["plan"])
    if pl["status"] == "merged":
        raise Rejection("already_merged", "$.plan", "an unmerged plan", p["plan"])
    open_tasks = sorted(tid for tid, t in s["tasks"].items()
                        if t["plan"] == p["plan"] and t["state"] != "complete")
    if open_tasks:
        raise Rejection("incomplete", "$.plan", "every task complete",
                        ", ".join(open_tasks))
    if not rev_exists(init.root, p["merge_sha"]):
        raise Rejection("unknown_rev", "$.merge_sha",
                        "a resolvable merge commit", p["merge_sha"])
    merge_sha = _resolve(init.root, p["merge_sha"])
    allowed = {f"initiative/{init.id}"}
    branch = p.get("branch") or ""
    if branch not in allowed:
        raise Rejection("merge_branch_mismatch", "$.branch",
                        f"initiative/{init.id}", branch or "missing",
                        f"merge the plan into initiative/{init.id} and name it; "
                        f"a plan merged only onto its own branch never reaches "
                        f"the initiative")
    if branch not in _branches_containing(init.root, merge_sha):
        raise Rejection("merge_branch_mismatch", "$.branch",
                        f"a branch containing {merge_sha[:12]}", branch,
                        "the merge commit is not on the branch named")
    for tid, task in s["tasks"].items():
        if task["plan"] != p["plan"]:
            continue
        head = ((s["reports"].get(tid) or {}).get("commits") or [None])[-1]
        if head and not _is_ancestor(init.root, _resolve(init.root, head),
                                     merge_sha):
            raise Rejection("merge_not_descendant", "$.merge_sha",
                            f"a merge containing {head[:12]}", merge_sha[:12],
                            "merge the plan branch at its task heads")


def _effects(init: Initiative, s: dict, p: dict, sl: dict) -> None:
    """Canonical files for a payload that is about to be committed. Runs before
    the event is appended, so a payload that is rejected leaves no files, and a
    file written before a crash is overwritten identically on retry."""
    k = p["kind"]
    if k in ARTIFACT_KINDS:
        _write_artifact(init, p)
        if sl["role"] == "repair":
            _write_repair_record(init, p, sl)
    elif k == "audit":
        write_json(plan_audit_file(init.idir, p["target"], p["round"])
                   if p["target"] in s["plans"]
                   else audit_file(init.idir, p["target"], p["round"]), p)
    elif k == "report":
        if sl["role"] == "fix":
            write_json(fix_report_file(init.idir, p["task"],
                                       sl["context"]["round"]), p)
        else:
            write_json(task_impl_report(init.idir, p["task"],
                                        sl["dispatch_id"]), p)
        _write_text(docs_report_file(init.root, init.id, p["task"],
                                     sl["dispatch_id"]),
                    render_report_md(p, sl["dispatch_id"]))
    elif k == "verdict":
        write_json(verdict_file(init.idir, p["task"], p["round"]), p)
        _write_text(docs_verdict_file(init.root, init.id, p["task"], p["round"]),
                    render_verdict_md(p))


def _write_repair_record(init: Initiative, p: dict, sl: dict) -> None:
    """The engine writes the repair: which open findings the re-drafted artifact
    answers, and the digest of the artifact it produced. A worker never sends a
    repair payload; a critique is cleared only by a re-drafted artifact."""
    rnd = sl["context"]["round"]
    record = {"target": p["id"], "round": rnd,
              "addressed": sl["context"]["findings"],
              "artifact_sha256": sha256(p)}
    write_json(plan_repair_file(init.idir, p["id"], rnd)
               if p["kind"] == "plan"
               else repair_file(init.idir, p["id"], rnd), record)


def _plan_index(p: dict) -> dict:
    """The plan without its task bodies: a pure projection whose task list is
    ids, titles and dependencies. Reading one task never parses the whole plan
    (audit D04)."""
    return {k: v for k, v in p.items() if k != "tasks"} | {
        "tasks": [{"id": t["id"], "title": t["title"],
                   "depends_on": t.get("depends_on", [])}
                  for t in p.get("tasks", [])]}


def _task_spec(tid: str, pid: str, row: dict) -> dict:
    """One task's contract, in its own file, written when the plan lands."""
    return {"id": tid, "plan": pid, "title": row["title"],
            "goal": row["goal"], "files": row["files"],
            "accepts": row["accepts"],
            "depends_on": row.get("depends_on", []),
            "provides": row.get("provides", []),
            "consumes": row.get("consumes", []),
            "requirements": row.get("requirements", []),
            "constraints": row.get("constraints", [])}


def _plan_files(init: Initiative, p: dict) -> dict:
    """The plan's projections: an index and one file per task, in both stores.
    Reading one task never parses the whole plan (audit D04)."""
    aid = p["id"]
    idx = _plan_index(p)
    out = {plan_file(init.idir, aid): json_text(idx),
           docs_plan_file(init.root, init.id, aid): json_text(idx),
           docs_plan_md(init.root, init.id, aid): _render_plan_index(p)}
    for row in p.get("tasks", []):
        tid = f"{aid}-{row['id']}"
        out[task_spec_file(init.idir, tid)] = json_text(_task_spec(tid, aid, row))
        out[docs_task_md(init.root, init.id, tid)] = _render_task_spec(tid, row)
    return out


def _artifact_files(init: Initiative, p: dict) -> dict:
    aid = p["id"]
    return {artifact_file(init.idir, aid): json_text(p),
            docs_artifact_file(init.root, init.id, aid): json_text(p),
            docs_artifact_md(init.root, init.id, aid): _render_doc(p)}


def _write_files(files: dict) -> None:
    for path, text in files.items():
        atomic_write(path, text.encode("utf-8"))


def _write_artifact(init: Initiative, p: dict) -> None:
    """Projections of a validated payload. A plan splits into an index and one
    file per task in both stores, so the shape is uniform across plans and no
    file is a mega-file."""
    _write_files(_plan_files(init, p) if p["kind"] == "plan"
                 else _artifact_files(init, p))


def _render_plan_index(p: dict) -> str:
    out = [f"# {p['id']} — {p.get('title', '')}", "",
           f"*{p.get('summary', '')}*", "",
           f"**objective:** {p.get('objective', '')}", "",
           f"**more plans after this one:** "
           f"{'yes' if p.get('more_plans') else 'no'}", ""]
    if p.get("cites"):
        out += ["**cites:** " + ", ".join(f"`{c}`" for c in p["cites"]), ""]
    if p.get("gates"):
        out += ["## Gates", "", *[f"- {g}" for g in p["gates"]], ""]
    out += ["## Tasks", "", "| Task | Title | Depends on |", "|---|---|---|"]
    for r in p.get("tasks", []):
        deps = ", ".join(r.get("depends_on", [])) or "-"
        out.append(f"| {r['id']} | {r['title']} | {deps} |")
    return "\n".join(out) + "\n"


def _render_task_spec(tid: str, row: dict) -> str:
    out = [f"# {tid} — {row['title']}", "", row["goal"], "",
           "**files:** " + ", ".join(f"`{f}`" for f in row["files"]), "",
           "**accepts:**", *[f"- {a}" for a in row["accepts"]], ""]
    if row.get("depends_on"):
        out += ["**depends on:** " + ", ".join(row["depends_on"]), ""]
    if row.get("provides"):
        out += ["**provides:** " + ", ".join(row["provides"]), ""]
    if row.get("consumes"):
        out += ["**consumes:** " + ", ".join(row["consumes"]), ""]
    if row.get("requirements"):
        out += ["**requirements:** " + ", ".join(row["requirements"]), ""]
    if row.get("constraints"):
        out += ["**constraints:** " + ", ".join(row["constraints"]), ""]
    return "\n".join(out) + "\n"


def _render_doc(p: dict) -> str:
    """Deterministic markdown from the payload's data. The payload never
    carries formatting — every table, list, and fence below is built here
    from typed fields, so an agent that wants a table emits rows and the
    reader always gets the same one."""
    out = [f"# {p['id']} — {p.get('title', '')}", "", f"*{p.get('summary', '')}*", ""]
    for r in p.get("requirements", []):
        out += [f"### {r['id']} — {r['requirement']}",
                f"*observable:* {r.get('observable', '')}", ""]
    for c in p.get("constraints", []):
        out += [f"**{c['id']}** {c['constraint']}  ",
                f"*observable:* {c.get('observable', '')}  ", ""]
    for sec in p.get("sections", []):
        out += _render_section(sec, p["id"])
    for c in p.get("criteria", []):
        out += [f"### {c['id']}", f"{c['criterion']}  ",
                f"*procedure:* {c['procedure']}  ", ""]
    return "\n".join(out) + "\n"


def _source_anchor(source: dict) -> str:
    """A statement's evidence as one stable markdown link target."""
    stype = source["type"]
    if stype == "repo":
        loc = source["path"]
        if source.get("lines"):
            loc += f":{source['lines'][0]}"
        if source.get("symbol"):
            loc += f"#{source['symbol']}"
        label = f"{source.get('commit', 'HEAD')} {loc}"
    elif stype == "command":
        loc = source["cmd"]
        label = f"command {loc}"
    elif stype == "doc":
        loc = source.get("ref") or source.get("url", "")
        label = f"doc {loc}"
    else:
        loc = source.get("ref", "")
        label = f"ruling {loc}"
    return f" [{label}]({loc})"


def _statement_line(st: dict, aid: str) -> list[str]:
    from .paths import statement_id
    sid = statement_id(aid, st["id"])
    out = [f"- <a id=\"{sid}\"></a>[`#{st['id']}`](#{sid}) "
           f"**{st['kind']}** — {st['text']}"]
    if st.get("source"):
        out.append(f"  source:{_source_anchor(st['source'])}")
    for ref in st.get("refs") or []:
        out.append(f"  {ref['rel']}: [`{ref['to']}`](#{ref['to']})")
    return out


def _render_section(sec: dict, aid: str = "") -> list[str]:
    out = [f"## {sec['title']}"]
    if sec.get("lead"):
        out += [sec["lead"], ""]
    if sec.get("prose"):
        out += [sec["prose"], ""]
    else:
        out.append("")
    out += [f"- {b}" for b in sec.get("bullets", [])]
    if sec.get("bullets"):
        out.append("")
    for st in sec.get("statements", []):
        out += _statement_line(st, aid)
    if sec.get("statements"):
        out.append("")
    for t in sec.get("tables", []):
        if t.get("caption"):
            out += [f"*{t['caption']}*", ""]
        cols = t["columns"]
        out += ["| " + " | ".join(cols) + " |",
                "| " + " | ".join(["---"] * len(cols)) + " |"]
        out += ["| " + " | ".join(row) + " |" for row in t["rows"]]
        out.append("")
    for c in sec.get("code", []):
        out += [f"```{c.get('lang', '')}", c["source"], "```", ""]
    return out


# ------------------------------------------------------------ initiatives

def _next_init_id(root: Path) -> str:
    """Mint the next initiative id, or refuse: INIT-10000 does not match
    INIT-\\d{4}, so every file of such a store would be non-canonical
    (audit D19). Refusing is the only honest option."""
    nums = [int(d.name.split("-")[1]) for d in run_root(root).glob("INIT-*")
            if d.is_dir() and d.name.split("-")[1].isdigit()]
    n = max(nums, default=0) + 1
    if n > 9999:
        raise ExecError("initiative id space exhausted: INIT-9999 is the last "
                        "id the layout grammar admits", "id_exhausted")
    return f"INIT-{n:04d}"


def create_initiative(root: Path, title: str) -> Initiative:
    """Scaffold a new initiative and journal its creation under the lock."""
    iid = _next_init_id(root)
    idir = init_store(root, iid, title)
    init = Initiative(iid, root, idir)
    with _exclusive(idir):
        init.reload()
        _record(init, "engine", "created", iid, {"title": title})
        _sync_policy(init)
        _project(init)
    return init


# ------------------------------------------------------------ check

def check(init: Initiative, now: float | None = None, *, verify_facts: bool = False) -> dict:
    """Read-only audit. Writes nothing, so it is safe at any time. A stale fold
    cache is reported; the next write refreshes it."""
    with _exclusive(init.idir):
        events, torn = scan_journal(init.idir)
        chain = verify_chain(events)
        problems = list(chain)
        if torn:
            problems.append(f"{torn} unparseable journal line(s) skipped")
        unknown = sorted({str(e.get("kind")) for e in events} - KNOWN_KINDS)
        if unknown:
            problems.append(f"unknown event kind(s): {', '.join(unknown)}")
        try:
            s = fold(events)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
            problems.append(f"fold failed: {exc}")
            return _report(init, events, chain, problems, [])
        known = _known_ids(s) | set(s["entities"]) | {init.id}
        for ed in s["edges"]:
            for end in (ed["from"], ed["to"]):
                if end not in known and not is_dispatch_id(end):
                    problems.append(f"dangling edge {ed['kind']}: {end}")
        cache = read_json(state_file(init.idir)) or {}
        if cache.get("last_seq") != len(events):
            problems.append(f"state cache stale: last_seq "
                            f"{cache.get('last_seq')} != journal {len(events)} "
                            f"(the next write refreshes it)")
        pol = s["policy"]["values"]
        try:
            _values, _sources, files_sha = effective_policy(init.root, init.id, init.idir)
            if files_sha != s["policy"]["sha"]:
                problems.append("policy drift: the policy files differ from the "
                                "journal's last policy event (the next poll or "
                                "ingest records them)")
        except ExecError as exc:
            problems.append(f"policy invalid: {exc}")
        clock = _clock(now)
        open_ = _open_slots(s)
        for sl in open_:
            dsp = s["dispatches"][sl["dispatch_id"]]
            try:
                _iso2epoch(dsp.get("last_beat") or dsp["at"])
            except ExecError:
                problems.append(f"unreadable timestamp on dispatch {sl['dispatch_id']}: "
                                f"liveness cannot be judged until it is repaired")
                continue
            silent = _silent_for(dsp, clock)
            if silent > pol["deadline_s"]:
                problems.append(f"dead dispatch {sl['dispatch_id']}: silent "
                                f"{int(silent)}s (the next poll abandons it)")
            elif silent > pol["suspect_s"]:
                problems.append(f"suspect dispatch {sl['dispatch_id']}: silent "
                                f"{int(silent)}s")
        ddir = dispatches_dir(init.idir)
        if ddir.exists():
            for d in sorted(ddir.iterdir()):
                if d.name not in s["dispatches"]:
                    problems.append(f"orphan dispatch directory {d.name}: "
                                    f"never journaled")
        problems += _layout_problems(init)
        problems += _projection_problems(init, s)
        problems += _missing_problems(init, s)
        if verify_facts:
            for f in check_graph_integrity(s.get("statements") or {},
                                           s.get("statement_edges") or [],
                                           repo_root=init.root,
                                           verify_facts=True):
                problems.append(f"statement {f['code']} ({f['id']}): {f['detail']}")
        return _report(init, events, chain, problems,
                       [sl["dispatch_id"] for sl in open_])


def _projection_problems(init: Initiative, s: dict) -> list[str]:
    """The committed index is a pure function of the fold, so a disagreement is
    a stale projection, not a judgement call (audit D11)."""
    out: list[str] = []
    jf = docs_index_file(init.root, init.id)
    mf = docs_index_md(init.root, init.id)
    want = render_handoff_index(init.id, s)
    have = read_json(jf)
    if have is None:
        out.append(f"committed index missing: {jf.relative_to(init.root).as_posix()}"
                   f" (the next write or `executor migrate` writes it)")
    elif have != want:
        out.append(f"committed index stale: "
                   f"{jf.relative_to(init.root).as_posix()} differs from the fold")
    try:
        md_ok = mf.read_text(encoding="utf-8") == render_handoff_md(init.id, s)
    except OSError:
        md_ok = False
    if not md_ok:
        out.append(f"committed index stale: "
                   f"{mf.relative_to(init.root).as_posix()} differs from the fold")
    return out


def _missing_problems(init: Initiative, s: dict) -> list[str]:
    """Every journaled entity has the canonical files it must have. The grammar
    rejects a file that does not belong; this rejects a missing one (audit
    D16). Both directions are needed before `check` can say a store is sound."""
    out: list[str] = []

    def need(path: Path) -> None:
        if not path.is_file():
            out.append(f"missing canonical file: "
                       f"{path.relative_to(init.root).as_posix()}")

    for did in sorted(s["dispatches"], key=dispatch_key):
        need(prompt_file(init.idir, did))
    for aid, a in sorted(s["artifacts"].items()):
        need(plan_file(init.idir, aid) if a["kind"] == "plan"
             else artifact_file(init.idir, aid))
    for pid in s["plan_order"]:
        need(plan_file(init.idir, pid))
    for tid in sorted(s["tasks"]):
        need(task_spec_file(init.idir, tid))
    need(docs_index_file(init.root, init.id))
    need(docs_index_md(init.root, init.id))
    return out


def _layout_problems(init: Initiative) -> list[str]:
    out = []
    run = run_root(init.root)
    for f in sorted(init.idir.rglob("*")):
        if f.is_file() and classify(f.relative_to(run), "run") is None:
            out.append(f"non-canonical file: {f.relative_to(run).as_posix()}")
    docs = docs_init_dir(init.root, init.id)
    if docs.exists():
        for f in sorted(docs.rglob("*")):
            if f.is_file() and classify(f.relative_to(docs_root(init.root)),
                                        "docs") is None:
                out.append(f"non-canonical committed file: "
                           f"{f.relative_to(docs_root(init.root)).as_posix()}")
    return out


SECRET_RULES = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("generic_secret", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|password|passwd)\b"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9+/=._~|-]{16,}")),
)


def scan_secrets(init: Initiative) -> dict:
    """Every secret-looking string in both stores, reported without the
    bytes: a finding is the rule, the file and line, and a short digest of
    the match so a human can correlate it without ever reading it back.
    A binary file cannot contain a pattern we know, so it is skipped, and a
    false positive is a lead for the human — not a verdict."""
    findings, scanned = [], 0
    for base in (run_root(init.root), docs_root(init.root)):
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                for name, rx in SECRET_RULES:
                    for m in rx.finditer(line):
                        findings.append({
                            "rule": name, "line": lineno,
                            "file": str(path.relative_to(init.root)),
                            "digest": sha256(m.group(0))[:8]})
    return {"initiative": init.id, "scanned": scanned, "findings": findings}

def _report(init: Initiative, events: list[dict], chain: list[str],
            problems: list[str], open_ids: list[str]) -> dict:
    return {"initiative": init.id, "events": len(events),
            "chain": "broken" if chain else "ok", "problems": problems,
            "open_slots": len(open_ids), "open_dispatch_ids": open_ids,
            "dangling": [p for p in problems if p.startswith("dangling")]}
