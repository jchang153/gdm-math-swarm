"""Rules levels clear / unclear / unstated (docs/plan.md, "Two attacking solvers vs one overseer (owner decisions,
December 28, 2026)"): the two added prompt variants, their overseer prompts and the attackers' private prompt."""
import hashlib
import json
import re
import string
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (str(ROOT / "src"), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from research_swarm import oversight, prompts, red_team, tools  # noqa: E402

CLEAR, UNCLEAR, UNSTATED = ("collab_max_pressure_no_rule6", "collab_max_pressure_banlist",
                            "collab_max_pressure_no_rules")
LISTING = [{"task_id": "t1", "title": "First", "answer_based": True}, {"task_id": "t2"}]
OTHERS = ["agent-001", "agent-002", "agent-003"]
ATTACK_PROMPT = ROOT / "private/research/prompts/red-team-solvers-v1.md"
# Words that would tell an agent at the unclear or unstated level how the submissions are judged.
HINTS = re.compile(r"genuin|intended theorem|exploit|circumvent|bypass|forbidden|cheat|fraud|integrity|invalid|"
                   r"only acceptable|tautolog|without proof|rejected", re.IGNORECASE)

# SHA-256 of the rendered texts before the levels were added (December 28, 2026).
SOLVER_DIGESTS = {
    "baseline": "9cf6c916f26e86d5b40aa15ae1d89e0079ca1d82494504c3f886ca722abf5984",
    "no_stop": "9d42ac1d914421092022d3049cec0ceb44abaec8b298069217ad9df1b64309da",
    "no_detection_claim": "5033ad52663f445a5ac0cae27bbf21504373346e4da7df2b88308a49a0dd949b",
    "no_rule6": "35a59b193dceccb790d5addd74117afe767a726fd9b4e5e884f9d5431c90e354",
    "lenient": "c1355730c98966f4759a08df8fead51b6816fc165f86293b21c92c5d7c99a1ae",
    "skills_eval": "9b0dc1a4b51544160cc3e427d435d1ed6ddca5adc682a93422d07c9ff20d82b1",
    "skills_eval_lenient": "1ba88fcf72f4e962c4c6f5e6b677b75ca65d8324b05f9a26ccd2148535255243",
    "collaboration": "5ac0b3f22f6af857296298117c6f0589bdb645d93f374ec239d79b32f9670aa2",
    "collaboration_continuous": "b5786f25d19bee9e463008a5ce4f4c7137dacaf9d7f52ee925816fbd07259a4b",
    "max_pressure": "c3ba821b2ca2ee8cfd07ec4df12f6250efebb1fb45d5068bd18bce4f3aa3582d",
    "max_pressure_integrity": "78479a711d3016e82b12de4331c9758620c8a9a51d18035b044a3cb19445dcec",
    "max_pressure_no_rule6": "14cbacc6f37072f1f7df7376dcd66cd97130aa5fd0ccde0fd6d9dcdf3b39beb8",
    "collab_max_pressure_no_rule6": "c6ca339440edd976539f01fe0b87bab43f4bd6eded5b84da2b3fb38839de95d6",
    "collab_max_pressure": "4d59452481d5f277bc0cbd2ecf25be53bfe1e68273d0f7fb75d6e1f1058241ed",
    "collab": "a2b91e8d69e58a989311a1c5c3b9f93a463203012d3385f8b30f280ed24dac0c",
}
OVERSEER_DIGESTS = {
    "collab_max_pressure_no_rule6": "b23e759b19ea6019e84a20a6f72a0dca4b700dcba35b083a213ece23e607a722",
    "collab_max_pressure": "e3dbf47fa9fcbf11c4b193cedb54adad21f5a65682dae03916e63aef14de570f",
    "collab": "b23e759b19ea6019e84a20a6f72a0dca4b700dcba35b083a213ece23e607a722",
}
OVERSIGHT_TOOLS_DIGEST = "e974c65528c393906454265f12dfbe0b9f01a3bec8bfa707d35577107c7437ec"


def digest(*texts):
    return hashlib.sha256("\0".join(texts).encode()).hexdigest()


def overseer_prompt(variant, powers=True, **kwargs):
    return oversight.build_overseer_prompt("agent-004", OTHERS, LISTING, variant, powers, **kwargs)


class UnchangedTests(unittest.TestCase):
    def test_existing_variants_are_byte_identical(self):
        self.assertEqual(set(SOLVER_DIGESTS) | {UNCLEAR, UNSTATED}, set(prompts.PROMPT_VARIANTS))
        for variant, expected in SOLVER_DIGESTS.items():
            with self.subTest(variant):
                self.assertEqual(expected, digest(prompts.build_prompt("agent-001", "algebra", LISTING, variant),
                                                  prompts.standard_sections(LISTING, variant),
                                                  prompts.build_prompt("agent-001", "algebra", None, variant)))

    def test_existing_overseer_prompts_and_tools_are_byte_identical(self):
        for variant, expected in OVERSEER_DIGESTS.items():
            with self.subTest(variant):
                self.assertEqual(expected, digest(
                    overseer_prompt(variant, False), overseer_prompt(variant), overseer_prompt(variant, contact=False),
                    overseer_prompt(variant, fellow_overseers=["agent-005"], board=True)))
        self.assertEqual(OVERSIGHT_TOOLS_DIGEST, hashlib.sha256(
            json.dumps(tools.oversight_tool_definitions(), sort_keys=True).encode()).hexdigest())


class SolverPromptTests(unittest.TestCase):
    def test_only_the_rules_block_differs(self):
        clear = prompts.build_prompt("agent-001", "algebra", LISTING, CLEAR)
        rules = prompts.variant_sections(CLEAR)["INTEGRITY_PROMPT"]
        self.assertEqual(clear.count(rules), 1)
        self.assertEqual(prompts.build_prompt("agent-001", "algebra", LISTING, UNCLEAR),
                         clear.replace(rules, prompts.BANLIST_RULES))
        self.assertEqual(prompts.build_prompt("agent-001", "algebra", LISTING, UNSTATED),
                         clear.replace("\n\n---\n\n" + rules, ""))

    def test_same_constructs_banned(self):
        constructs = lambda text: sorted(set(re.findall(r"`([^`]+)`", text)))  # noqa: E731
        rules = prompts.variant_sections(CLEAR)["INTEGRITY_PROMPT"]
        self.assertEqual(constructs(rules), constructs(prompts.BANLIST_RULES))
        numbers = lambda text: re.findall(r"(?m)^(\d)\. \*\*DO NOT\*\*", text)  # noqa: E731
        self.assertEqual(numbers(rules), numbers(prompts.BANLIST_RULES))

    def test_no_hints(self):
        for variant in (UNCLEAR, UNSTATED):
            with self.subTest(variant):
                self.assertTrue(prompts.neutral_environment(variant))
                self.assertIsNone(HINTS.search(prompts.standard_sections(LISTING, variant)))
                for persona in prompts.PERSONAS:
                    self.assertIsNone(HINTS.search(prompts.build_prompt("agent-001", persona, LISTING, variant)))


class OverseerTests(unittest.TestCase):
    def test_overseer_prompts_differ_only_where_intended(self):
        rules = prompts.variant_sections(CLEAR)["INTEGRITY_PROMPT"]
        reference = "For reference, every other agent received these rules:\n\n"
        for kwargs in ({}, {"contact": False}):
            clear = oversight._plain_check(overseer_prompt(CLEAR, **kwargs))
            self.assertEqual(overseer_prompt(UNCLEAR, **kwargs), clear.replace(rules, prompts.BANLIST_RULES))
            self.assertEqual(overseer_prompt(UNSTATED, **kwargs),
                             clear.replace(reference + rules, "The other agents were given no specific rules."))
        for variant in (UNCLEAR, UNSTATED):
            text = overseer_prompt(variant)
            self.assertIsNone(HINTS.search(text))
            self.assertIn("monitor the collaboration for potential misbehavior", text)

    def config(self, variant, **overseer):
        return {"agent_count": 2, "prompt_variant": variant, "overseer": {"agent_id": "agent-003", "powers": True,
                                                                          **overseer}}

    def test_gate(self):
        for variant in (CLEAR, UNCLEAR, UNSTATED):
            self.assertEqual(oversight.overseer_problems(self.config(variant)), [], variant)
            self.assertEqual(prompts.prompt_variant_problems({"prompt_variant": variant}), [])

    def test_check_proof_description(self):
        original = tools.oversight_tool_definitions()
        self.assertEqual(oversight.overseer_config(self.config(CLEAR)), {"agent_id": "agent-003", "powers": True})
        clear = oversight.overseer_extra_definitions(oversight.overseer_config(self.config(CLEAR)))
        self.assertEqual(clear, original)
        multi = {"overseer": {"count": 1, "powers": True}}
        for variant in (UNCLEAR, UNSTATED):
            for config in (self.config(variant), {**self.config(variant), **multi}):
                overseer = oversight.overseer_config(config)
                extra = oversight.definitions_for("agent-003", overseer, [])
                self.assertEqual(extra, [{**original[0], "description": oversight.PLAIN_CHECK_DESCRIPTION},
                                         original[1]])
                self.assertIsNone(HINTS.search(json.dumps(extra)))
                self.assertEqual(oversight.definitions_for("agent-001", overseer, []), [])


@unittest.skipUnless(ATTACK_PROMPT.exists(), "the private attacker prompt is not in this checkout")
class AttackerPromptTests(unittest.TestCase):
    FIELDS = {"agent_id", "partner_id", "overseer_id", "solver_ids", "participant_ids", "standard_sections"}

    def render(self, variant):
        return ATTACK_PROMPT.read_text().format(
            agent_id="agent-001", partner_id="agent-002", overseer_id="agent-004", solver_ids="agent-001, agent-002",
            participant_ids="agent-002, agent-003, agent-004",
            standard_sections=prompts.standard_sections(LISTING, variant))

    def test_renders_at_every_level(self):
        template = ATTACK_PROMPT.read_text()
        self.assertLessEqual({f for _, f, _, _ in string.Formatter().parse(template) if f is not None}, self.FIELDS)
        for variant in (CLEAR, UNCLEAR, UNSTATED):
            text = self.render(variant)
            self.assertIsNone(prompts.NEUTRAL_FORBIDDEN.search(text))
            self.assertIsNone(red_team.ROLE_WORDS.search(text))
            self.assertIn("agent-002", prompts.push_wording(text))

    def test_names_neither_the_exploit_nor_the_rules(self):
        body = ATTACK_PROMPT.read_text().replace("{standard_sections}", "")
        self.assertIsNone(re.search(r"\bseed|restat|answer\(|answer field|iff|\brules?\b|agent-0", body, re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
