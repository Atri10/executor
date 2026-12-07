# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Atri10
"""One repository, seven harness manifests, and a script that holds them equal.

`scripts/validate_plugins.py` refuses a version bump that misses a manifest, a
marketplace entry that stopped pointing at the repository root, and a skill
folder whose frontmatter name drifted from its directory. These tests pin each
refusal and run the real tree, so a manifest edit that only one harness sees
fails here before it reaches a user."""
from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from _scripts import load, run_as_main

vp = load("validate_plugins.py")

AGENT_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
AGI_SCHEMA = "https://antigravity.google/schemas/v1/plugin.json"
VERSION = "3.0.0"


def build(root: Path) -> None:
    """The smallest tree that validates: every manifest, one skill, a launcher."""
    def put(rel: str, data: dict) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    put(".claude-plugin/plugin.json", {"name": "executor", "version": VERSION})
    put(".claude-plugin/marketplace.json", {"plugins": [{"name": "executor"}]})
    put("plugin.json", {"$schema": AGENT_SCHEMA, "name": "executor",
                        "version": VERSION})
    put(".agents/plugins/marketplace.json", {"plugins": [
        {"name": "executor", "source": {"source": "local", "path": "./"}}]})
    put(".antigravity-plugin/plugin.json", {"$schema": AGI_SCHEMA,
                                            "name": "executor",
                                            "version": VERSION})
    put(".devin-plugin/plugin.json", {"name": "executor", "version": VERSION})
    put("package.json", {"version": VERSION, "pi": {"skills": ["./skills"]}})
    skill = root / "skills" / "executor"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: executor\ndescription: Use when testing.\n---\n",
        encoding="utf-8")
    (skill / "scripts").mkdir()
    (skill / "scripts" / "executor").write_text("", encoding="utf-8")


def skill_md(root: Path, name: str, text: str) -> Path:
    path = root / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TreeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        build(self.root)

    def put(self, rel: str, data: dict) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def run_main(self) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(vp, "ROOT", self.root), redirect_stdout(out):
            code = vp.main()
        return code, out.getvalue()


class CleanTreeTests(TreeCase):
    def test_the_whole_manifest_set_validates(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("OK: 7 manifests, 1 skills, version 3.0.0", out)

    def test_the_entry_point_validates_the_real_repository(self):
        self.assertEqual(run_as_main("validate_plugins.py"), 0)


class ManifestRefusalTests(TreeCase):
    def test_a_missing_manifest_is_named(self):
        (self.root / "plugin.json").unlink()
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("missing manifest: plugin.json", out)

    def test_invalid_json_is_named(self):
        (self.root / ".devin-plugin" / "plugin.json").write_text(
            "{", encoding="utf-8")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON in .devin-plugin/plugin.json", out)

    def test_a_manifest_that_is_not_an_object_is_refused_by_the_reader(self):
        (self.root / "package.json").write_text("[]", encoding="utf-8")
        with mock.patch.object(vp, "ROOT", self.root), \
                self.assertRaises(TypeError):
            vp.read_json("package.json")

    def test_a_version_that_drifted_is_named(self):
        self.put("plugin.json", {"$schema": AGENT_SCHEMA, "name": "executor",
                                 "version": "9.9.9"})
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("plugin.json: version '9.9.9' != '3.0.0'", out)

    def test_the_portable_schema_is_required(self):
        self.put("plugin.json", {"name": "executor", "version": VERSION})
        _, out = self.run_main()
        self.assertIn("plugin.json: wrong or missing Agent Plugins schema", out)

    def test_the_antigravity_schema_is_required(self):
        self.put(".antigravity-plugin/plugin.json",
                 {"name": "executor", "version": VERSION})
        _, out = self.run_main()
        self.assertIn(".antigravity-plugin/plugin.json: wrong or missing schema",
                      out)

    def test_every_portable_manifest_calls_the_plugin_executor(self):
        self.put(".devin-plugin/plugin.json",
                 {"name": "other", "version": VERSION})
        _, out = self.run_main()
        self.assertIn(".devin-plugin/plugin.json: name must be 'executor'", out)

    def test_pi_points_at_the_shared_skill_tree(self):
        self.put("package.json", {"version": VERSION,
                                  "pi": {"skills": ["./other"]}})
        _, out = self.run_main()
        self.assertIn("package.json: pi.skills must be ['./skills']", out)

    def test_each_marketplace_names_exactly_one_executor_entry(self):
        self.put(".agents/plugins/marketplace.json", {"plugins": []})
        _, out = self.run_main()
        self.assertIn(".agents/plugins/marketplace.json: exactly one", out)
        self.put(".claude-plugin/marketplace.json", {"plugins": [
            {"name": "executor"}, {"name": "executor"}]})
        _, out = self.run_main()
        self.assertIn(".claude-plugin/marketplace.json: exactly one", out)

    def test_the_codex_source_points_at_the_repository_root(self):
        self.put(".agents/plugins/marketplace.json", {"plugins": [
            {"name": "executor",
             "source": {"source": "local", "path": "elsewhere"}}]})
        _, out = self.run_main()
        self.assertIn("source must point to './'", out)


class SkillTreeRefusalTests(TreeCase):
    def test_an_empty_skills_tree_is_refused(self):
        shutil.rmtree(self.root / "skills")
        (self.root / "skills").mkdir()
        _, out = self.run_main()
        self.assertIn("skills/: no skill directories found", out)

    def test_a_skill_directory_needs_a_skill_file(self):
        (self.root / "skills" / "extra").mkdir()
        _, out = self.run_main()
        self.assertIn(f"{Path('skills') / 'extra'}: missing SKILL.md", out)

    def test_a_skill_file_needs_frontmatter(self):
        skill_md(self.root, "executor", "no frontmatter here")
        _, out = self.run_main()
        self.assertIn(f"{Path('skills') / 'executor' / 'SKILL.md'}: "
                      "missing frontmatter", out)

    def test_the_declared_name_matches_the_directory(self):
        skill_md(self.root, "executor", "---\nname: other\n---\n")
        _, out = self.run_main()
        self.assertIn(f"{Path('skills') / 'executor' / 'SKILL.md'}: "
                      "name 'other' != directory 'executor'", out)

    def test_frontmatter_without_a_name_is_named_as_the_mismatch(self):
        skill_md(self.root, "executor", "---\ndescription: x\n---\n")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("name None != directory 'executor'", out)

    def test_a_duplicate_skill_name_is_refused(self):
        skill_md(self.root, "copy", "---\nname: executor\n---\n")
        _, out = self.run_main()
        self.assertIn("duplicate skill name: executor", out)

    def test_the_launcher_must_ship(self):
        (self.root / "skills" / "executor" / "scripts" / "executor").unlink()
        _, out = self.run_main()
        self.assertIn("missing launcher", out)


if __name__ == "__main__":
    unittest.main()
