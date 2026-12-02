"""CKH annotates checked claims without changing the provider reply or its disposition."""
import copy
import unittest

from filingqa import canonical
from filingqa.check import check
from tests.filingqa.check.test_check import EVIDENCE, FACT, TEXT, claim, reply_with


def spelling(scope, *also_known):
    return {"scope": scope, "known": sorted(set(also_known).union(*scope.values()))}


def finding(word, expected, ticker):
    return {"kind": "name_spelling", "word": word, "expected": expected, "ticker": ticker}


class ClaimSpellingTests(unittest.TestCase):
    def assert_checked(self, reply, vocabulary, annotations, evidence=EVIDENCE):
        original = copy.deepcopy(reply)
        expected = copy.deepcopy(check(reply, evidence))
        for section, block, findings in annotations:
            expected["sections"][section]["blocks"][block]["findings"] = findings
        actual = check(reply, evidence, spelling=vocabulary)
        self.assertEqual(actual, expected)
        self.assertEqual(reply, original, "findings belong to the checked copy")

    def test_first_spelling_per_claim_keeps_case_order_and_all_parts(self):
        first = claim({"text": "(Huntingdon/Banccshares)"}, {"ref": FACT},
                      {"text": " BANCCSHARES, Bancshres; HUNTINGDON."})
        reply = reply_with(first)
        reply["sections"].append({"kind": "discussion", "blocks": [
            claim({"ref": TEXT}, {"text": "banccshares"})]})
        self.assert_checked(reply, spelling({"HBAN": ["bancshares", "huntington"]}), [
            (0, 0, [finding("Huntingdon", "huntington", "HBAN"), finding("Banccshares", "bancshares", "HBAN"),
                    finding("Bancshres", "bancshares", "HBAN")]),
            (1, 0, [finding("banccshares", "bancshares", "HBAN")]),
        ])

    def test_distance_and_length_boundaries(self):
        # The third deletion and the swap plus a substitution each cost three edits.
        words = "Evsource Evource Golmdan Golmden Prudenxiaz Prudenxiyz Regin Reginn Sachss"
        reply = reply_with(claim({"text": words}, {"ref": FACT}))
        self.assert_checked(reply, spelling({"ES": ["eversource"], "GS": ["goldman", "sachs"],
                                            "PRU": ["prudential"], "RF": ["region"]}), [
            (0, 0, [finding("Evsource", "eversource", "ES"), finding("Golmdan", "goldman", "GS"),
                    finding("Prudenxiaz", "prudential", "PRU"), finding("Reginn", "region", "RF")]),
        ])

    def test_closest_word_then_alphabetical_ticker(self):
        reply = reply_with(claim({"text": "Huntingdon and Bancshare."}, {"ref": FACT}))
        candidates = {"ZZZ": ["bancshares", "huntington"], "AAA": ["bancsharex", "huntinton"]}
        self.assert_checked(reply, spelling(candidates), [
            (0, 0, [finding("Huntingdon", "huntington", "ZZZ"), finding("Bancshare", "bancsharex", "AAA")]),
        ])

    def test_equal_distance_uses_alphabetically_first_expected_word(self):
        # Each alternative is one edit away. Try both orders under the same ticker.
        for observed, first, other in (
            ("Weston", "westin", "westson"),
            ("Carleton", "carleston", "carlton"),
            ("Barton", "barston", "bartow"),
        ):
            reply = reply_with(claim({"text": observed}, {"ref": FACT}))
            for words in ([other, first], [first, other]):
                with self.subTest(observed=observed, words=words):
                    self.assert_checked(reply, spelling({"AAA": words}), [
                        (0, 0, [finding(observed, first, "AAA")]),
                    ])

    def test_known_words_correct_names_and_out_of_scope_near_misses(self):
        reply = reply_with(claim({"text": "REGIONS Bancorp REGIONAL and HUNTINGTON, with Goldmann."},
                                 {"ref": FACT}))
        self.assert_checked(reply, spelling({"HBAN": ["bancorps", "huntington", "regional"]},
                                            "bancorp", "goldman", "regions"), [])

    def test_reference_text_is_never_scanned(self):
        evidence = {**EVIDENCE, TEXT: {**EVIDENCE[TEXT], "text": "Huntingdon"}}
        reply = reply_with(claim({"ref": TEXT}), claim({"text": "Banccshares "}, {"ref": TEXT}))
        self.assert_checked(reply, spelling({"HBAN": ["bancshares", "huntington"]}), [
            (0, 1, [finding("Banccshares", "bancshares", "HBAN")]),
        ], evidence)

    def test_existing_rejections_and_unmet_needs_survive(self):
        reply = reply_with(claim({"text": "Banccshares"}), claim({"text": "Banccshares 123456"}, {"ref": FACT}),
                           claim({"text": "Banccshares"}, {"ref": FACT}))
        reply["not_found"] = [{"reason": "period not covered", "subject": "HBAN"}]
        self.assert_checked(reply, spelling({"HBAN": ["bancshares"]}), [
            (0, 0, [finding("Banccshares", "bancshares", "HBAN")]),
        ])

    def test_none_preserves_the_two_argument_result_bytes(self):
        kept = reply_with(claim({"text": "Banccshares"}, {"ref": FACT}))
        rejected = reply_with(claim({"text": "Banccshares"}))
        empty = {"schema_ok": True, "sections": [], "rejected": [], "not_found": [], "outcome": "not_found"}
        cases = [
            (None, {**empty, "schema_ok": False, "outcome": None}),
            (kept, {**empty, "sections": kept["sections"], "outcome": "answered"}),
            (rejected, {**empty, "rejected": [{"section": 0, "block": 0, "reason": "no_reference",
                                                "parts": [{"text": "Banccshares"}]}]}),
        ]
        for reply, expected in cases:
            with self.subTest(reply=reply):
                baseline = canonical(expected)
                self.assertEqual(canonical(check(reply, EVIDENCE)), baseline)
                self.assertEqual(canonical(check(reply, EVIDENCE, spelling=None)), baseline)
