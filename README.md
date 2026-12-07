# The Executor

**An agent-orchestration framework.** A dependency-free Python engine owns a
long-running body of work: it journals every accepted payload, folds the
journal into the current state, and emits exactly one typed action for
whatever drives it — an agent, a script, or a human. Every state transition
is a schema-checked document, and every claim an agent makes is checked
against the journal before it lands.

[![CI](https://github.com/Atri10/executor/actions/workflows/ci.yml/badge.svg)](https://github.com/Atri10/executor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Atri10/executor)](https://github.com/Atri10/executor/releases)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Nothing floats.** Every document, task, review, verdict, and ruling
carries an ID that names the initiative it belongs to. One initiative
owns one folder, one namespace, and every payload produced about it.

**Nothing is enforced by hope.** Where a workflow could silently drift — a
verdict about a different diff than the one under review, a task completed
without review, a gate cleared by a controller that decided to be helpful —
the engine refuses it, in code, before it lands. Contracts enforced by
prose are hopes; contracts enforced by schemas and a fold are contracts.

The framework separates four layers, and each is usable without the others:

| Layer | What it owns | Where it lives |
|---|---|---|
| Runtime | the journal, the fold, the payload schemas, the projections | `engine/executor/` — Python 3.11+, standard library only |
| Protocol | the phases, action types, ID grammar, and two stores | `executor next` emits one typed action; `executor ingest` is the only write path |
| Policy | what each phase requires, how critique and evidence work | thirteen Agent Skills under `skills/` |
| Adapters | how one harness loads and drives the layer above | Claude Code, Codex, Cursor, omp, Antigravity, Devin, and Pi manifests; the CLI |

The engine does not care what performs the work: anything that can run a
command and read JSON can take the action, and the same contracts judge the
result. The phase order and payload schemas are the versioned protocol; the
skills are policy and are meant to be forked; each harness manifest is one
file. It runs on macOS, Linux, and Windows.

## In sixty seconds

```text
$ npx skills add Atri10/executor                 # skills + engine into your harness
$ EXEC=~/.agents/skills/executor/scripts/executor # the launcher, no PATH setup

$ python3 "$EXEC" new "Tenant isolation cells"
{
  "created": "INIT-0001",
  "title": "Tenant isolation cells",
  "store": ".../.executor/INIT-0001",
  "docs": ".../docs/executor/INIT-0001"
}

$ python3 "$EXEC" next
{"action":"PHASE-ENTER","initiative":"INIT-0001","phase":"intake", ...}

$ python3 "$EXEC" status
INITIATIVE INIT-0001 - Tenant isolation cells
phase: intake (in_progress)
events: 3 | artifacts: 0 | tasks: 0
```

The loop is always the same: **`next` gives you one typed action, you do
that one thing, and the engine decides again.** `next` also returns a
`resume` block — phase, phase state, last event, open slots, task counts —
so every action is self-describing for whoever or whatever picks it up,
and nothing depends on remembering where the run was. Every action is JSON
on stdout, so the caller can be an agent, a scheduler, or a CI job.

## Install

Distribution is an adapter over the runtime. The repository is an
[Agent Skill](https://agentskills.io/) bundle — 13 skills under `skills/`, with
the Python engine shipped inside the `executor` skill at
`skills/executor/scripts/lib/executor/` — so installing for a skill harness is
a copy, not a package build. Python 3.11+ is the only requirement; the engine
is standard library only. The launcher resolves the engine relative to itself,
so no `pip`, virtualenv, `PYTHONPATH`, or command on `PATH` is needed:

```bash
python3 ~/.agents/skills/executor/scripts/executor --version   # 3.0.0
```

### Codex and OpenCode

Both harnesses support the `npx skills` installer:

```bash
npx skills add Atri10/executor
```

Skills land in `$HOME/.agents/skills` (user scope) or `$CWD/.agents/skills`
(repo scope). OpenCode discovers those paths natively; in Codex CLI, run
`/skills` or type `$` to mention a skill. `executor` routes by description.

The repo is also an Agent Plugins package (root `plugin.json`) with a local
marketplace at `.agents/plugins/marketplace.json`:

```bash
codex plugin marketplace add Atri10/executor
```

Open the Plugins Directory to install `executor` from the `executor-plugins`
marketplace.

### Antigravity

```bash
agy plugin install https://github.com/Atri10/executor
```

The manifest is `.antigravity-plugin/plugin.json`; Antigravity loads the shared
`skills/` directory. The root `plugin.json` is intentionally shadowed there.

### Devin

```bash
devin plugins install Atri10/executor
```

Devin reads `.devin-plugin/plugin.json` and loads the same `skills/` tree.

### Pi

```bash
pi install git:github.com/Atri10/executor@v3.0.0
```

`package.json` declares `pi.skills: ["./skills"]`; force a skill with
`/skill:executor`.

### Manual install for any harness

```bash
git clone --branch v3.0.0 https://github.com/Atri10/executor.git
cp -R executor/skills/* <your-agents-skills-dir>/
python3 <your-agents-skills-dir>/executor/scripts/executor --version
```

### Claude Code plugin

The repo is also a Claude Code plugin marketplace — the manifests live in
`.claude-plugin/`. From inside Claude Code:

```text
/plugin marketplace add Atri10/executor
/plugin install executor@executor
```

All 13 skills load from the plugin and activate on their descriptions —
asking to "start an initiative" routes to `executor`. The engine stays
bundled inside the `executor` skill, so Python 3.11+ is still the only
requirement.

Seven slash commands ship with the plugin for the verbs a human types —
worker traffic stays inside the skills:

| Command | Runs |
|---|---|
| `/executor:new` | `executor new "<title>"` — create the initiative |
| `/executor:next` | `executor next` — the engine loop |
| `/executor:status` | `executor status` — gate card |
| `/executor:decide` | `executor decide` — gate_decision, ruling, resume, halt |
| `/executor:check` | `executor check` — chain, edges, liveness, index |
| `/executor:doctor` | `executor doctor` — diagnostics + policy in force |
| `/executor:change` | `executor change` — mid-run change requests, `--list` |


### One-paste install for any LLM agent

Paste this into your agent — Claude Code, Cursor, Aider, Codex, omp, or any
other harness. It discovers the right directories itself and verifies the
install:

```text
Install The Executor skill library for me:

1. Clone https://github.com/Atri10/executor.git into a temp directory
2. Find my agent's skills directory. Candidates, in order — use the first
   that exists, or ask me if none do:
   - ~/.omp/agent/skills/            (omp)
   - ~/.claude/skills/               (Claude Code)
   - ~/.cursor/skills/               (Cursor)
   - .claude/skills/                 (repo-local Claude Code)
   - as my harness documents
3. Copy every directory from the clone's skills/ folder into that skills
   directory (each is one skill: skills/executor, skills/executor-spec, ...).
   The engine ships inside skills/executor/scripts/lib/, so copy the whole
   directory — do not copy only the .md files.
4. Verify: run python3 <skills-dir>/executor/scripts/executor --version
   (prints 3.0.0), then python3 <skills-dir>/executor/scripts/executor
   --help (lists the command surface). Do not set PYTHONPATH and do not
   install a package: the launcher carries its engine. Also confirm every
   copied skills/<name>/ directory contains a SKILL.md — count the
   directories, not a remembered number: the skill set grows, and a stale
   count fails an install that is actually fine.
5. Tell me which directory you installed into, and how to invoke the
   router in my harness (usually /skill:executor or just asking for
   "the executor").

Do not modify any file inside the clone or the skills directory other
than the copy operation itself.
```

Then invoke the root router:

```text
/skill:executor
```

or say *"start an initiative"* — normal requests route by each skill's
description.

### Working in this repository

From a clone, the engine is also a package under `engine/`, which is what
the test suite imports:

```bash
export PYTHONPATH=<clone>/engine
python3 -m executor --version
```

Both spellings run the same code. `scripts/sync_engine.py` mirrors
`engine/executor/` into the skill bundle and `--check` fails CI when they
differ, so the two copies cannot drift.

## Driving it from code or CI

The skills are one adapter. The same engine runs as a module and as a CLI, so
a scheduler, a CI job, or a host service can own the loop:

```bash
export PYTHONPATH=<clone>/engine
python3 -m executor next                    # {"action": "PHASE-ENTER", ...} — one action
python3 -m executor ingest payload.json     # validate → fold → render
python3 -m executor check --verify-facts    # chain, edges, liveness, graph integrity
```

`next` is the whole scheduler API: it returns one action and re-emits an open
dispatch rather than minting a second one, so a polling loop is safe. `check`
is the whole audit API: it recomputes the hash chain, re-renders every
projection, and exits non-zero when the store or the statement graph has
drifted — which is why it belongs in CI, not in a review checklist.

What you can change without touching the engine: the phase skills (policy),
the harness manifests (adapters), and the views. What the engine keeps when
everything around it changes: the ID grammar, the payload schemas, the
journal chain, and the refusal list.

## How a run is driven

One loop, and the controller holds no judgment: run `executor next`, read
the single typed action it emits, do that, go back. Every arrow below is
either an engine decision or a dispatched subagent.

```mermaid
flowchart TD
    start(["executor next"]) --> enter{"PHASE-ENTER phase"}
    enter --> author["DISPATCH author"]
    author --> artifact["payload written to respond_to"]
    artifact --> ingest["executor ingest"]
    ingest --> audit["DISPATCH audit"]
    audit -->|"findings open"| repair["DISPATCH repair"]
    repair --> audit
    audit -->|"clean"| gate{"GATE phase"}
    gate -->|"human decides"| decide["executor decide — gate_decision"]
    gate -->|"autonomy allows"| auto["gate clears by: auto"]
    auto --> next["next phase"]
    decide --> next
    next --> start
    start -->|"every phase resolved"| done(["DONE"])
```

### What each action asks of you

| Action | The engine is asking | You must not |
|---|---|---|
| `PHASE-ENTER` | route to the named phase skill | start work before the gate that follows it |
| `DISPATCH` | run the named subagent on the prompt it rendered | shorten, pre-judge, or answer the payload yourself |
| `GATE` | collect a human decision | pass it because the work "looks done" |
| `ASK` | answer a blocked worker's question with a `ruling` | answer it with your own guess |
| `ESCALATE` | adjudicate what the cap says cannot continue | push another round to avoid the ruling |
| `MERGE` | perform the plan merge it describes | reorder or edit the named heads |
| `DONE` | report to the human | claim "complete" while a criterion is unanswered |
| `HALT` | stop | continue quietly |

### The phase order

```mermaid
flowchart LR
    I["intake"] --> D["discovery"]
    D --> A["architecture"]
    A --> G["design"]
    G --> S["specification"]
    S --> P["planning"]
    P --> PR["plan-regression"]
    PR --> E["execution"]
    E --> R["review"]
    R --> V["verification"]
    V --> H["handoff"]

    classDef gated fill:#1f3a5f,stroke:#4a90d9,color:#fff
    classDef critic fill:#3d2f1f,stroke:#d9a04a,color:#fff
    class I,D,A,G,S,P,E,V,H gated
    class PR,R critic
```

Every authoring phase carries a critique gate after it; the two critique
phases (plan regression and review) audit the others. Phases compress —
a small initiative may author a charter and a spec in one exchange — but
skipping one is a stated human `ruling`, never an omission.

### The task loop inside execution

A task's result reaches the fold only through a review round. A worker
that stops is escalated through a fixed ladder before anyone is replaced.

```mermaid
flowchart TD
    step(["executor next"]) --> act{"action"}
    act -->|"DISPATCH impl"| disp["spawn impl on the rendered prompt"]
    disp --> worker[("worker writes its report payload")]
    worker -->|"needs_context"| ask["ASK — a human ruling answers"]
    worker -->|"spawn_error"| pending["task reverts to pending, re-dispatch"]
    worker -->|"BLOCKED"| esc["ESCALATE — adjudicate"]
    ask --> step
    pending --> step
    esc --> step
    worker -->|"reported"| rev["DISPATCH review — engine mints R<NN> package"]
    rev --> rep{"verdict open critical/important?"}
    rep -->|"clean"| merge["task complete — MERGE when the plan is ready"]
    rep -->|"open under cap"| fix["DISPATCH fix — fix-package minted"]
    fix --> rev2["DISPATCH review — new round, prior findings in context"]
    rev2 --> rep
    rep -->|"open at cap"| brk["ESCALATE — adjudicate every open finding"]
    act -->|"MERGE"| mg["ingest the merge payload — merge_sha verified"]
    mg --> step
    act -->|"DONE"| fin(["plan complete"])
```

### The task state machine

The fold owns task state; a worker cannot write it. These are the only
transitions, and each is triggered by a payload the engine accepts.

```mermaid
stateDiagram-v2
    [*] --> pending: the plan payload lands
    pending --> dispatched: DISPATCH impl
    dispatched --> reported: a report payload, result DONE/PARTIAL
    dispatched --> blocked: a report payload, result BLOCKED
    dispatched --> prior_state: a spawn_error event, or the next poll abandons it
    prior_state --> dispatched: the task is re-dispatched
    blocked --> prior_state: a human ruling answers the question
    reported --> complete: a verdict with no open critical/important
    reported --> fix_needed: a verdict with findings inside the cap
    fix_needed --> dispatched: DISPATCH fix, a new round
    fix_needed --> complete: a later verdict is clean
    fix_needed --> escalate: the round cap is reached
    escalate --> [*]: every open finding is adjudicated by ruling
    complete --> [*]
```

Two details the fold pins and a worker cannot alter: a lost dispatch
(spawn error, or silence past the deadline) returns the task to
**`prior_state`** — the state it was in when it was dispatched, so a fix
round resumes as a fix round, not as new work; and a ruling does the same,
so a question raised during review resumes review rather than
implementation. `needs_context` is that waiting state, and it is entered
only by a question payload.

### A change mid-run

A requirement or constraint that changes after execution started is a
journaled object, not an edit: `executor change` files a `change_request`
(`CR-NNNN`), the engine computes the blast radius from the fold's
dependency data, and a regression lane redoes exactly the affected work
before the run continues.

```mermaid
stateDiagram-v2
    [*] --> requested: executor change files CR-NNNN
    requested --> scoped: radius computed from the fold, journalled
    scoped --> scoped: revise the affected artifacts
    scoped --> scoped: re-audit each revision
    scoped --> scoped: re-dispatch affected tasks and re-prove criteria
    scoped --> applied: every affected task redone, every criterion proven
    requested --> withdrawn: a ruling naming CR-NNNN
    scoped --> withdrawn: a ruling naming CR-NNNN
    applied --> [*]
    withdrawn --> [*]
```

The lane runs before phase work and yields the moment ordinary work is
moving: a task already in flight finishes first, and a phase waiting on a
human gate is not re-opened under the decision. Every step is a function of
the fold, so a repeated poll writes nothing new, and the whole protocol is
withdrawn rather than undone — the journal is append-only.

### The branch rules are code

`references/branches.md` describes the initiative → plan → task model; the
engine enforces the part that can be decided from a payload and the object
database, and says which part it leaves to the skill:

| Enforced, with a rejection code | Left to the skill |
|---|---|
| the head descends from the dispatch base (`not_descendant`) | which worktree a task runs in |
| no commit on the integration branch (`commit_on_base`) | merge ordering across plans |
| the head lives on `task/<TASK-ID>` (`branch_mismatch`) | how a branch is forked |
| every commit subject is conventional (`bad_commit_message`) | one-task-per-branch isolation, which needs topology the engine does not own |
| a merge contains every task head (`merge_not_descendant`) | abandoning a branch, a `ruling` decision |
| a merge names and sits on `plan/…` (`merge_branch_mismatch`) | `side/` and `hotfix/` conventions |

Enforcement is per dispatch: a dispatch this engine minted records
`rules: v2` in its context (and in its prompt), and only those answers are
judged — an upgrade never rejects the work it inherited.

## The policy layer: thirteen skills, and when each one loads

| Skill | Loads when | It owns |
|---|---|---|
| `executor` | always — the router and contract | the pump, the ID namespace, the two stores, secret hygiene |
| `executor-initiative` | `PHASE-ENTER intake`, or a request to classify work | classify / spike / initiative / attach, the charter |
| `executor-discovery` | the discovery phase | options comparison, brainstorm sessions |
| `executor-architecture` | architecture and design | `arch`, `adr`, `ifce`, `design` artifacts |
| `executor-spec` | the specification phase | `spec`, `risk`, `vrfy` artifacts |
| `executor-planning` | `GATE specification` passed | the `plan` payload: tasks, sections, dependencies |
| `executor-plan-regression` | `PHASE-ENTER planning` is done | the plan-set audit, repair, re-audit — gates execution |
| `executor-execution` | `PHASE-ENTER plan-regression` passed | task dispatches, reports, fix rounds, the merge |
| `executor-review` | a task reports, or the plan is ready to merge | `verdict` payloads, findings, the whole-branch audit |
| `executor-verification` | execution and review are finished | `evidence` payloads per `vrfy` criterion |
| `executor-handoff` | `PHASE-ENTER verification` passed | the rulings report, docs export, the human's decision |
| `executor-critique` | any critique gate | per-component audit, repair, re-audit |
| `executor-brainstorm` | a brainstorm artifact is needed | recorded divergent ideation |

## Feature highlights

### The journal is the state, and the fold is its only reader

Every accepted payload is one JSON line in
`.executor/INIT-NNNN/journal/events.v1.jsonl`, hash-chained (`prev_sha`,
`line_sha`) — `executor check` recomputes the chain and refuses a store
that was edited by hand. Views are a tree with one leaf per entity
(`views/index.md`, `views/plans/<PLAN>/plan.md`,
`views/tasks/<TASK>/task.md`, plus the four aggregates) and the rendered
`.md` beside each committed payload; `state.json` is a cache the engine
detects and refolds when stale. A projection is a function of the journal —
it stamps the journal tip, not the clock — so `executor check` compares a
view or a committed index with a fresh render instead of guessing. A
dispatch is single-use and answered exactly once: the journal's `answered`
map is the only authority (there is no slot file), `prompt.md` is the
worker's brief, and `payload.json` is the `respond_to` path `executor
ingest` validates against the `kind`'s schema.

Each initiative also gets `views/index.html`: one offline page with the overview,
graphs, tables, timeline, and inspector, built only from the journal. The page
makes no network requests and runs only its pinned scripts. `executor views`
writes these pages, and the store root gets `.executor/views/index.html`, which
lists every initiative and opens each page.

### Every payload is a closed, typed document

`engine/executor/schemas.py` defines each `kind` as a closed object with
anchored patterns: exact ID shapes, back-references tying a task ID to its
plan, numeric bounds pinned by a literal table, and rejections that name
the field, the expected type, and the observed value. A plan cannot cite a
task that does not exist; a verdict cannot name a round the engine did not
mint; a verdict about another diff is `round_mismatch`, not a numbering
slip.

### A payload is data; the engine writes every document

Sections carry four typed shapes — `prose`, `bullets`, `tables`
(`columns` plus `rows`), and `code` — and no string in a payload may carry
markdown syntax. A pipe table, a code fence, or a heading inside a string
is rejected as `notMatch`; a table row whose cell count differs from its
columns is `row_width`; a whitespace-only value is `nonBlank`;
`sections[].id` must be unique, because a reviewer cites it.
`engine._render_doc` is the only writer of document markdown.

```json
{"kind": "spec", "v": "v1", "dispatch_id": "D00112",
 "id": "INIT-0004-SPEC-01", "title": "Cell placement",
 "summary": "A tenant is placed in exactly one cell, deterministically.",
 "sections": [
   {"id": "determinism", "title": "Determinism",
    "prose": "The same inputs name the same cell, on every node.",
    "tables": [{"caption": "What the invariant forbids",
                "columns": ["Input", "Permitted", "Forbidden"],
                "rows": [["region, sizeClass", "any known pair", "an unknown region"]]}]}],
 "requirements": [
   {"id": "R01", "requirement": "placement is deterministic",
    "observable": "two calls with identical inputs return the same cell",
    "cites": ["INIT-0004-ARCH-01"]}],
 "constraints": [], "risks": [], "cites": ["INIT-0004-ARCH-01"]}
```

Every refusal the engine can emit — 48 of them — is listed in
`skills/executor/references/rejections.md` with its field and the action
that clears it, and `engine/tests/test_docs_agreement.py` walks the
engine's raise sites against that list so a new rejection cannot ship
undocumented.

### Plans are audited as a set, not one at a time

Per-plan review reads one payload; the defects that actually ship live
*between* payloads. `executor-plan-regression` reads the whole set against
the spec, the interface artifacts, and each other — coverage, seam closure,
ordering, constraint propagation, file ownership. Execution cannot start
until every plan is clean or the human has waived a finding by `ruling`.

### Reviewers see the package, not a paraphrase

When a task reports, the engine mints `reviews/R<NN>.package.json`:
`commit_base`, `commit_head`, the diff, and every prior finding. The
reviewer's `verdict` payload echoes `round`, `commit_base`, `commit_head`,
and `reviewed_package_sha`; a mismatch is rejected. Two verdicts are
mandatory — `spec_verdict` (PASS/FAIL against the contract) and
`quality_verdict` (APPROVED/NEEDS_FIXES/APPROVED_WITH_ROUTED_RESIDUALS) —
and findings carry `severity`, `claim`, and `evidence` quoting `path:line`.

### A fix loop with a breaker

Findings are severity-graded: `critical`/`important` enter the fix loop,
`minor` stays `open` for the final audit, `info` is recorded. Each round
is a `fix` dispatch plus a scoped re-review; near the cap the dispatch goes
to a fresh implementer one tier up (the cap is the `max_fix_rounds`
tunable, default 5, bounds 1–50). At the cap, `ESCALATE` requires
adjudicating every open finding — parked with a journaled `ruling`, never
silently dropped.

### Evidence is capability-aware, not ceremony

The implementer contract asks for the **strongest feasible evidence** for
every behavior change: a watched failing test where a harness exists, a
named alternative instrument where it does not, and an explicit
NOT-RUN/UNAVAILABLE record where nothing feasible exists. The verification
phase turns the `vrfy` criteria into `evidence` payloads with observed
output, and `executor status` counts every criterion as proven, failed,
unavailable, or unanswered — a criterion nobody ran is unproven however
obviously it "must" work. A criterion discharges on `proven`, or on `unavailable` when its `accepts` names it.

### Upstream drift has a seat

No reviewer ever gets only the diff. The critique catalogs make the
`arch`, `ifce`, and `design` artifacts required inputs of the
implementation critique, and the final reviewer takes them as required
inputs with an architecture-conformance check: where the spec and the
architecture disagree, that is a finding, and the diff alone cannot say
which side is wrong.

### Unattended runs, fail-closed

An initiative declares which phase gates a human agreed to let go
unattended — `executor autonomy`, one JSON map of phase to mode:

```text
executor autonomy                        # the policy in force, every phase
executor autonomy execution allow        # a structural gate may clear itself
```

`deny` is the default for every phase, and every ambiguity resolves to it:
a missing or malformed file, an unlisted phase, a mode spelled wrong. The
pick-class phases (`design`, `specification`), where a human chooses
between options, and handoff never clear automatically whatever the file
says. An auto-cleared gate is journaled as `by: "auto"`, visibly distinct
from a human `passed`.

### The controller carries no weight

The controller is the least reliable worker in the system — it dies,
compacts, drifts, and is under pressure at exactly the moment a judgment
call matters — so the design assumes it will get clever and takes away the
opportunity. It never authors (every artifact is a dispatch), never judges
(every verdict is a payload), never passes a gate (only `executor decide`
writes `gate_decision`, stamped `actor: human`, so a worker cannot approve
its own work), and never improvises a transition (an action with no row in
the decision table is an engine gap to record, not to approximate).

## How the engine is put together

### The CLI is the whole surface

`executor` below is `python3 <skill-base-dir>/scripts/executor`; the
launcher passes its arguments straight through.

```text
executor new "<title>"                     scaffold INIT-NNNN
executor next [INIT]                       one typed action + its prompt
executor ingest <path.json|-> [INIT]        a worker payload: validate → fold → render
executor decide <path.json|-> [INIT]        a human decision: gate_decision, ruling, resume, halt
executor change <path.json|-> [INIT]        a mid-run change request; --list reads them
executor status [INIT]                     the gate card
executor check [INIT] [--secrets|--verify-facts] chain, edges, liveness, layout, graph integrity; or scan
executor doctor [INIT]                     check + open dispatches + policy in force
executor graph [INIT] [--format json|mermaid]
executor views [INIT] [--all]              the HTML explorer, one page per initiative, plus the parent index
executor migrate [INIT] [--dry-run|--apply] the version verdict, or convert to this layout
executor autonomy [INIT] [<phase> <allow|gate|deny>]
```

Exit codes: `0` ok · `1` a check found problems · `2` usage, a payload
refusal, or an engine error. Every write goes through `create_initiative`,
`ingest`, or `emit_next`; there is no command that edits the journal
directly.

### Module map

```mermaid
flowchart LR
    CLI["cli.py — the command surface"] --> ENGINE["engine.py — emit_next, ingest, check"]
    CLI --> VIEWS["views.py — status card, render"]
    ENGINE --> SCHEMAS["schemas.py — closed, typed payload contracts"]
    ENGINE --> PATHS["paths.py — the single path authority"]
    ENGINE --> STORE["store.py — journal, chain, lock, initiative lookup"]
    ENGINE --> POLICY["policy.py — autonomy, tunables, project config"]
    STORE --> FS[("filesystem")]
```

`paths.py` is the one path authority: ~40 named `*_file`/`*_dir`
functions, and `classify(rel, store)` parses any path back into
`(store, kind, ids)` — so `executor check` can audit every file in both
stores against the naming grammar and flag drift rather than assume it.

### Versioned, and honest about skew

Each store records the engine version *and* the store-layout version that
wrote it in `meta.json`. A newer engine refuses to write into an older
layout (`store_outdated`) rather than mixing two layouts in one directory:
`executor migrate --dry-run` prints every write and removal, and
`executor migrate --apply` converts, verifies and stamps. The migration is
deterministic and byte-idempotent — a second `--apply` rewrites identical
bytes and removes nothing. A reader of an old journal gets the old fold,
not a guess.

### The merge contract

`emit_next` emits `MERGE` once every task in the plan is complete: the
action names the plan and each task's head commit. The `merge` payload is
slot-free — it answers no dispatch — so ingest checks it directly against
the fold and the repository: the plan is known and unmerged, every task is
complete, the named `merge_sha` resolves, it is contained in the branch the
payload names (`plan/<PLAN-ID>` or `initiative/<INIT-ID>`), and it contains
every task head of the plan. A merge claim about a commit that does not
exist — or a merge that drops a task's work — is a rejection, not a
plausible-sounding summary.

## The Two Stores

```mermaid
flowchart LR
    subgraph THINK["docs/executor/ - tracked"]
        C["charter, options, brainstorm payloads"] --> A["arch, adr, ifce, design"]
        A --> S["spec, risk, vrfy"]
        S --> P["plan payloads + rendered .md"]
    end
    subgraph EXEC[".executor/ - git-ignored by default"]
        J["journal/events.v1.jsonl — the truth"]
        D["dispatches/D<NNNNN>/ — prompt, payload"]
        R["plans/<PLAN>/tasks/<TASK>/ — task.json, impl/, reviews/, fixes/"]
        V["views/ — index.md, per-plan and per-task leaves, index.html explorer"]
        CH["changes/CR-NNNN/ — the request and its blast radius"]
    end
    P -->|"each task dispatch"| D
    D --> J
    J --> V
```

- **`docs/executor/`** — the thinking record, committed by
  `executor handoff`: the payloads and their rendered markdown, per
  initiative, per artifact, plus the exported journal snapshot. A reader
  who clones the repo gets the complete reasoning.
- **`.executor/`** — the execution record: the journal, the dispatch
  prompts and payloads, the plan index and one contract file per task, the
  review and fix packages, the change requests, and the run view tree.
  Git-ignored by default, safe to commit if you choose; never deleted —
  the reasoning is the point.

The split is durability-of-audience, not durability-of-value.
`.executor/` resolves from the main repository root, so **removing a
worktree cannot destroy the execution record.**

## The ID Namespace

```text
INIT-0004                      the initiative
INIT-0004-CHTR-01              its charter
INIT-0004-OPTS-01              an options comparison
INIT-0004-BRN-01               a brainstorm session
INIT-0004-ARCH-01              an architecture document
INIT-0004-ADR-03               a decision record
INIT-0004-IFCE-01              an interface/contract document
INIT-0004-DSGN-02              a component design
INIT-0004-SPEC-01              a specification, declaring R01…, C01…
INIT-0004-RISK-01              a risk register / pre-mortem
INIT-0004-VRFY-01              a verification strategy, declaring V01…
INIT-0004-P01                  a plan (its index and one file per task)
INIT-0004-P01-T03              task 3 of that plan
D00112                         the dispatch minted at journal seq 112
CR-0001                        a mid-run change request
```

**Grammar:** `INIT-<4-digit>` then `-<KIND>-<2-digit>`, plans as
`-P<2-digit>`, tasks as `-T<2-digit>`, dispatches as `D<NNNNN>` — five or
more digits, exactly the seq of the event that minted them — change
requests as `CR-<4-digit>`, review rounds as an integer `round` field
paired with the task ID. The kind segments are `CHTR`, `OPTS`, `BRN`,
`ARCH`, `ADR`, `IFCE`, `DSGN`, `SPEC`, `RISK`, `VRFY` — the closed set
`ARTIFACT_SEGMENTS` in `engine/executor/paths.py` defines them, and an ID
carrying any other segment is a `pattern` rejection. Artifact instances are
minted per kind, so a second `ADR` is `-02`, and a per-component design
mints `DSGN-01`, `-02`, … one per component the architecture declares.

Inner ids — `R<n>`, `C<n>`, `V<n>`, and a component id — are what a `cites`
list names; a composite such as `INIT-0004-SPEC-01-R07` is not an id, and
a citation states the bare `R07`.

**A payload must not cite another initiative's ID**, with one exception:
the charter's `cites` may name one, shape-checked and recorded but never
resolved against this store, because the other initiative lives in its own.
Everything else states the requirement in its own words, so an initiative
stays archivable — open the folder and every pointer resolves inside it.

## Where things live

```mermaid
flowchart TD
    R["repository root"] --> E["engine/ — the engine source, stdlib only"]
    R --> S["skills/ — one directory per skill"]
    R --> SC["scripts/ — run_tests.py, sync_engine.py, mutate.py, validators"]
    R --> P["plugin manifests — plugin.json, .antigravity-plugin/, .devin-plugin/, package.json, .agents/plugins/"]
    R --> DOC["docs/executor/ — the committed record of each initiative"]
    E --> ET["engine/tests/ — the suite"]
    S --> B["executor/scripts/lib/executor/ — the shipped copy"]
```

| Path | What it is |
|---|---|
| `engine/executor/` | the engine source: `cli.py`, `engine.py`, `schemas.py`, `paths.py`, `store.py`, `views.py`, `view_model.py`, `html_views.py`, `graph_layout.py`, `web_assets.py`, `policy.py`; the explorer's scripts, styles, and pinned vendor libraries are in `engine/executor/web/` |
| `engine/tests/` | the suite (828 tests), including the tree-walking contract tests |
| `skills/executor/` | the router skill, its prompt templates, the references, and the engine that ships with it |
| `skills/executor/scripts/executor` | the launcher; resolves `scripts/lib/executor/` relative to itself |
| `skills/executor/scripts/lib/executor/` | the installed engine — a generated mirror of `engine/executor/` |
| `skills/executor-*/` | one directory per phase skill |
| `scripts/run_tests.py` | the test runner; enforces the branch-coverage floor |
| `scripts/sync_engine.py` | mirrors the engine into the skill; `--check` is the drift gate |
| `scripts/mutate.py` | mutation testing; the allow list records equivalent survivors |
| `scripts/validate_skills.py` | the skill contract: registry, references, payload shapes |
| `scripts/lint-prompt-injection.py` | blocks override directives and concealment in skill text |
| `docs/executor/` | the committed thinking record: its index is written on every projection and the journal export at handoff (this repo is the tool, not a consumer: `docs/` is ignored here) |
| `plugin.json` | Agent Plugins manifest for Codex |
| `.antigravity-plugin/plugin.json` | Antigravity plugin manifest; shadows the root manifest there |
| `.devin-plugin/plugin.json` | Devin plugin manifest |
| `package.json` | Pi package manifest; `pi.skills` points at `./skills` |
| `.agents/plugins/marketplace.json` | Codex local/repo marketplace entry |
| `.claude-plugin/` | Claude Code plugin and marketplace manifests |
| `.executor/` | the run store — journal, dispatches, views (git-ignored) |

## Testing and CI

The engine's suite is Python and runs anywhere Python runs:

```bash
python3 scripts/run_tests.py              # full suite, 100% branch coverage gate
python3 scripts/run_tests.py --no-cover   # no coverage accounting
python3 scripts/run_tests.py -k dispatch  # by name fragment
```

Coverage is branch coverage with `fail_under = 100` in `pyproject.toml`: a
line the tests touch but do not branch is not covered. Adequacy is audited
by mutation testing — `scripts/mutate.py` mutates the AST of the engine
modules and fails if a mutant survives without a recorded reason in
`scripts/mutation-allow.json`.

CI (`.github/workflows/ci.yml`) runs the suite on ubuntu, macOS, and
Windows. Ubuntu and macOS each run three shards and upload their coverage
data; one `coverage-floor` job per family combines the shards and holds the
100% branch floor. Windows runs the same tests in six shards without coverage
accounting. CI also runs the skill contract validator, the prompt-injection
lint, and the secret scan — the engine's own `executor check --secrets` smoke
plus gitleaks over the full history.

## Safety

`.executor/` may be committed, so everything in both stores is written as
though it will be public. Credentials, tokens, and personal data never go
into any payload — a redacted existence statement and a safe shape
instead. `executor check --secrets` scans both stores and reports
file:line and the rule, never the value; reviewers treat credential-shaped
content in any diff as a `critical` finding, and a secret that reached a
diff is rotation, not a file edit. `skills/executor/references/safety.md`
carries the policy.

## Project docs

| Doc | Purpose |
|---|---|
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to change skills, references, and the engine |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | Participation standards and enforcement |
| [SECURITY.md](SECURITY.md) | Reporting vulnerabilities and how artifact secret-hygiene works |
| [CHANGELOG.md](CHANGELOG.md) | Notable changes, newest first |

This README is the project's single design document: the protocol, the
reasoning behind each invariant, and the flows that drive it all live here.

---

If the framework catches one bad merge for you, a star helps the next
engineer find it:
[github.com/Atri10/executor](https://github.com/Atri10/executor).

## License

[MIT](LICENSE)
