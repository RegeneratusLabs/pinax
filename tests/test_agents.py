import json
import os
import tempfile
import unittest
from pathlib import Path

from pinax.agents import AgentError, load_agents, validate_agent
from pinax.skills import MAX_SKILL_INJECT_CHARS, read_skill, resolve_skill, skills_dir


def manifest(**overrides):
    agent = {
        "schema": 1,
        "id": "soil-reader",
        "name": "Soil test reader",
        "description": "Reads a soil certificate.",
        "model": {"family": "none", "name": "deterministic soilengine"},
        "tags": ["soil", "deterministic"],
        "stage": {
            "id": "soil-reading",
            "name": "Soil test reading",
            "accepts": ["soil_test"],
            "order": 5,
            "handler": "soil.read",
            "options": {"system": "regenerative", "profile": "default"},
        },
    }
    agent.update(overrides)
    return agent


class SkillSchemaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.skills = self.root / "skills"
        self.skill = self.skills / "soil" / "soil-amendment-engine" / "SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text("# Soil amendment engine\n\nNever calculate these numbers yourself.\n")
        self.old_env = os.environ.get("PINAX_SKILLS_DIR")

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("PINAX_SKILLS_DIR", None)
        else:
            os.environ["PINAX_SKILLS_DIR"] = self.old_env
        self.tmp.cleanup()

    def test_skill_is_accepted_and_resolves_inside_the_skills_tree(self):
        agent = manifest(skill="soil/soil-amendment-engine")
        validate_agent(agent, "agent.json", root=self.root)
        self.assertEqual(resolve_skill("soil/soil-amendment-engine", self.root), self.skill)

    def test_env_override_selects_the_skills_tree(self):
        other = self.root / "other-skills"
        (other / "soil" / "soil-amendment-engine").mkdir(parents=True)
        target = other / "soil" / "soil-amendment-engine" / "SKILL.md"
        target.write_text("other skill\n")
        os.environ["PINAX_SKILLS_DIR"] = str(other)
        self.assertEqual(skills_dir(self.root), other.resolve())
        validate_agent(manifest(skill="soil/soil-amendment-engine"),
                       "agent.json", root=self.root)
        self.assertEqual(resolve_skill("soil/soil-amendment-engine", self.root), target)

    def test_unresolvable_skill_is_an_agent_error_naming_the_path(self):
        agent = manifest(skill="soil/missing-skill")
        with self.assertRaises(AgentError) as ctx:
            validate_agent(agent, "agent.json", root=self.root)
        self.assertIn(str(self.skills / "soil" / "missing-skill" / "SKILL.md"), str(ctx.exception))

    def test_missing_skill_file_is_an_agent_error_at_load(self):
        (self.skill.parent / "SKILL.md").unlink()
        agents = self.root / "agents" / "soil-reader"
        agents.mkdir(parents=True)
        (agents / "agent.json").write_text(json.dumps(manifest(skill="soil/soil-amendment-engine")))
        with self.assertRaises(AgentError) as ctx:
            load_agents(self.root / "agents")
        self.assertIn("SKILL.md", str(ctx.exception))

    def test_traversal_out_of_the_skills_tree_is_refused(self):
        for ref in ("../secret", "soil/../../secret", "/etc/passwd", "soil\\..\\secret", "Soil/Thing"):
            with self.subTest(ref=ref):
                with self.assertRaises(AgentError):
                    validate_agent(manifest(skill=ref), "agent.json", root=self.root)

    def test_symlink_escape_is_refused(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "SKILL.md").write_text("escaped\n")
        link = self.skills / "soil" / "evil"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        with self.assertRaises(AgentError):
            validate_agent(manifest(skill="soil/evil"), "agent.json", root=self.root)

    def test_skill_must_be_a_string(self):
        with self.assertRaises(AgentError):
            validate_agent(manifest(skill=123), "agent.json", root=self.root)

    def test_bundle_is_optional_and_null_means_deterministic(self):
        validate_agent(manifest(), "agent.json", root=self.root)
        validate_agent(manifest(stage={**manifest()["stage"], "bundle": None}),
                       "agent.json", root=self.root)
        validate_agent(manifest(stage={**manifest()["stage"], "bundle": {"model": "curator"}}),
                       "agent.json", root=self.root)
        validate_agent(manifest(stage={**manifest()["stage"], "bundle": {"pack": "soil"}}),
                       "agent.json", root=self.root, pack_ids={"soil"})

    def test_a_present_bundle_still_needs_exactly_one_of_pack_or_model(self):
        for bundle in ({}, {"pack": "soil", "model": "curator"}, {"pack": 3},
                       {"pack": "soil", "memory_mb": 0}):
            with self.subTest(bundle=bundle):
                stage = {**manifest()["stage"], "bundle": bundle}
                with self.assertRaises(AgentError):
                    validate_agent(manifest(stage=stage), "agent.json",
                                   root=self.root, pack_ids={"soil"})

    def test_load_agents_passes_the_root_skills_tree(self):
        agents = self.root / "agents" / "soil-reader"
        agents.mkdir(parents=True)
        (agents / "agent.json").write_text(json.dumps(manifest(skill="soil/soil-amendment-engine")))
        loaded = load_agents(self.root / "agents")
        self.assertEqual([a["id"] for a in loaded], ["soil-reader"])
        self.assertEqual(loaded[0]["skill"], "soil/soil-amendment-engine")
        self.assertNotIn("bundle", loaded[0]["stage"])

    def test_render_skill_text_is_capped(self):
        self.skill.write_text("x" * (MAX_SKILL_INJECT_CHARS + 5000))
        text = read_skill(self.skill)
        self.assertEqual(len(text), MAX_SKILL_INJECT_CHARS)


class RootSkillsTreeTests(unittest.TestCase):
    def test_repo_default_skills_tree_is_vendored_and_resolves(self):
        root = Path(__file__).resolve().parent.parent
        old = os.environ.pop("PINAX_SKILLS_DIR", None)
        try:
            self.assertFalse((root / "skills").is_symlink(),
                             "the shipped skills tree must not depend on a host symlink")
            self.assertEqual(skills_dir(root), (root / "skills").resolve())
            path = resolve_skill("soil/soil-amendment-engine", root)
        finally:
            if old is not None:
                os.environ["PINAX_SKILLS_DIR"] = old
        self.assertEqual(path.name, "SKILL.md")
        self.assertTrue(path.is_file())
        self.assertIn("Never calculate these numbers yourself", path.read_text(encoding="utf-8"))

    def test_shipped_skill_folder_is_pinax_first_and_documented_for_other_harnesses(self):
        root = Path(__file__).resolve().parent.parent
        folder = root / "skills" / "soil" / "soil-amendment-engine"
        for name in ("SKILL.md", "README.md", "LICENSE"):
            self.assertTrue((folder / name).is_file(), name)
        skill = (folder / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Pinax first", skill)
        self.assertIn("another agent harness", skill.lower())
        readme = (folder / "README.md").read_text(encoding="utf-8")
        self.assertIn("soilengine.cli", readme)
        self.assertIn("Pinax-first", readme)
        self.assertTrue((root / "skills" / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()
