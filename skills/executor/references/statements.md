# Atomic Statement Graph

The v3 graph makes claims machine-checkable. A statement is one substantive
fact, assumption, argument, decision, requirement, constraint, risk,
criterion, or task with a canonical id, a kind, text, optional evidence, and
typed references to other statements.

## Ids and kinds

A statement's full id is `<ARTIFACT-ID|PLAN-ID>#<LOCAL-ID>`, for example
`INIT-0001-BRN-01#F02`. The local prefix must match its kind:

| Kind | Prefix | Extra contract |
|---|---|---|
| fact | `F` | carries a concrete `source` |
| assumption | `A` | carries `verify_by` |
| argument | `G` | at least one typed `ref` |
| decision | `D` | `cost_if_wrong` and at least one `ref` |
| requirement | `R` | `observable` and `priority` |
| constraint | `C` | `observable` and `enforced_by` |
| risk | `K` | `likelihood`, `impact`, `mitigation` |
| criterion | `V` | `procedure` and a `verifies` ref |
| task | `T` | usually projected from `plan.tasks` |

## Sources

A `source` is one of `repo` (`path`, `commit`, optional `lines` and `symbol`),
`command` (`cmd`, `observed`), `doc` (`ref` or `url`), or `ruling` (`ref`).
`executor check --verify-facts` re-checks repo sources against their commit
and reports drift as `stale_fact`.

## Edges and integrity

`refs` are typed: `based_on`, `supports`, `assumes`, `contradicts`, `resolves`,
`satisfies`, `implements`, `verifies`, `supersedes`. The engine enforces a
per-kind edge matrix, rejects self, dangling, and superseded targets, and
requires `based_on`/`supersedes` to stay acyclic. Supersession flips the old
statement to `status: "superseded"` and records `superseded_by`.

A change request may name `statements`. The engine computes the exact
transitive downstream impact over impact edges; no prose is scanned.

## Context slices

Large initiatives keep dispatch prompts small. `context_slice()` selects
statements by `component` or seed ids and expands `hops` edges; the generated
dispatch prompt includes the result under `## Statement context`. Cite those
ids verbatim in the payload you write.

## Projections

Markdown documents render one section `lead` paragraph, each statement as an
anchored `[#LOCAL-ID]` item, its source as a link, and each typed ref as a
link. The offline explorer reads the same folded graph from the view model.
