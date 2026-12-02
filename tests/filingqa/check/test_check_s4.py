"""S4, group M2: filingqa/check.py (atom CK6), the second check by code of design part C2.

A kept claim that cites a C- handle is rejected with `calculation_mismatch` when the served
item does not recompute to its own value, or its handle is not the digest of the item. The
reason comes after `interval_outside_served` and before `literal_number`. A reply with no C-
reference is checked exactly as before.

The served items are written out here as get_facts serves them (C2), with the handle worked
out in this file from the stated digest, so no test needs calc.py to build its evidence.
"""
import copy
import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa import check as check_module  # noqa: E402
from filingqa import receipt  # noqa: E402
from filingqa.check import check  # noqa: E402

FACT = "F-0123456789abcdef"
TEXT = "S-0001045810-26-000021/12@100-200"
BASE_EVIDENCE = {
    FACT: {
        "kind": "evidence", "handle": FACT, "ticker": "NVDA", "metric": "revenue", "span": "year",
        "period_start": "2025-01-27", "period_end": "2026-01-25", "unit": "USD",
        "value": "215938000000", "tag": "us-gaap:Revenues", "rule": "first",
        "accession": "0001045810-26-000021", "filed": "2026-02-25", "restated_in": [],
    },
    TEXT: {
        "kind": "evidence", "handle": TEXT, "text": "served text", "ticker": "NVDA",
        "accession": "0001045810-26-000021", "form": "10-K", "filed": "2026-02-25",
        "passage_id": "P-0123456789abcdef",
    },
}
RESULT_KEYS = {"schema_ok", "sections", "rejected", "not_found", "outcome"}


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def own_calc_id(item):
    body = {key: value for key, value in item.items() if key not in ("handle", "kind", "filed")}
    return "C-" + hashlib.sha256(canon(body)).hexdigest()[:16]


def sealed(item):
    """The item with the handle its own content gives it."""
    item = copy.deepcopy(item)
    item["handle"] = own_calc_id(item)
    return item


def used(role, metric, number, value):
    return {"role": role, "metric": metric, "handle": f"F-{number:016x}", "value": value}


def calculation(metric, unit, rule, places, value, inputs, *, ticker="MCD", period=("2025-01-01", "2025-12-31"),
                accession="0000063908-26-000035", filed="2026-02-24"):
    return sealed({
        "kind": "evidence", "handle": "", "ticker": ticker, "metric": metric, "span": "year",
        "period_start": period[0], "period_end": period[1], "unit": unit, "value": value,
        "rule": rule, "version": 1, "places": places, "accession": accession, "filed": filed,
        "inputs": inputs,
    })


def five_figures():
    """One served item for each calculated figure of today, with the numbers of design part F."""
    nvidia = dict(ticker="NVDA", period=("2025-01-27", "2026-01-25"), accession="0001045810-26-000021",
                  filed="2026-02-25")
    return {
        "ebitda": calculation("ebitda", "USD", "sum", None, "14592000000", [
            used("plus", "operating_income", 1, "12393000000"),
            used("plus", "depreciation_amortization", 2, "2199000000")]),
        "free_cash_flow": calculation("free_cash_flow", "USD", "sum", None, "66987000000", [
            used("plus", "operating_cash_flow", 3, "182935000000"),
            used("minus", "capex", 4, "115948000000")],
            ticker="MSFT", period=("2025-07-01", "2026-06-30"), accession="0001193125-26-323660",
            filed="2026-07-29"),
        "ebitda_margin": calculation("ebitda_margin", "ratio", "ratio", 4, "0.5428", [
            used("plus", "operating_income", 1, "12393000000"),
            used("plus", "depreciation_amortization", 2, "2199000000"),
            used("over", "revenue", 5, "26885000000")]),
        "operating_margin": calculation("operating_margin", "ratio", "ratio", 4, "0.6038", [
            used("plus", "operating_income", 6, "130387000000"),
            used("over", "revenue", 7, "215938000000")], **nvidia),
        "revenue_growth": calculation("revenue_growth", "ratio", "growth", 4, "0.6547", [
            used("current", "revenue", 7, "215938000000"),
            used("prior", "revenue", 8, "130497000000")], **nvidia),
    }


def evidence_with(*items):
    evidence = copy.deepcopy(BASE_EVIDENCE)
    for item in items:
        evidence[item["handle"]] = item
    return evidence


def claim(*parts):
    return {"type": "claim", "parts": list(parts)}


def reply_with(*blocks):
    return {"sections": [{"kind": "figures", "blocks": list(blocks)}], "not_found": []}


def changed(item, reseal=True, **fields):
    """A served item with some fields changed; resealed, its handle is again its own digest."""
    item = dict(copy.deepcopy(item), **fields)
    return sealed(item) if reseal else item


def with_input(item, index, **fields):
    item = copy.deepcopy(item)
    item["inputs"][index].update(fields)
    return sealed(item)


