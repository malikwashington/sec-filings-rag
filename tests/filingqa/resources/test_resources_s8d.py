"""WJ3 covers the shipped workflow schemas and the enough step's reply handling."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from filingqa import model_steps


WORKFLOW = Path(__file__).resolve().parents[3] / "filingqa/resources/workflow.json"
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
        self.assertEqual(set(rubrics()), {"needs-1", "judge-1", "enough-2"})


class EnoughReplyTests(unittest.TestCase):
    def check_reply(self, state, suggestion, verdict, *, dropped):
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
        self.assertEqual(result["needs"], [{"id": "n1", "state": state, "next": None}])
        self.assertEqual(result["dropped"], expected_dropped)

    def test_met_drops_valid_search(self):
        """DELIBERATE PIN. A met row is readable and its otherwise valid action is dropped."""
        self.check_reply("met", {"action": "search", "value": "oil prices"}, "enough", dropped=True)

    def test_not_met_keeps_null(self):
        """DELIBERATE PIN. A not_met row with null next is retained without a drop."""
        self.check_reply("not_met", None, "gather_more", dropped=False)

    def test_malformed_action_drops_only_the_suggestion(self):
        """DELIBERATE PIN. An action missing value is dropped while its need is scored."""
        self.check_reply("not_met", {"action": "search"}, "gather_more", dropped=True)


if __name__ == "__main__":
    unittest.main()
