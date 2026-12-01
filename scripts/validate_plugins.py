#!/usr/bin/env python3
"""Validate every harness manifest against the shared skill bundle."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATHS = (
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    "plugin.json",
    ".agents/plugins/marketplace.json",
    ".antigravity-plugin/plugin.json",
    ".devin-plugin/plugin.json",
    "package.json",
)


def read_json(relative: str) -> dict:
    path = ROOT / relative
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AssertionError(f"missing manifest: {relative}") from exc
    except json.JSONDecodeError as exc:
        raise AssertionError(f"invalid JSON in {relative}: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"manifest must be a JSON object: {relative}")
    return data


def main() -> int:
    errors: list[str] = []
    manifests: dict[str, dict] = {}

    for relative in MANIFEST_PATHS:
        try:
            manifests[relative] = read_json(relative)
        except AssertionError as exc:
            errors.append(str(exc))

    if errors:
        for error in errors:
            print(f"FAIL: {error}")
        return 1

    claude = manifests[".claude-plugin/plugin.json"]
    portable = manifests["plugin.json"]
    antigravity = manifests[".antigravity-plugin/plugin.json"]
    devin = manifests[".devin-plugin/plugin.json"]
    pi = manifests["package.json"]
    codex_marketplace = manifests[".agents/plugins/marketplace.json"]
    claude_marketplace = manifests[".claude-plugin/marketplace.json"]

    expected_version = claude["version"]
    for name, manifest in (
        ("plugin.json", portable),
        (".antigravity-plugin/plugin.json", antigravity),
        (".devin-plugin/plugin.json", devin),
        ("package.json", pi),
    ):
        if manifest.get("version") != expected_version:
            errors.append(
                f"{name}: version {manifest.get('version')!r} != {expected_version!r}"
            )

    if portable.get("$schema") != "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json":
        errors.append("plugin.json: wrong or missing Agent Plugins schema")
    if antigravity.get("$schema") != "https://antigravity.google/schemas/v1/plugin.json":
        errors.append(".antigravity-plugin/plugin.json: wrong or missing schema")

    for name, manifest in (
        ("plugin.json", portable),
        (".antigravity-plugin/plugin.json", antigravity),
        (".devin-plugin/plugin.json", devin),
    ):
        if manifest.get("name") != "executor":
            errors.append(f"{name}: name must be 'executor'")

    pi_skills = pi.get("pi", {}).get("skills")
    if pi_skills != ["./skills"]:
        errors.append("package.json: pi.skills must be ['./skills']")

    for name, marketplace in (
        (".agents/plugins/marketplace.json", codex_marketplace),
        (".claude-plugin/marketplace.json", claude_marketplace),
    ):
        entries = [p for p in marketplace.get("plugins", []) if p.get("name") == "executor"]
        if len(entries) != 1:
            errors.append(f"{name}: exactly one 'executor' plugin entry required")

    codex_entry = next(
        (p for p in codex_marketplace.get("plugins", []) if p.get("name") == "executor"),
        {},
    )
    if codex_entry.get("source") != {"source": "local", "path": "./"}:
        errors.append(".agents/plugins/marketplace.json: source must point to './'")

    skill_dirs = sorted(p for p in (ROOT / "skills").iterdir() if p.is_dir())
    if not skill_dirs:
        errors.append("skills/: no skill directories found")
    names: set[str] = set()
    for skill_dir in skill_dirs:
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            errors.append(f"{skill_dir.relative_to(ROOT)}: missing SKILL.md")
            continue
        text = skill_file.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            errors.append(f"{skill_file.relative_to(ROOT)}: missing frontmatter")
            continue
        frontmatter = text[4:].split("\n---\n", 1)[0]
        declared = next(
            (line[5:].strip() for line in frontmatter.splitlines() if line.startswith("name:")),
            None,
        )
        if declared != skill_dir.name:
            errors.append(
                f"{skill_file.relative_to(ROOT)}: name {declared!r} != directory {skill_dir.name!r}"
            )
        if declared is not None:
            if declared in names:
                errors.append(f"duplicate skill name: {declared}")
            names.add(declared)

    launcher = ROOT / "skills/executor/scripts/executor"
    if not launcher.is_file():
        errors.append("skills/executor/scripts/executor: missing launcher")

    if errors:
        for error in errors:
            print(f"FAIL: {error}")
        return 1
    print(f"OK: {len(MANIFEST_PATHS)} manifests, {len(skill_dirs)} skills, version {expected_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