class CheckS4TestCase(unittest.TestCase):
    def assert_kept(self, block, evidence):
        reply = reply_with(block)
        self.assertEqual(check(reply, evidence), {
            "schema_ok": True, "sections": reply["sections"], "rejected": [], "not_found": [],
            "outcome": "answered",
        })

    def assert_rejected(self, block, evidence, reason, **details):
        self.assertEqual(check(reply_with(block), evidence), {
            "schema_ok": True,
            "sections": [],
            "rejected": [{"section": 0, "block": 0, "reason": reason, "parts": block["parts"], **details}],
            "not_found": [],
            "outcome": "not_found",
        })

    def assert_mismatch(self, item):
        """The item is served under its handle, cited alone, and the claim is rejected."""
        block = claim({"text": "The computed figure is "}, {"ref": item["handle"]}, {"text": "."})
        self.assert_rejected(block, evidence_with(item), "calculation_mismatch")


class FixtureTests(CheckS4TestCase):
    def test_the_items_of_this_file_recompute_with_calc_itself(self):
        """A guard on this file's fixtures, not a test of CK6: the handles and values written here
        are what calc.py gives. It turns green with CA1, before any change to check.py."""
        from filingqa import calc

        for name, item in five_figures().items():
            with self.subTest(metric=name):
                self.assertEqual(calc.calc_id(item), item["handle"])
                self.assertEqual(calc.recompute(item), item["value"])


class OneFunctionTests(CheckS4TestCase):
    """C2: the arithmetic that admits a figure is `calc.recompute`, the function that made it."""

    def patched(self, **options):
        from filingqa import calc

        patches = [mock.patch.object(calc, "recompute", **options)]
        if hasattr(check_module, "recompute"):         # a name imported into check.py
            patches.append(mock.patch.object(check_module, "recompute", **options))
        return patches

    def run_with(self, patches, reply, evidence):
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return check(reply, evidence)

    def test_a_none_from_calc_recompute_rejects_a_figure_that_is_otherwise_right(self):
        item = five_figures()["ebitda"]
        result = self.run_with(self.patched(return_value=None), reply_with(claim({"ref": item["handle"]})),
                               evidence_with(item))
        self.assertEqual([entry["reason"] for entry in result["rejected"]], ["calculation_mismatch"])

    def test_the_value_calc_recompute_gives_is_the_one_compared(self):
        # With recompute made to answer 1, an item valued 1 under its own digest is kept and the
        # true figure is not: check holds no arithmetic of its own.
        figures = five_figures()
        one = changed(figures["ebitda"], value="1")
        patches = self.patched(return_value="1")
        result = self.run_with(patches, reply_with(claim({"ref": one["handle"]}),
                                                   claim({"ref": figures["ebitda"]["handle"]})),
                               evidence_with(one, figures["ebitda"]))
        self.assertEqual([(entry["block"], entry["reason"]) for entry in result["rejected"]],
                         [(1, "calculation_mismatch")])

    def test_recompute_is_given_the_cited_item_and_only_cited_items(self):
        figures = five_figures()
        seen = []

        def spy(item):
            seen.append(item["handle"])
            return item["value"]

        self.run_with(self.patched(side_effect=spy),
                      reply_with(claim({"ref": figures["ebitda"]["handle"]}, {"ref": FACT}),
                                 claim({"ref": figures["revenue_growth"]["handle"]})),
                      evidence_with(*figures.values()))
        self.assertEqual(set(seen), {figures["ebitda"]["handle"], figures["revenue_growth"]["handle"]})


class AcceptedTests(CheckS4TestCase):
    def test_a_cited_figure_that_recomputes_is_kept_for_each_of_the_five(self):
        """DELIBERATE PIN: a served C- handle is accepted today too (design finding 5)."""
        for name, item in five_figures().items():
            with self.subTest(metric=name):
                self.assert_kept(claim({"text": "The computed figure is "}, {"ref": item["handle"]},
                                       {"text": "."}), evidence_with(item))
                self.assert_kept(claim({"ref": item["handle"]}), evidence_with(item))

    def test_computed_reported_and_quoted_evidence_may_share_a_claim(self):
        """DELIBERATE PIN."""
        figures = five_figures()
        evidence = evidence_with(*figures.values())
        self.assert_kept(claim({"text": "Revenue "}, {"ref": FACT}, {"text": ", margin "},
                               {"ref": figures["operating_margin"]["handle"]}, {"text": ", growth "},
                               {"ref": figures["revenue_growth"]["handle"]}, {"text": "; see "},
                               {"ref": TEXT, "start": 120, "end": 160}), evidence)

    def test_the_value_is_compared_as_a_decimal_not_as_text(self):
        """DELIBERATE PIN: the same number written with trailing zeros is the same value."""
        figures = five_figures()
        for name, value in (("ebitda", "14592000000.00"), ("ebitda_margin", "0.54280"),
                            ("revenue_growth", "0.654700"), ("free_cash_flow", "66987000000.0")):
            with self.subTest(metric=name):
                item = changed(figures[name], value=value)
                self.assert_kept(claim({"ref": item["handle"]}), evidence_with(item))

    def test_the_filing_date_is_not_part_of_the_handle(self):
        """DELIBERATE PIN: `filed` is left out of the digest, so changing it alone breaks nothing."""
        item = changed(five_figures()["ebitda"], reseal=False, filed="2027-01-01")
        self.assert_kept(claim({"ref": item["handle"]}), evidence_with(item))

    def test_a_negative_sum_and_a_negative_ratio_recompute_like_any_other(self):
        """DELIBERATE PIN."""
        loss = calculation("ebitda", "USD", "sum", None, "-8871000000", [
            used("plus", "operating_income", 1, "-10707000000"),
            used("plus", "depreciation_amortization", 2, "1836000000")], ticker="BA")
        decline = calculation("revenue_growth", "ratio", "growth", 4, "-0.2000", [
            used("current", "revenue", 3, "80"), used("prior", "revenue", 4, "100")])
        tie = calculation("operating_margin", "ratio", "ratio", 4, "0.1234", [
            used("plus", "operating_income", 5, "12345"), used("over", "revenue", 6, "100000")])
        flat = calculation("revenue_growth", "ratio", "growth", 4, "0.0000", [
            used("current", "revenue", 3, "100"), used("prior", "revenue", 4, "100")])
        nothing = calculation("ebitda", "USD", "sum", None, "0", [
            used("plus", "operating_income", 1, "-500"), used("plus", "depreciation_amortization", 2, "500")])
        for item in (loss, decline, tie, flat, nothing):
            with self.subTest(metric=item["metric"], value=item["value"]):
                self.assert_kept(claim({"ref": item["handle"]}), evidence_with(item))


