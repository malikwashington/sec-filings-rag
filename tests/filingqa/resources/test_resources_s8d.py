"""WJ3 covers the shipped workflow schemas and the enough step's reply handling."""

import json
import tempfile
import unittest
from argparse import Namespace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from filingqa import canonical, cli, model_steps


WORKFLOW = Path(__file__).resolve().parents[3] / "filingqa/resources/workflow.json"
# The CLI's rubric_sha256 covers UTF-8 text only. The setup fingerprint also
# includes workflow.json's raw bytes via code_digest. Hash each canonical rubric
# here to isolate its text and schema from changes elsewhere in that file.
REFUSED_ENOUGH_SHA256 = (  # the schema the provider refused
    "c2e59c213d2c4466128adf034bd2f47f44972257f03aa9a4860da57c65bf2f58"
)
# Refused constructs established against the provider's API on 2026-12-02.
REFUSED_CONSTRUCTS = {
    "keywords": {"if", "then", "else"},
    "property schemas": ({},),
    "schema types": (bool,),
}
ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["search", "other_period", "other_form", "give_up"]},
        "value": {"type": ["string", "null"]},
    },
    "required": ["action", "value"],
    "additionalProperties": False,
}


def rubrics():
    return json.loads(WORKFLOW.read_text(encoding="utf-8"))["rubrics"]


def enough_rubric():
    # Keep shape and reply tests independent of the version-name assertion.
    [rubric] = [value for name, value in rubrics().items() if name.startswith("enough-")]
    return rubric


def refused_constructs(schema, path):
    if isinstance(schema, REFUSED_CONSTRUCTS["schema types"]):
        yield path, "boolean schema"
        return
    if not isinstance(schema, dict):
        yield path, "expected a schema object"
        return
    for keyword, value in schema.items():
        child = f"{path}.{keyword}"
        if keyword in REFUSED_CONSTRUCTS["keywords"]:
            yield child, keyword
        if keyword in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
            for name, subschema in value.items():
                if keyword == "properties" and subschema in REFUSED_CONSTRUCTS["property schemas"]:
                    yield f"{child}.{name}", "empty property schema"
                yield from refused_constructs(subschema, f"{child}.{name}")
        elif keyword in ("anyOf", "oneOf", "allOf", "prefixItems"):
            for index, subschema in enumerate(value):
                yield from refused_constructs(subschema, f"{child}[{index}]")
        elif keyword == "additionalProperties" and isinstance(value, bool):
            continue  # A closed object's additionalProperties flag is supported.
        elif keyword in ("items", "additionalProperties", "contains", "propertyNames", "not",
                         "if", "then", "else", "unevaluatedItems", "unevaluatedProperties",
                         "contentSchema"):
            yield from refused_constructs(value, child)


class WorkflowSchemaTests(unittest.TestCase):
    def test_all_rubrics_avoid_provider_refusals(self):
        violations = [
            problem for name, rubric in rubrics().items()
            for problem in refused_constructs(rubric["schema"], name)
        ]
        self.assertEqual(violations, [])

    def test_next_is_null_or_the_existing_action(self):
        row = enough_rubric()["schema"]["properties"]["needs"]["items"]
        self.assertEqual(row["properties"]["next"], {"anyOf": [{"type": "null"}, ACTION_SCHEMA]})
        self.assertIs(row["properties"]["next"]["anyOf"][1]["additionalProperties"], False)

    def test_rubric_versions(self):
        """DELIBERATE PIN. All three rubric names stay at version 1."""
        self.assertEqual(set(rubrics()), {"needs-1", "judge-1", "enough-1"})

    def test_rubric_text_digests(self):
        """DELIBERATE PIN. The schema revision preserves all three prompt digests."""
        with tempfile.TemporaryDirectory() as records, patch.object(cli.os, "environ", {"ANTHROPIC_API_KEY": "test-key"}):
            args = Namespace(needs_model=None, judge_model=None, enough_model=None, judge_candidates=None,
                             no_helpers=False, helper_daily_limit="20", records=Path(records))
            _, _, setup = cli._workflow_options(args, helper_call=None)
        self.assertEqual(setup["rubric_sha256"], {
            "needs": "9f344354ae074cb8cd1b797ab1c5fce7c379ac2b3fa33deae654b203e39ad76d",
            "judge": "33e7b2308b16e31897ef353db05d675e4e03fb6b7912524cc51d83de37a9f682",
            "enough": "ef4ac2fd257efa8e7393a604044882328c1fad445bb183619794215d99b0a990",
        })

    def test_needs_and_judge_rubric_digests(self):
        """DELIBERATE PIN. The needs and judge rubrics retain both text and schema."""
        current = rubrics()
        for name, digest in {
            "needs-1": "56ab050fb6f239ccc49f04397609b6de8c7dc3a34ffc37889d2e1fa63fe45b91",
            "judge-1": "d6d8ec48f1b2d045d8ce334237162e21dd337b5efd289ca9c6738fa154230f67",
        }.items():
            with self.subTest(rubric=name):
                self.assertEqual(sha256(canonical(current[name])).hexdigest(), digest)

    def test_enough_rubric_digest_changes(self):
        self.assertNotEqual(sha256(canonical(rubrics()["enough-1"])).hexdigest(), REFUSED_ENOUGH_SHA256)


class EnoughReplyTests(unittest.TestCase):
    def check_reply(self, state, suggestion, verdict, *, dropped, expected_next=None):
        row = {"id": "n1", "state": state, "next": suggestion}
        expected_dropped = [row.copy()] if dropped else []
        helper = Mock(return_value={
            "status": "ok", "value": {"needs": [row], "verdict": verdict},
            "reason": None, "usage": {}, "cost_usd": None,
        })
        rubric = enough_rubric()
        need = {"id": "n1", "kind": "passage", "topic": "oil prices"}
        result = model_steps.enough(helper, "model", "What affected oil prices?", [need],
                                    {}, 1, 1, rubric)
        helper.assert_called_once()
        self.assertEqual(helper.call_args.args[3], rubric["schema"])
        self.assertEqual(result["status"], "scored")
        self.assertEqual(result["verdict"], verdict)
        self.assertEqual(result["needs"], [{"id": "n1", "state": state, "next": expected_next}])
        self.assertEqual(result["dropped"], expected_dropped)

    def test_met_drops_valid_search(self):
        """DELIBERATE PIN. A met row is readable and its otherwise valid action is dropped."""
        self.check_reply("met", {"action": "search", "value": "oil prices"}, "enough", dropped=True)

    def test_not_met_keeps_null(self):
        """A null model suggestion is accepted and code supplies the passage search."""
        self.check_reply("not_met", None, "gather_more", dropped=False,
                         expected_next={"action": "search", "value": "oil prices"})

    def test_malformed_action_drops_only_the_suggestion(self):
        """An action missing its value is dropped before code supplies the passage search."""
        self.check_reply("not_met", {"action": "search"}, "gather_more", dropped=True,
                         expected_next={"action": "search", "value": "oil prices"})


if __name__ == "__main__":
    unittest.main()
