"""AN2 covers anyOf reply matching and schema rejection before transport."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from filingqa import anthropic_client


WORKFLOW = Path(__file__).resolve().parents[3] / "filingqa/resources/workflow.json"
UNSUPPORTED = {
    "oneOf": [{"type": "string"}],
    "allOf": [{"type": "string"}],
    "not": {"type": "null"},
    "$ref": "#",
    "$defs": {"label": {"type": "string"}},
    "prefixItems": [{"type": "string"}],
    "if": {"type": "string"},
    "then": {"type": "string"},
    "else": {"type": "string"},
}


def enough_schema():
    rubrics = json.loads(WORKFLOW.read_text(encoding="utf-8"))["rubrics"]
    rubric = rubrics["enough-2"] if "enough-2" in rubrics else rubrics["enough-1"]
    schema = rubric["schema"]
    row = schema["properties"]["needs"]["items"]
    # Older workflows keep the action schema in the conditional branch.
    if "else" in row:
        action = row.pop("else")["properties"]["next"]
        row["properties"]["next"] = {"anyOf": [{"type": "null"}, action]}
    row.pop("if", None)
    row.pop("then", None)
    return schema


def messages_reply(value):
    return 200, json.dumps({
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": json.dumps(value)}],
    }).encode("utf-8")


class AnyOfTests(unittest.TestCase):
    def test_enough_string_next_fails_shape(self):
        # Today _matches_shape returns True here because it ignores anyOf.
        reply = {"needs": [{"id": "n1", "state": "not_met", "next": "search"}],
                 "verdict": "gather_more"}
        self.assertFalse(anthropic_client._matches_shape(reply, enough_schema()))

    def test_enough_accepts_each_branch(self):
        """DELIBERATE PIN. Both valid next shapes match the proposed enough schema today."""
        for suggestion in (None, {"action": "give_up", "value": None}):
            with self.subTest(suggestion=suggestion):
                reply = {"needs": [{"id": "n1", "state": "not_met", "next": suggestion}],
                         "verdict": "gather_more"}
                self.assertTrue(anthropic_client._matches_shape(reply, enough_schema()))

    def test_overlapping_branches_and_sibling_constraints(self):
        """DELIBERATE PIN. Matching both branches is allowed and sibling constraints still apply."""
        schema = {"enum": [2], "anyOf": [{"type": "integer"}, {"type": "number"}]}
        self.assertTrue(anthropic_client._matches_shape(2, schema))
        self.assertFalse(anthropic_client._matches_shape(3, schema))

    def test_anyof_checks_values_in_each_branch(self):
        schema = {"anyOf": [{"enum": ["first", "second"]}, {"const": 3}]}
        for value, matches in (("second", True), (3, True), ("third", False), (4, False)):
            self.assertEqual(anthropic_client._matches_shape(value, schema), matches, value)

    def test_action_object_must_match_its_branch(self):
        schema = enough_schema()
        for bad in ({"action": "search"}, {"action": "typo", "value": "oil prices"},
                    {"action": "give_up", "value": None, "extra": 1}):
            reply = {"needs": [{"id": "n1", "state": "partly", "next": bad}],
                     "verdict": "gather_more"}
            self.assertFalse(anthropic_client._matches_shape(reply, schema), bad)

    def test_client_scores_only_matching_enough_replies(self):
        schema = enough_schema()
        for suggestion, status in ((None, "ok"), ({"action": "give_up", "value": None}, "ok"),
                                   ("search", "unscored")):
            reply = {"needs": [{"id": "n1", "state": "not_met", "next": suggestion}],
                     "verdict": "gather_more"}
            transport = Mock(return_value=messages_reply(reply))
            result = anthropic_client.call("model", "system", "question", schema,
                                           api_key="made-up-an2-key", transport=transport)
            transport.assert_called_once()
            self.assertEqual(result["status"], status, suggestion)
            self.assertEqual(result["value"], reply if status == "ok" else None)


class SchemaPreflightTests(unittest.TestCase):
    def test_unsupported_keywords_stop_before_transport(self):
        requests_sent = []
        for keyword, operand in UNSUPPORTED.items():
            unsupported = {keyword: operand}
            # Even an unused optional property in a later branch must be checked.
            nested = {"type": "object", "properties": {"rows": {"type": "array", "items": {
                "anyOf": [{"type": "null"}, unsupported],
            }}}}
            for location, schema in (("root", unsupported), ("nested", nested),
                                     ("additionalProperties", {"additionalProperties": unsupported})):
                transport = Mock(return_value=(400, b""))
                try:
                    result = anthropic_client.call("model", "system", "question", schema,
                                                   api_key="made-up-an2-key", transport=transport)
                except (ValueError, NotImplementedError):
                    pass  # Local validation may reject the argument directly.
                else:
                    self.assertIn(result["status"], ("failed", "unscored"), (location, keyword))
                    self.assertIsNone(result["value"])
                if transport.called:
                    requests_sent.append((location, keyword))
        self.assertEqual(requests_sent, [])

    def test_keyword_spellings_are_valid_property_names(self):
        """DELIBERATE PIN. A property name is reply data even when it spells a schema keyword."""
        schema = {"type": "object", "properties": {key: {"type": "string"} for key in UNSUPPORTED},
                  "required": list(UNSUPPORTED), "additionalProperties": False}
        value = dict.fromkeys(UNSUPPORTED, "label")
        transport = Mock(return_value=messages_reply(value))
        result = anthropic_client.call("model", "system", "question", schema,
                                       api_key="made-up-an2-key", transport=transport)
        transport.assert_called_once()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["value"], value)


if __name__ == "__main__":
    unittest.main()