class ValueMismatchTests(CheckS4TestCase):
    """The handle is the item's own digest in every case here: only the arithmetic is wrong."""

    def test_a_value_that_is_not_the_recomputed_one_is_rejected(self):
        figures = five_figures()
        cases = [
            ("ebitda", "14592000001"), ("ebitda", "14591999999"), ("ebitda", "-14592000000"),
            ("ebitda", "12393000000"), ("ebitda", "10194000000"), ("ebitda", "14592000000.01"),
            ("free_cash_flow", "298883000000"), ("free_cash_flow", "-66987000000"),
            ("free_cash_flow", "66987000001"),
            ("ebitda_margin", "0.5427"), ("ebitda_margin", "0.5429"), ("ebitda_margin", "0.54276"),
            ("ebitda_margin", "0.542756183745583"), ("ebitda_margin", "54.28"), ("ebitda_margin", "0.4610"),
            ("operating_margin", "0.6039"), ("operating_margin", "0.6037"), ("operating_margin", "1.6561"),
            ("operating_margin", "0.60381"),
            ("revenue_growth", "1.6547"), ("revenue_growth", "0.6548"), ("revenue_growth", "0.6546"),
            ("revenue_growth", "-0.6547"), ("revenue_growth", "0.3957"), ("revenue_growth", "0.65474"),
        ]
        for name, value in cases:
            with self.subTest(metric=name, value=value):
                self.assert_mismatch(changed(figures[name], value=value))

    def test_a_tie_rounded_the_wrong_way_is_rejected(self):
        for top, right, wrong in (("12345", "0.1234", "0.1235"), ("12355", "0.1236", "0.1235"),
                                  ("-12345", "-0.1234", "-0.1235")):
            with self.subTest(top=top):
                inputs = [used("plus", "operating_income", 5, top), used("over", "revenue", 6, "100000")]
                good = calculation("operating_margin", "ratio", "ratio", 4, right, inputs)
                bad = calculation("operating_margin", "ratio", "ratio", 4, wrong, inputs)
                self.assert_kept(claim({"ref": good["handle"]}), evidence_with(good))
                self.assert_mismatch(bad)

    def test_a_changed_input_no_longer_gives_the_value(self):
        figures = five_figures()
        cases = [
            ("ebitda", 0, {"value": "12393000001"}), ("ebitda", 1, {"value": "457000000"}),
            ("ebitda", 1, {"role": "minus"}),
            ("free_cash_flow", 1, {"role": "plus"}), ("free_cash_flow", 1, {"value": "115948000001"}),
            ("ebitda_margin", 2, {"value": "25920000000"}), ("ebitda_margin", 1, {"role": "minus"}),
            ("ebitda_margin", 1, {"role": "over"}),
            ("operating_margin", 0, {"value": "81453000000"}),
            ("revenue_growth", 1, {"value": "60922000000"}), ("revenue_growth", 0, {"value": "130497000000"}),
        ]
        for name, index, fields in cases:
            with self.subTest(metric=name, input=index, fields=fields):
                self.assert_mismatch(with_input(figures[name], index, **fields))

    def test_swapped_growth_roles_no_longer_give_the_value(self):
        item = copy.deepcopy(five_figures()["revenue_growth"])
        item["inputs"][0]["role"], item["inputs"][1]["role"] = "prior", "current"
        self.assert_mismatch(sealed(item))

    def test_a_dropped_input_no_longer_gives_the_value(self):
        figures = five_figures()
        for name in ("ebitda", "free_cash_flow"):
            for index in (0, 1):
                with self.subTest(metric=name, dropped=index):
                    item = copy.deepcopy(figures[name])
                    del item["inputs"][index]
                    self.assert_mismatch(sealed(item))
        margin = copy.deepcopy(figures["ebitda_margin"])
        del margin["inputs"][1]                      # the margin without D&A is another number
        self.assert_mismatch(sealed(margin))

    def test_another_rule_or_rounding_no_longer_gives_the_value(self):
        figures = five_figures()
        self.assert_mismatch(changed(figures["ebitda_margin"], places=2))
        self.assert_mismatch(changed(figures["ebitda_margin"], places=5))
        self.assert_mismatch(changed(figures["operating_margin"], places=3))
        self.assert_mismatch(changed(figures["revenue_growth"], places=1))
        # 0.6547 to two places is 0.65: the same item is right again once its value says so.
        right = changed(figures["revenue_growth"], places=2, value="0.65")
        self.assert_kept(claim({"ref": right["handle"]}), evidence_with(right))

    def test_a_zero_or_negative_denominator_has_no_value_to_cite(self):
        # calc.recompute gives None for these, whatever value the item claims.
        for bottom in ("0", "-26885000000"):
            # -0.4610 and -1.4610 are what plain division by the negative denominator would give.
            for value in ("0", "0.0000", "0.5428", "-0.5428", "1", "-0.4610", "0.4610", "-1.4610", "-1.0000"):
                with self.subTest(bottom=bottom, value=value):
                    self.assert_mismatch(calculation("operating_margin", "ratio", "ratio", 4, value, [
                        used("plus", "operating_income", 1, "12393000000"),
                        used("over", "revenue", 5, bottom)]))
                    self.assert_mismatch(calculation("revenue_growth", "ratio", "growth", 4, value, [
                        used("current", "revenue", 1, "12393000000"),
                        used("prior", "revenue", 5, bottom)]))


