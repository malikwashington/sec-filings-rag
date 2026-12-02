"""AKH carries the resolved company vocabulary through a real ask and record write."""
import json
from unittest import mock
from uuid import UUID

from filingqa import canonical, check, companies
from filingqa.ledger import Ledger
from tests.filingqa.ask import test_ask_s6 as s6
from tests.filingqa.ask import test_ask_wb2 as wb
from tests.filingqa.companies.test_companies_s8 import BANK, entry


class AskSpellingTests(s6.AskCase):
    def setUp(self):
        super().setUp()
        self.table = companies.Table(
            companies=(entry(1, "HBAN", "Huntington Bancshares", ["huntington bancshares"], *BANK),
                       entry(2, "GS", "Goldman Sachs", ["goldman sachs"], *BANK)),
            aliases={"names": {}, "sectors": {}, "common_words": [], "ticker_words": []},
            stored=frozenset({"HBAN", "GS"}), sha256="f" * 64,
        )

    def answer(self, text, *, question="Compare Huntington Bancshares.", scope=wb.SCOPE, **settings):
        serve = self.citing_provider(s6.SERVER).response

        def respond(request):
            response = serve(request)
            message = response["output"][-1]["content"][0]
            reply = json.loads(message["text"])
            reply["sections"][0]["blocks"][0]["parts"][0]["text"] = text
            message["text"] = json.dumps(reply)
            return response

        result = self.run_ask(wb.CountingProvider(response=respond), question=question, scope=scope,
                              settings={**wb.SETTINGS, **settings})
        self.assert_state(result, "ok", "answered", None)
        self.assertEqual(result["rejected"], [])
        return result

    def observe_names(self, replacement):
        if hasattr(companies, "spelling_names"):
            return self.patched(companies, "spelling_names", replacement)
        return mock.patch.object(companies, "spelling_names", replacement, create=True)

    def test_typo_reaches_only_the_persisted_claim(self):
        text = "Banccshares and Goldmann reported "
        result = self.answer(text, companies=self.table)
        expected = [{"kind": "name_spelling", "word": "Banccshares",
                     "expected": "bancshares", "ticker": "HBAN"}]
        block = result["sections"][0]["blocks"][0]
        self.assertEqual(block.get("findings"), expected)
        self.assertEqual(block["parts"][0], {"text": text})
        self.assertIn("rendered", block["parts"][1])
        self.assertNotIn("findings", result)
        self.assertNotIn("findings", result["reply"]["sections"][0]["blocks"][0])
        self.assertEqual((self.records / f"{result['question_id']}.json").read_bytes(), canonical(result))

    def test_forwards_helper_result_for_each_resolution(self):
        # An independent vocabulary distinguishes forwarding the helper's result from
        # rebuilding one in ask. The local provider still serves a real receipt.
        vocabulary = {"scope": {"GS": ["goldman"]}, "known": ["goldman"]}
        market = wb.Scope((), wb.SCOPE.forms)
        cases = [
            ("loop", "Compare Huntington Bancshares.", wb.SCOPE, None),
            ("workflow", "What changed?", market, None),
            ("workflow", "Compare Goldman.", market, ValueError("unavailable")),
        ]
        for index, (mode, question, scope, error) in enumerate(cases):
            with self.subTest(mode=mode, question=question):
                self.ledger = Ledger(self.root / f"case-{index}.sqlite")
                resolution = (companies.resolve(self.table, question) if error is None
                              else {"v": 1, "error": "the question could not be resolved"})
                names = mock.Mock(spec=lambda table, resolution: None, return_value=vocabulary)
                with (self.patched(companies, "resolve", mock.Mock(wraps=companies.resolve, side_effect=error)),
                      self.observe_names(names),
                      self.patched(check, "check", mock.Mock(wraps=check.check)) as checked):
                    result = self.answer("The filing says ", companies=self.table, question=question,
                                         scope=scope, ask_mode=mode)
                names.assert_called_once_with(self.table, resolution)
                checked.assert_called_once()
                args, kwargs = checked.call_args
                supplied = args[2] if len(args) > 2 else kwargs.get("spelling")
                self.assertEqual(supplied, vocabulary)
                self.assertEqual(result["resolution"], resolution)

    def test_without_a_table_spelling_is_disabled(self):
        """DELIBERATE PIN. Both missing and null settings keep even a typo unannotated."""
        for label, settings in (("absent", {}), ("null", {"companies": None})):
            with self.subTest(label=label):
                self.ledger = Ledger(self.root / f"{label}.sqlite")
                with (self.observe_names(mock.Mock()) as names,
                      self.patched(check, "check", mock.Mock(wraps=check.check)) as checked):
                    result = self.answer("Banccshares reported ", **settings)
                names.assert_not_called()
                checked.assert_called_once()
                args, kwargs = checked.call_args
                self.assertIsNone(args[2] if len(args) > 2 else kwargs.get("spelling"))
                self.assertNotIn("findings", result["sections"][0]["blocks"][0])

    def test_clean_record_matches_disabled_check_byte_for_byte(self):
        """DELIBERATE PIN. Replaying identical receipts and identifiers gives identical files."""
        original = check.check

        def disabled(reply, evidence, spelling=None, *, company_count=None):
            return original(reply, evidence, company_count=company_count)

        def written():
            result = self.answer("Huntington Bancshares reported ", companies=self.table)
            self.assertNotIn("findings", result["sections"][0]["blocks"][0])
            return (self.records / f"{result['question_id']}.json").read_bytes()

        with (mock.patch.object(wb.ask_module.secrets, "token_hex", side_effect=lambda n: "ab" * n),
              mock.patch.object(wb.ledger_module, "uuid4", return_value=UUID(int=1))):
            with self.patched(check, "check", disabled):
                baseline = written()
            self.ledger = Ledger(self.root / "replay.sqlite")
            self.assertEqual(written(), baseline)
