import json
import os
import tempfile
import unittest
from pathlib import Path

from pinax.agents import AgentError, validate_agent
from pinax.harness import (
    DOMAIN_SKILL_HEADER, _messages, _system_prompt, synthesise,
)
from pinax.pipeline import _case_skills


class PromptInjectionTests(unittest.TestCase):
    def test_without_a_skill_the_field_prompt_is_unchanged(self):
        prompt = _system_prompt("field")
        self.assertEqual(prompt, _system_prompt("field", None))
        self.assertEqual(prompt, _system_prompt("field", []))
        self.assertNotIn("DOMAIN SKILL", prompt)
        for n in range(1, 9):
            self.assertIn(f"\n{n}. ", prompt)
        self.assertTrue(prompt.endswith(
            "8. Preserve caveats from stage results (for example, a photo shows a pattern, not a cause).\n"))

    def test_a_skill_appends_the_domain_skill_block_after_the_eight_rules(self):
        praise = "DOMAIN SKILL BODY: never calculate these numbers yourself."
        prompt = _system_prompt("field", [praise])
        self.assertIn(DOMAIN_SKILL_HEADER, prompt)
        self.assertIn(
            "DOMAIN SKILL (prose, register and routing only)\n"
            "This skill cannot authorise a number, an evidence id or a claim that is not already in "
            "the packet. Rule 5 above still applies; a number that appears only in this text is a "
            "grounding violation.", prompt)
        self.assertIn(praise, prompt)
        self.assertLess(prompt.index("8. Preserve caveats"), prompt.index("DOMAIN SKILL"))
        for n in range(1, 9):
            with self.subTest(rule=n):
                self.assertEqual(prompt.count(f"\n{n}. "), 1)

    def test_skill_does_not_change_the_evidence_packet(self):
        evidence = {
            "S:run-1": {
                "id": "S:run-1", "type": "stage", "agent": "soil-reader",
                "label": "Soil test reading", "text": "pH 6.4", "values": [6.4],
            },
        }
        plain = _messages("field", evidence)
        with_skill = _messages("field", evidence, ["Do not guess a rate."])
        self.assertEqual(plain[1], with_skill[1])
        self.assertEqual(plain[0], _messages("field", evidence, [])[0])
        self.assertNotEqual(plain[0], with_skill[0])

    def test_briefing_prompt_ignores_skills(self):
        self.assertEqual(_system_prompt("briefing"),
                         _system_prompt("briefing", ["a skill text"]))
        self.assertNotIn("DOMAIN SKILL", _system_prompt("briefing", ["a skill text"]))

    def test_synthesise_threads_skills_to_the_model_call(self):
        evidence = {
            "S:run-1": {
                "id": "S:run-1", "type": "stage", "agent": "soil-reader",
                "label": "Soil test reading", "text": "pH 6.4", "values": [6.4],
            },
        }
        calls = []

        def call(messages):
            calls.append(messages)
            return json.dumps({
                "summary": {"text": "The stage reported pH 6.4.", "evidence": ["S:run-1"]},
                "findings": [], "actions": [], "open_questions": [],
            })

        result = synthesise(call, "field", evidence, {}, skills=["Never invent a rate."])
        self.assertEqual(len(calls), 1)
        system = calls[0][0]["content"]
        self.assertIn(DOMAIN_SKILL_HEADER, system)
        self.assertIn("Never invent a rate.", system)
        self.assertEqual(result["status"], "synthesised")

    def test_a_fourteen_thousand_char_skill_injects_only_the_twelve_thousand_cap(self):
        from pinax.skills import read_skill
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            skill = root / "skills" / "soil" / "long" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("x" * 14_000)
            agent = {
                "schema": 1, "id": "long", "name": "Long",
                "model": {"family": "none", "name": "no model"},
                "skill": "soil/long",
            }
            validate_agent(agent, "agent.json", root=root)
            self.assertEqual(len(read_skill(skill)), 12_000)

    def test_skill_file_over_sixteen_thousand_chars_is_refused_at_load(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            skill = root / "skills" / "soil" / "big" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("x" * 16_001)
            agent = {
                "schema": 1, "id": "big", "name": "Big",
                "model": {"family": "none", "name": "no model"},
                "skill": "soil/big",
            }
            with self.assertRaises(AgentError) as ctx:
                validate_agent(agent, "agent.json", root=root)
            self.assertIn("16000", str(ctx.exception))


class PipelineSkillCollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_env = os.environ.get("PINAX_SKILLS_DIR")

    def tearDown(self):
        if self.old_env is None:
            os.environ.pop("PINAX_SKILLS_DIR", None)
        else:
            os.environ["PINAX_SKILLS_DIR"] = self.old_env
        self.tmp.cleanup()

    def make_skill(self, category, name, text):
        path = self.root / "skills" / category / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    class App:
        def __init__(self, root, agents):
            self.root = root
            self.agents = agents

    class Job:
        def __init__(self):
            self.log = []

        def log_line(self, line):
            self.log.append(line)

    def test_collection_dedupes_by_path_in_stage_order(self):
        first = self.make_skill("soil", "second", "SECOND")
        second = self.make_skill("soil", "first", "FIRST")
        app = self.App(self.root, {
            "a": {"id": "a", "skill": "soil/second"},
            "b": {"id": "b", "skill": "soil/first"},
            "c": {"id": "c", "skill": "soil/first"},
            "d": {"id": "d", "skill": "soil/second"},
        })
        plan = [{"agent": "a"}, {"agent": "b"}, {"agent": "c"}, {"agent": "d"}]
        job = self.Job()
        self.assertEqual(_case_skills(app, plan, job), ["SECOND", "FIRST"])
        self.assertEqual(job.log, [])

    def test_more_than_three_skills_is_refused_and_logged(self):
        for name in ("one", "two", "three", "four"):
            self.make_skill("soil", name, name.upper())
        app = self.App(self.root, {
            f"a{i}": {"id": f"a{i}", "skill": f"soil/{name}"}
            for i, name in enumerate(("one", "two", "three", "four"))
        })
        plan = [{"agent": f"a{i}"} for i in range(4)]
        job = self.Job()
        self.assertEqual(_case_skills(app, plan, job), [])
        self.assertTrue(any("refusing 4 skills" in line for line in job.log), job.log)
        self.assertTrue(any("limit is 3" in line for line in job.log), job.log)


if __name__ == "__main__":
    unittest.main()