class MalformedItemTests(CheckS4TestCase):
    """H12: an item recompute cannot read has no value; the claim citing it is rejected as
    `calculation_mismatch` and check does not raise."""

    def test_a_malformed_item_rejects_the_claim_that_cites_it(self):
        base = five_figures()
        cases = {}
        no_inputs = copy.deepcopy(base["ebitda"])
        del no_inputs["inputs"]
        cases["no inputs key"] = sealed(no_inputs)
        cases["inputs null"] = changed(base["ebitda"], inputs=None)
        cases["unknown rule"] = changed(base["ebitda"], rule="product")
        cases["a tagged rule"] = changed(base["ebitda"], rule="first")
        no_rule = copy.deepcopy(base["ebitda"])
        del no_rule["rule"]
        cases["no rule key"] = sealed(no_rule)
        no_over = copy.deepcopy(base["operating_margin"])
        del no_over["inputs"][1]
        cases["ratio with no over input"] = sealed(no_over)
        no_prior = copy.deepcopy(base["revenue_growth"])
        del no_prior["inputs"][1]
        cases["growth with no prior input"] = sealed(no_prior)
        cases["ratio with no inputs"] = changed(base["ebitda_margin"], inputs=[])
        for name, item in cases.items():
            with self.subTest(case=name):
                self.assert_mismatch(item)
                # A sound figure in the same reply is still kept.
                good = base["free_cash_flow"]
                reply = reply_with(claim({"ref": good["handle"]}), claim({"ref": item["handle"]}))
                result = check(reply, evidence_with(good, item))
                self.assertEqual((result["outcome"], [entry["reason"] for entry in result["rejected"]]),
                                 ("partial", ["calculation_mismatch"]))


