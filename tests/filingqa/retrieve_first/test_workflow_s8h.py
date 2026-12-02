"""RFH records a question's helper decision only when supplied by its caller."""

import json

from filingqa import ask, retrieve_first
from tests.seams.workflow_record import test_front_s8 as market


class HelperSettingsTests(market.MarketCase):
    def test_helper_settings_are_copied_into_the_workflow_trace(self):
        decision = {"on": True, "reason": "key", "daily_limit_usd": "7.5", "note": None}
        self.provider = retrieve_first.WorkflowProvider(
            self.answer, self.table, self.helpers, {**self.settings, "helpers": decision.copy()},
        )
        trace = self.front_response()["workflow"]
        self.assertEqual(trace["settings"].get("helpers"), decision)
        self.assertIsNot(trace["settings"]["helpers"], self.provider.settings["helpers"])
        self.provider.settings["helpers"]["daily_limit_usd"] = "100"
        self.assertEqual(trace["settings"]["helpers"]["daily_limit_usd"], "7.5")

    def test_off_decision_reaches_the_saved_record(self):
        decision = {"on": False, "reason": "daily_limit", "daily_limit_usd": "20",
                    "note": "helper steps ran in code: the daily limit of $20 was reached"}
        settings = {**self.settings, "helpers": decision.copy(),
                    "needs_model": "none", "judge_model": "none", "enough_model": "none"}
        provider = retrieve_first.WorkflowProvider(self.answer, self.table, None, settings)
        records = self.root / "records"
        result = ask.ask(market.QUESTION, market.SCOPE, "off", provider, self.path, self.ledger,
                         records, market.URL, market.TOKEN, self.settings, now=lambda: market.NOW)
        self.assertEqual(result["status"], "ok", result.get("failure"))
        saved = json.loads((records / (result["question_id"] + ".json")).read_text())
        self.assertEqual(saved["workflow"]["settings"].get("helpers"), decision)

    def test_legacy_provider_omits_helpers_from_settings(self):
        """DELIBERATE PIN. Older callers never had a helpers key in the trace."""
        settings = self.front_response()["workflow"]["settings"]
        self.assertNotIn("helpers", settings)