class LenientArithmeticTests(CheckS4TestCase):
    """Items a forgiving recomputation would admit. Each carries the handle of its own content,
    and the value that forgiving arithmetic would arrive at."""

    def test_a_ratio_without_its_denominator_and_growth_without_its_prior_year(self):
        base = five_figures()
        margin = copy.deepcopy(base["operating_margin"])
        del margin["inputs"][1]
        # A missing denominator read as one gives the numerator; read as zero it gives nothing.
        for value in ("130387000000", "130387000000.0000", "0", "0.0000", "0.6038", "1.0000"):
            with self.subTest(rule="ratio", value=value):
                self.assert_mismatch(changed(margin, value=value))
        growth = copy.deepcopy(base["revenue_growth"])
        del growth["inputs"][1]
        for value in ("215937999999.0000", "215938000000", "0.0000", "-1.0000", "0.6547"):
            with self.subTest(rule="growth", value=value):
                self.assert_mismatch(changed(growth, value=value))
        no_current = copy.deepcopy(base["revenue_growth"])
        del no_current["inputs"][0]
        self.assert_mismatch(changed(no_current, value="-1.0000"))

    def test_an_input_with_no_value_is_not_read_as_zero(self):
        base = five_figures()
        for bad in ("absent", None, "", "n/a", "2,199,000,000"):
            with self.subTest(input_value=bad):
                item = copy.deepcopy(base["ebitda"])
                if bad == "absent":
                    del item["inputs"][1]["value"]
                else:
                    item["inputs"][1]["value"] = bad
                # Operating income alone is what a sum that skips the bad addend gives.
                self.assert_mismatch(changed(item, value="12393000000"))
                self.assert_mismatch(changed(item, value="14592000000"))

    def test_places_are_not_assumed(self):
        # H12: `places` is required for a ratio and for growth. The usual four-place value is
        # not admitted for an item that states none.
        base = five_figures()
        for name in ("ebitda_margin", "operating_margin", "revenue_growth"):
            for places in (None, "4"):
                with self.subTest(metric=name, places=places):
                    self.assert_mismatch(changed(base[name], places=places))
            with self.subTest(metric=name, places="absent"):
                item = copy.deepcopy(base[name])
                del item["places"]
                self.assert_mismatch(sealed(item))

    def test_a_sum_with_no_inputs_has_no_value(self):
        # H13.
        for value in ("0", "14592000000"):
            with self.subTest(value=value):
                self.assert_mismatch(changed(five_figures()["ebitda"], inputs=[], value=value))

    def test_the_item_s_own_value_must_be_a_decimal_in_text(self):
        base = five_figures()
        for value in ("n/a", "", None, "14,592,000,000", "about 14592000000"):
            with self.subTest(value=value):
                self.assert_mismatch(changed(base["ebitda"], value=value))
        item = copy.deepcopy(base["ebitda"])
        del item["value"]
        self.assert_mismatch(sealed(item))

    def test_values_are_compared_exactly_not_as_binary_floats(self):
        base = five_figures()
        for name, value in (("ebitda", "14592000000.0000001"), ("ebitda", "14592000000.000000000000000001"),
                            ("ebitda_margin", "0.54280000000000000001"),
                            ("free_cash_flow", "66987000000.00000001")):
            with self.subTest(metric=name, value=value):
                self.assertEqual(float(value), float(base[name]["value"]))
                self.assert_mismatch(changed(base[name], value=value))

    def test_the_inputs_inside_the_item_are_the_ones_used(self):
        # C2: recomputed from the item alone. A reported figure served beside it under the same
        # handle as one of its inputs, with another value, changes nothing either way.
        base = five_figures()
        right = base["ebitda"]
        wrong = with_input(right, 1, value="457000000")              # the part, value still 14,592
        handle = right["inputs"][1]["handle"]

        def served_fact(value):
            return dict(BASE_EVIDENCE[FACT], handle=handle, metric="depreciation_amortization",
                        ticker="MCD", value=value, tag="us-gaap:DepreciationAndAmortization")

        evidence = evidence_with(wrong, served_fact("2199000000"))
        self.assert_rejected(claim({"ref": wrong["handle"]}, {"ref": handle}), evidence, "calculation_mismatch")
        evidence = evidence_with(right, served_fact("457000000"))
        self.assert_kept(claim({"ref": right["handle"]}, {"ref": handle}), evidence)


class HandleMismatchTests(CheckS4TestCase):
    """The arithmetic is right in every case here: the handle is not the item's digest."""

    def test_places_and_the_order_of_the_inputs_are_part_of_the_digest(self):
        # Neither changes the arithmetic of a sum; both change the item.
        base = five_figures()["ebitda"]
        for places in (0, 2, 4):
            with self.subTest(places=places):
                self.assert_mismatch(changed(base, reseal=False, places=places))
        swapped = copy.deepcopy(base)
        swapped["inputs"].reverse()
        self.assert_mismatch(swapped)
        doubled = copy.deepcopy(base)
        doubled["inputs"].append({"role": "plus", "metric": "capex", "handle": "F-" + "9" * 16, "value": "0"})
        self.assert_mismatch(doubled)
        # Each is a consistent item once its handle is its own digest again.
        for item in (swapped, doubled):
            self.assert_kept(claim({"ref": sealed(item)["handle"]}), evidence_with(sealed(item)))

    def test_an_item_changed_after_it_was_given_its_handle_is_rejected(self):
        figures = five_figures()
        changes = [
            {"ticker": "YUM"}, {"metric": "free_cash_flow"}, {"span": "quarter"},
            {"period_start": "2024-01-01"}, {"period_end": "2024-12-31"}, {"unit": "ratio"},
            {"version": 2}, {"accession": "0000063908-25-000012"},
        ]
        for fields in changes:
            with self.subTest(fields=fields):
                item = changed(figures["ebitda"], reseal=False, **fields)
                self.assert_mismatch(item)

    def test_an_input_handle_or_metric_changed_under_the_same_handle_is_rejected(self):
        for key, value in (("handle", "F-ffffffffffffffff"), ("metric", "net_income")):
            with self.subTest(key=key):
                item = copy.deepcopy(five_figures()["ebitda"])
                item["inputs"][0][key] = value
                self.assert_mismatch(item)

    def test_offsetting_input_changes_keep_the_value_but_not_the_handle(self):
        item = copy.deepcopy(five_figures()["ebitda"])
        item["inputs"][0]["value"] = "12394000000"
        item["inputs"][1]["value"] = "2198000000"
        self.assert_mismatch(item)
        # Sealed again it is a consistent item in its own right.
        self.assert_kept(claim({"ref": sealed(item)["handle"]}), evidence_with(sealed(item)))

    def test_a_right_item_under_a_handle_that_is_not_its_digest_is_rejected(self):
        for name, item in five_figures().items():
            last = "0" if item["handle"][-1] != "0" else "1"
            for handle in ("C-0000000000000000", item["handle"][:-1] + last):
                with self.subTest(metric=name, handle=handle):
                    self.assert_mismatch(dict(item, handle=handle))


class ReasonOrderTests(CheckS4TestCase):
    """CK6: after `interval_outside_served`, before `literal_number`."""

    def setUp(self):
        self.good = five_figures()["ebitda"]
        self.bad = changed(five_figures()["ebitda_margin"], value="0.9999")
        self.evidence = evidence_with(self.good, self.bad)

    def test_an_unknown_reference_comes_first(self):
        """DELIBERATE PIN."""
        self.assert_rejected(claim({"ref": self.bad["handle"]}, {"ref": "F-ffffffffffffffff"}),
                             self.evidence, "unknown_reference")
        self.assert_rejected(claim({"ref": "C-ffffffffffffffff"}, {"ref": self.bad["handle"]}),
                             self.evidence, "unknown_reference")

    def test_an_interval_outside_the_served_one_comes_first(self):
        """DELIBERATE PIN."""
        for start, end in ((99, 150), (100, 201), (150, 150)):
            with self.subTest(start=start, end=end):
                self.assert_rejected(claim({"ref": self.bad["handle"]}, {"ref": TEXT, "start": start, "end": end}),
                                     self.evidence, "interval_outside_served")
                self.assert_rejected(claim({"ref": TEXT, "start": start, "end": end}, {"ref": self.bad["handle"]}),
                                     self.evidence, "interval_outside_served")

    def test_a_mismatch_comes_before_a_literal_number_and_a_literal_quote(self):
        for text in ("It was 14 billion ", "It was fourteen ", 'They call it "EBITDA" ', "About 54 percent “so” "):
            with self.subTest(text=text):
                self.assert_rejected(claim({"text": text}, {"ref": self.bad["handle"]}), self.evidence,
                                     "calculation_mismatch")
                self.assert_rejected(claim({"ref": self.bad["handle"]}, {"text": text}), self.evidence,
                                     "calculation_mismatch")

    def test_a_figure_that_recomputes_does_not_excuse_a_typed_number_or_a_quotation(self):
        """DELIBERATE PIN."""
        self.assert_rejected(claim({"text": "EBITDA was 14.6 billion: "}, {"ref": self.good["handle"]}),
                             self.evidence, "literal_number", matched=["14.6 billion"])
        self.assert_rejected(claim({"text": "A margin of fifty percent, "}, {"ref": self.good["handle"]}),
                             self.evidence, "literal_number", matched=["fifty percent"])
        self.assert_rejected(claim({"text": 'The "computed" figure '}, {"ref": self.good["handle"]}),
                             self.evidence, "literal_quote", quote='"')

    def test_a_claim_with_no_reference_is_still_no_reference(self):
        """DELIBERATE PIN."""
        self.assert_rejected(claim({"text": "EBITDA rose."}), self.evidence, "no_reference")


class WholeClaimTests(CheckS4TestCase):
    def setUp(self):
        figures = five_figures()
        self.good = figures["ebitda"]
        self.other = figures["free_cash_flow"]
        self.bad = changed(figures["ebitda_margin"], value="0.9999")
        self.evidence = evidence_with(self.good, self.other, self.bad)

    def test_one_figure_that_does_not_recompute_rejects_its_whole_claim(self):
        for parts in (
            [{"ref": self.good["handle"]}, {"text": " and "}, {"ref": self.bad["handle"]}],
            [{"ref": self.bad["handle"]}, {"text": " and "}, {"ref": self.good["handle"]}],
            [{"ref": FACT}, {"text": " gives "}, {"ref": self.bad["handle"]}],
            [{"ref": TEXT, "start": 100, "end": 200}, {"ref": self.bad["handle"]}, {"ref": self.other["handle"]}],
        ):
            with self.subTest(parts=parts):
                self.assert_rejected(claim(*parts), self.evidence, "calculation_mismatch")

    def test_a_bad_figure_between_two_good_ones_rejects_the_claim(self):
        for parts in (
            [{"ref": self.good["handle"]}, {"ref": self.bad["handle"]}, {"ref": self.other["handle"]}],
            [{"ref": self.good["handle"]}, {"text": ", "}, {"ref": self.other["handle"]}, {"text": ", "},
             {"ref": self.bad["handle"]}, {"text": ", "}, {"ref": self.good["handle"]}, {"ref": FACT}],
        ):
            with self.subTest(parts=len(parts)):
                self.assert_rejected(claim(*parts), self.evidence, "calculation_mismatch")
        self.assert_kept(claim({"ref": self.good["handle"]}, {"ref": self.other["handle"]},
                               {"ref": self.good["handle"]}), self.evidence)

    def test_a_rejected_figure_leaves_the_not_found_entries_as_they_were(self):
        not_found = [{"reason": "metric not available", "subject": "JPM"},
                     {"reason": "period not covered", "subject": "MCD"}]
        wrong = claim({"ref": self.bad["handle"]})
        reply = {"sections": [{"kind": "figures", "blocks": [wrong]}], "not_found": copy.deepcopy(not_found)}
        self.assertEqual(check(reply, self.evidence), {
            "schema_ok": True, "sections": [],
            "rejected": [{"section": 0, "block": 0, "reason": "calculation_mismatch", "parts": wrong["parts"]}],
            "not_found": not_found, "outcome": "not_found",
        })
        reply["sections"][0]["blocks"].insert(0, claim({"ref": self.good["handle"]}))
        result = check(reply, self.evidence)
        self.assertEqual((result["not_found"], result["outcome"], len(result["rejected"])),
                         (not_found, "partial", 1))

    def test_the_neighbours_of_a_rejected_claim_are_kept(self):
        first = claim({"text": "EBITDA: "}, {"ref": self.good["handle"]})
        wrong = claim({"text": "Margin: "}, {"ref": self.bad["handle"]})
        last = claim({"text": "Free cash flow: "}, {"ref": self.other["handle"]})
        reply = {"sections": [{"kind": "summary", "blocks": [first]},
                              {"kind": "figures", "blocks": [last, wrong]},
                              {"kind": "comparison", "blocks": [wrong]}],
                 "not_found": []}
        self.assertEqual(check(reply, self.evidence), {
            "schema_ok": True,
            "sections": [{"kind": "summary", "blocks": [first]}, {"kind": "figures", "blocks": [last]}],
            "rejected": [
                {"section": 1, "block": 1, "reason": "calculation_mismatch", "parts": wrong["parts"]},
                {"section": 2, "block": 0, "reason": "calculation_mismatch", "parts": wrong["parts"]},
            ],
            "not_found": [],
            "outcome": "partial",
        })

    def test_an_item_that_does_not_recompute_harms_no_claim_that_does_not_cite_it(self):
        """DELIBERATE PIN: only cited C- items are recomputed."""
        reply = reply_with(claim({"ref": FACT}), claim({"ref": self.good["handle"]}),
                           claim({"ref": TEXT}))
        result = check(reply, self.evidence)
        self.assertEqual((result["sections"], result["rejected"], result["outcome"]),
                         (reply["sections"], [], "answered"))

    def test_check_changes_neither_the_reply_nor_the_evidence(self):
        reply = reply_with(claim({"ref": self.good["handle"]}), claim({"ref": self.bad["handle"]}))
        reply_before, evidence_before = copy.deepcopy(reply), copy.deepcopy(self.evidence)
        result = check(reply, self.evidence)
        self.assertEqual(result["rejected"][0]["reason"], "calculation_mismatch")
        self.assertEqual((reply, self.evidence), (reply_before, evidence_before))


class NotServedTests(CheckS4TestCase):
    """Rule 2: nothing is cited that was not served. A C- handle is like any other."""

    def test_a_c_handle_that_was_not_served_is_an_unknown_reference(self):
        """DELIBERATE PIN."""
        figures = five_figures()
        served = figures["ebitda"]
        absent = figures["ebitda_margin"]
        evidence = evidence_with(served)
        for handle in (absent["handle"], "C-0000000000000000", "C-", served["handle"][:-1],
                       served["handle"] + "0", served["handle"].upper(), "c-" + served["handle"][2:],
                       served["inputs"][0]["handle"]):
            with self.subTest(handle=handle):
                self.assert_rejected(claim({"ref": handle}), evidence, "unknown_reference")
        self.assert_rejected(claim({"ref": served["handle"]}), copy.deepcopy(BASE_EVIDENCE), "unknown_reference")

    def test_a_model_cannot_serve_itself_a_figure_through_the_receipt(self):
        """DELIBERATE PIN: a C- item counts only from a tool output matched to the ledger; one the
        ledger did not record, or whose bytes were altered, is not evidence, and citing it is an
        unknown reference."""
        item = five_figures()["ebitda"]
        forged = changed(item, value="99999999999")

        def output(call_id, items):
            return canon({"v": 1, "call_id": call_id, "tool": "get_facts", "items": items, "left_out": None})

        def response(*outputs):
            return {"output": [{"type": "mcp_call", "status": "completed", "error": None,
                                "output": raw.decode("utf-8")} for raw in outputs]}

        good = output("call-1", [item])
        entries = [{"call_id": "call-1", "disposition": "served",
                    "payload_sha256": hashlib.sha256(good).hexdigest()}]

        evidence = receipt.served_evidence(response(good), entries)
        self.assertEqual(evidence, {item["handle"]: item})
        self.assert_kept(claim({"ref": item["handle"]}), evidence)

        # The same call id, other bytes: the model's own figure under the server's call.
        evidence = receipt.served_evidence(response(output("call-1", [forged])), entries)
        self.assertEqual(evidence, {})
        self.assert_rejected(claim({"ref": forged["handle"]}), evidence, "unknown_reference")
        # A call the ledger never served.
        evidence = receipt.served_evidence(response(good, output("call-2", [forged])), entries)
        self.assertEqual(set(evidence), {item["handle"]})
        self.assert_rejected(claim({"ref": forged["handle"]}), evidence, "unknown_reference")

    def test_an_input_s_handle_inside_a_served_figure_is_not_itself_served(self):
        """DELIBERATE PIN: the inputs sit inside the item; their F- handles are citable only when
        the fact itself was served."""
        item = five_figures()["ebitda"]
        self.assert_rejected(claim({"ref": item["inputs"][1]["handle"]}), evidence_with(item),
                             "unknown_reference")


class UnchangedTests(CheckS4TestCase):
    """Replies with no C- reference are checked exactly as today; the reply format is not widened."""

    def test_the_result_keys_and_the_rejected_entry_keys_are_unchanged(self):
        bad = changed(five_figures()["ebitda"], value="1")
        result = check(reply_with(claim({"ref": bad["handle"]})), evidence_with(bad))
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertEqual(set(result["rejected"][0]), {"section", "block", "reason", "parts"})
        self.assertEqual(result["rejected"][0]["reason"], "calculation_mismatch")

    def test_a_reply_without_a_c_reference_gives_the_same_result_whatever_is_served(self):
        """DELIBERATE PIN."""
        bad = changed(five_figures()["ebitda"], value="1")
        reply = {
            "sections": [
                {"kind": "summary", "blocks": [claim({"text": "See "}, {"ref": FACT}, {"text": "."}),
                                               claim({"text": "Uncited."}),
                                               claim({"ref": TEXT, "start": 100, "end": 200})]},
                {"kind": "figures", "blocks": [claim({"text": "It was 5 "}, {"ref": FACT}),
                                               claim({"ref": "F-ffffffffffffffff"})]},
            ],
            "not_found": [{"reason": "metric not available", "subject": "JPM"}],
        }
        plain = check(copy.deepcopy(reply), copy.deepcopy(BASE_EVIDENCE))
        self.assertEqual(check(copy.deepcopy(reply), evidence_with(bad, *five_figures().values())), plain)
        self.assertEqual(plain["outcome"], "partial")
        self.assertEqual([entry["reason"] for entry in plain["rejected"]],
                         ["no_reference", "literal_number", "unknown_reference"])

    def test_a_reported_figure_is_not_recomputed(self):
        """DELIBERATE PIN: an F- item has no inputs and is kept as before."""
        self.assert_kept(claim({"ref": FACT}), copy.deepcopy(BASE_EVIDENCE))

    def test_a_c_reference_is_a_bare_ref_and_cannot_carry_an_interval(self):
        """DELIBERATE PIN: the reply schema is unchanged; only a text handle may be narrowed."""
        item = five_figures()["ebitda"]
        reply = reply_with(claim({"ref": item["handle"], "start": 0, "end": 1}))
        self.assertEqual(check(reply, evidence_with(item)), {
            "schema_ok": False, "sections": [], "rejected": [], "not_found": [], "outcome": None})

    def test_a_refusal_served_by_the_tool_is_not_something_to_cite(self):
        """DELIBERATE PIN: F1, question 5. `inputs missing` arrives as a status item beside the
        evidence in a matched tool output. It has no handle and is no evidence; the reply says
        `metric not available`, and the outcome is partial."""
        figure = five_figures()["ebitda"]
        refusal = {"kind": "status", "status": "inputs missing: operating_income", "ticker": "JPM",
                   "metric": "ebitda", "span": "year", "period_end": "2025-12-31"}
        raw = canon({"v": 1, "call_id": "call-1", "tool": "get_facts", "items": [refusal, figure],
                     "left_out": None})
        evidence = receipt.served_evidence(
            {"output": [{"type": "mcp_call", "status": "completed", "error": None, "output": raw.decode()}]},
            [{"call_id": "call-1", "disposition": "served", "payload_sha256": hashlib.sha256(raw).hexdigest()}])
        self.assertEqual(evidence, {figure["handle"]: figure})
        reply = {"sections": [{"kind": "figures", "blocks": [
                     claim({"text": "McDonald's, computed by us: "}, {"ref": figure["handle"]}),
                     claim({"ref": refusal["status"]}),
                     claim({"ref": "inputs missing: operating_income"}, {"ref": figure["handle"]})]}],
                 "not_found": [{"reason": "metric not available", "subject": "JPM"}]}
        result = check(reply, evidence)
        self.assertEqual((result["schema_ok"], result["outcome"], result["not_found"]),
                         (True, "partial", reply["not_found"]))
        self.assertEqual([(entry["block"], entry["reason"]) for entry in result["rejected"]],
                         [(1, "unknown_reference"), (2, "unknown_reference")])
        self.assertEqual(result["sections"], [{"kind": "figures", "blocks": [reply["sections"][0]["blocks"][0]]}])


if __name__ == "__main__":
    unittest.main()
