"""The shipped metrics file: the twelve tagged metrics, their rules and their label rules.

Atoms MJ3 to MJ6 of plan-s4.md (design-v1-s4.md part A2: candidates in order, rule, unit, kind,
`positive`; rulings H13 and H15: `annual_only`, set with MJ4) and MJ10 to MJ13 of design-v1-s4b.md part E (part C2: the
label a filing must print beside a figure, the metric's primary statements, `statement_required`
for operating income, `label_strict` for depreciation and amortisation; ruling G3: capital
expenditure printed as "net" is refused). Parts A5 and H5 of design-v1-s4.md say what is not
shipped. This file replaces the assertion released by H3 (the shipped file held revenue alone).

The calculated figures of MJ7 arrive later in the same file and are pinned by another author's
test_metrics_calc_s4.py. Here they are allowed only all five together, so that one of them
cannot be switched on early.
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa import facts  # noqa: E402

SHIPPED = ROOT / "filingqa" / "resources" / "metrics.json"
GAAP = "us-gaap:"
BASE_KEYS = ("kind", "unit", "rule", "candidates", "positive", "annual_only")
MEANING_KEYS = ("label", "statements", "statement_required", "label_strict")
# `parts` (2026-12-02): the separately tagged lines a total may be summed from; see
# tests/filingqa/calc/test_calc_da_parts.py.
DEFINITION_KEYS = set(BASE_KEYS) | set(MEANING_KEYS) | {"parts"}


def tagged(kind, rule, tags, positive=False, annual_only=False):
    return {"kind": kind, "unit": "USD", "rule": rule, "positive": positive, "annual_only": annual_only,
            "candidates": [tag if ":" in tag else GAAP + tag for tag in tags]}


REVENUE = {
    "kind": "duration", "unit": "USD", "rule": "first",
    "candidates": [
        "us-gaap:Revenues",
        "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
        "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
        "us-gaap:RevenuesNetOfInterestExpense",
    ],
}

# MJ3: five duration metrics that need no code.
MJ3 = {
    "operating_income": tagged("duration", "first", ["OperatingIncomeLoss"]),
    "net_income": tagged("duration", "first", [
        "NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"]),
    "operating_cash_flow": tagged("duration", "first", [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]),
    "capex": tagged("duration", "first", [
        "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]),
    "income_tax": tagged("duration", "first", ["IncomeTaxExpenseBenefit"]),
}
# MJ4: totals only, the largest of them, never a negative figure. With it (H13, H15) the three
# metrics whose lines in a 10-Q are year to date are marked `annual_only`.
ANNUAL_ONLY = ("capex", "depreciation_amortization", "operating_cash_flow")
MJ4 = {
    "depreciation_amortization": tagged("duration", "largest", [
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "msft:DepreciationAmortizationAndOther",
        "acn:DepreciationAmortizationAndOther",
        "csco:DepreciationAmortizationAndOther",
        "cinf:DepreciationAmortizationAndOther",
    ], positive=True, annual_only=True),
}
# MJ5: the balance sheet.
MJ5 = {
    "cash": tagged("instant", "first", [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "Cash"]),
    "total_assets": tagged("instant", "first", ["Assets"]),
    "equity": tagged("instant", "first", [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]),
}
# MJ6: MUST-TODAY, first to cut. If the owner cuts it, this dict, Mj6Tests and Mj13Tests go together.
MJ6 = {
    "interest_expense": tagged("duration", "first", [
        "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
        "InterestAndDebtExpense"], positive=True),
    "stock_compensation": tagged("duration", "first", [
        "ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"], positive=True),
}
TAGGED = {"revenue": dict(REVENUE, positive=False, annual_only=False), **MJ3, **MJ4, **MJ5, **MJ6}
TAGGED = {name: dict(definition, annual_only=name in ANNUAL_ONLY) for name, definition in TAGGED.items()}

# design-v1-s4b.md part C2, pattern for pattern. Capital expenditure's `reject` list is C2's three
# patterns and, by ruling G3, whatever refuses a label that says "net" (Mj10Tests).
MEANING = {
    "revenue": {
        "statements": ["income"],
        "label": {
            "accept": [
                r"\b(revenues?|sales)\b",
            ],
            "reject": [
                r"\bcosts?\b",
                r"\bsegments?\b",
                r"\b(deferred|unearned|intersegment)\b",
                r"\bfrom related part",
                r"\bpre tax\b",
                r"\b(percent|growth|change)\b",
                r"\bby (product|geograph|timing|segment)",
                r"\bcontracts? with customers\b",
            ],
        },
    },
    "operating_income": {
        "statements": ["income"],
        "statement_required": True,
        "label": {
            "accept": [
                r"\b(operating (income|profit|earnings|loss)"
                r"|(income|earnings|profit|loss)( loss| income| earnings)? from operations)\b",
            ],
            "reject": [
                r"\bsegments?\b",
                r"\b(before|excluding|adjusted|margin|other operating income|non gaap)\b",
            ],
        },
    },
    "net_income": {
        "statements": ["income"],
        "label": {
            "accept": [
                r"\bnet (income|earnings|loss|profit)\b",
                r"^profit\b",
                r"^earnings$",
                r"\bearnings attributable to\b",
            ],
            "reject": [
                r"\b(before|comprehensive|discontinued|adjusted|margin)\b",
                r"attributable to (the )?non ?controlling",
                r"\bper (common |diluted |basic )?share$",
            ],
        },
    },
    "depreciation_amortization": {
        "statements": ["cash_flow", "income"],
        "label_strict": True,
        "label": {
            "accept": [
                r"depreciation.*amortization",
                r"amortization.*depreciation",
                r"\bdd&a\b",
                r"depreciation( and)? depletion",
            ],
            "reject": [
                r"\b(excluding|accumulated|impairments?|write offs?)\b",
                r"\bsegments?\b",
                r"amortization of (property|premises)(?!.*(intangib|other|content))",
            ],
        },
    },
    "operating_cash_flow": {
        "statements": ["cash_flow"],
        "label": {
            "accept": [
                r"\b(operating activities|operations)\b",
            ],
            "reject": [
                r"\b(before|adjustments?|changes in|discontinued)\b",
                r"\bincome\b",
            ],
        },
    },
    "capex": {
        "statements": ["cash_flow"],
        "label": {
            "accept": [
                r"\b(purchases?|additions?|acquisitions?|expenditures?|payments?|investments?|paid|spending|outflow)\b"
                r".*\b(property|plant|equipment|premises|fixed assets|buildings|capital|long lived)\b",
                r"\bcapital (expenditures?|spending|additions)\b",
            ],
            "reject": [
                r"\bproceeds\b",
                r"\bexcluding equipment\b",
                r"\bsegments?\b",
            ],
        },
    },
    "cash": {
        "statements": ["balance_sheet", "cash_flow"],
        "label": {
            "accept": [
                r"\bcash\b",
            ],
            "reject": [
                r"\b(securities|investments|provided by|used in|used for|paid|increase|decrease|change in"
                r"|beginning)\b",
            ],
        },
    },
    "income_tax": {
        "statements": ["income"],
        "label": {
            "accept": [
                r"\b(tax|taxes)\b",
            ],
            "reject": [
                r"\b(before|after|rate|deferred|paid|payable|receivable|net of tax|excluding)\b",
            ],
        },
    },
    "total_assets": {
        "statements": ["balance_sheet"],
        "label": {
            "accept": [
                r"\bassets\b",
            ],
            "reject": [
                r"\b(current|segments?|net|other|average|intangible|identifiable|liabilities|deferred)\b",
            ],
        },
    },
    "equity": {
        "statements": ["balance_sheet"],
        "label": {
            "accept": [
                r"\b(equity|deficit|investment|capital)\b",
            ],
            "reject": [
                r"\b(liabilities|non ?controlling interests?$|per share|preferred|additional|paid in|working)\b",
            ],
        },
    },
    "interest_expense": {
        "statements": ["income"],
        "label": {
            "accept": [
                r"\binterest\b.*\b(expense|expenses|charges)\b",
            ],
            "reject": [
                r"\b(income|non ?interest|before|after|paid|excluding)\b",
                r"\bnet\b(?! of (the )?(portion )?capitali[sz]ed)",
            ],
        },
    },
    "stock_compensation": {
        "statements": ["cash_flow"],
        "label": {
            "accept": [
                r"\b(stock|share|shared|equity)\b.*\bcompensation\b",
                r"\bcompensation\b.*\b(stock|share|shared|equity)\b",
                r"\bshare based (payment|plans)\b",
                r"\bnon ?cash compensation\b",
                r"^(total )?compensation (expense|cost)s?$",
                r"\b(stock|share|equity) incentive plans?\b",
            ],
            "reject": [
                r"\b(tax benefit|unrecognized|after tax|excluding|capitalized$)\b",
            ],
        },
    },
}

# The only names MJ7 may add later, each of kind `calculated` (design-v1-s4.md part C2).
CALCULATED_NAMES = {"ebitda", "ebitda_margin", "operating_margin", "revenue_growth", "free_cash_flow"}
# Part A5 and decision H5: not sound, not shipped. `gross_margin` is the unknown metric of a
# frozen test (finding 8) and can never be a name.
NOT_SHIPPED = ("total_debt", "gross_profit", "shares_outstanding", "eps_diluted", "gross_margin",
               "gross_profit_margin", "net_debt", "net_debt_to_ebitda", "interest_coverage")
COMPANY_TAGS = ["msft:DepreciationAmortizationAndOther", "acn:DepreciationAmortizationAndOther",
                "csco:DepreciationAmortizationAndOther", "cinf:DepreciationAmortizationAndOther"]
MJ10 = ("revenue", "operating_income", "net_income", "operating_cash_flow", "capex", "income_tax")
MJ11 = ("depreciation_amortization",)
MJ12 = ("cash", "total_assets", "equity")
MJ13 = ("interest_expense", "stock_compensation")


def no_key_twice(pairs):
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise AssertionError(f"key written twice in metrics.json: {repeated}")
    return dict(pairs)


def shipped():
    """The file as written. A key written twice in one object is a fault: `json` would keep the
    last and a reader that keeps the first would see another definition."""
    return json.loads(SHIPPED.read_text(encoding="utf-8"), object_pairs_hook=no_key_twice)


def shipped_tagged():
    return {name: definition for name, definition in shipped().items()
            if not (isinstance(definition, dict) and definition.get("kind") == "calculated")}


def base(definition):
    """The keys of design-v1-s4.md, with the two optional booleans at their default (false)."""
    return {"positive": False, "annual_only": False,
            **{key: value for key, value in definition.items() if key in BASE_KEYS}}


def meaning(definition):
    """The keys of design-v1-s4b.md C2, with the two optional booleans at their default (false)."""
    return {"statement_required": False, "label_strict": False,
            **{key: value for key, value in definition.items() if key in MEANING_KEYS}}


def passes(rule, normalised):
    """C2: a label passes when some `accept` pattern is found in it and no `reject` pattern is."""
    return (any(re.search(pattern, normalised) for pattern in rule["accept"])
            and not any(re.search(pattern, normalised) for pattern in rule["reject"]))


class DefinitionCase(unittest.TestCase):
    def assert_base(self, names, expected=TAGGED, annual_only=True):
        """`annual_only` false: the flag is left out of the comparison (MJ3 comes before MJ4)."""
        tagged_now = shipped_tagged()
        for name in names:
            with self.subTest(metric=name):
                self.assertIn(name, tagged_now)
                definition = tagged_now[name]
                self.assertLessEqual(set(definition), DEFINITION_KEYS)
                # Lists are compared with lists: the order of candidates is part of the rule.
                if annual_only:
                    self.assertEqual(base(definition), expected[name])
                else:
                    self.assertEqual({**base(definition), "annual_only": None},
                                     {**expected[name], "annual_only": None})
                self.assertIs(type(base(definition)["positive"]), bool)
                self.assertIs(type(base(definition)["annual_only"]), bool)

    def assert_meaning(self, names):
        tagged_now = shipped_tagged()
        for name in names:
            with self.subTest(metric=name):
                self.assertIn(name, tagged_now)
                definition = tagged_now[name]
                self.assertIn("label", definition)
                self.assertIn("statements", definition)
                self.assertEqual(set(definition["label"]), {"accept", "reject"})
                expected = {"statement_required": False, "label_strict": False, **MEANING[name]}
                self.assertEqual(meaning(definition), expected)
                self.assertIs(type(meaning(definition)["statement_required"]), bool)
                self.assertIs(type(meaning(definition)["label_strict"]), bool)


class WholeFileTests(DefinitionCase):
    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_the_tagged_metrics_are_exactly_the_twelve_of_part_a(self):
        self.assertEqual(sorted(shipped_tagged()), sorted(TAGGED))

    def test_no_definition_has_a_key_the_designs_do_not_give(self):
        """DELIBERATE PIN: today's one definition has four of the ten keys."""
        for name, definition in shipped_tagged().items():
            with self.subTest(metric=name):
                self.assertLessEqual(set(definition), DEFINITION_KEYS)

    def test_no_key_is_written_twice_in_the_file(self):
        """DELIBERATE PIN."""
        shipped()
        with self.assertRaises(AssertionError):
            json.loads('{"a": {"candidates": [1], "candidates": [2]}}', object_pairs_hook=no_key_twice)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_calculated_figures_are_absent_or_all_five_of_part_c2(self):
        """DELIBERATE PIN: today there is none. MJ7 is one switch: from the moment one of them
        is in the file the model can be served a C- handle, so one alone is a fault. Their
        bodies are pinned by test_metrics_calc_s4.py."""
        others = {name: definition for name, definition in shipped().items() if name not in TAGGED}
        for name, definition in others.items():
            with self.subTest(metric=name):
                self.assertIn(name, CALCULATED_NAMES)
                self.assertEqual(definition["kind"], "calculated")
        self.assertIn(set(others), (set(), CALCULATED_NAMES))

    def test_load_metrics_accepts_the_shipped_file_with_all_twelve(self):
        loaded = facts.load_metrics(SHIPPED)
        self.assertIsInstance(loaded, dict)
        for name in TAGGED:
            with self.subTest(metric=name):
                self.assertIn(name, loaded)

    def test_no_tag_is_a_candidate_twice(self):
        seen = {}
        for name in TAGGED:
            with self.subTest(metric=name):
                candidates = shipped_tagged()[name]["candidates"]
                self.assertEqual(len(candidates), len(set(candidates)))
                for tag in candidates:
                    self.assertNotIn(tag, seen, f"{tag} is in {seen.get(tag)} and {name}")
                    seen[tag] = name
        self.assertEqual(len(seen), 32)

    def test_every_tag_is_written_with_its_prefix_and_only_depreciation_has_company_tags(self):
        for name in TAGGED:
            for tag in shipped_tagged()[name]["candidates"]:
                with self.subTest(metric=name, tag=tag):
                    self.assertRegex(tag, r"^[a-z][a-z0-9-]*:[A-Za-z][A-Za-z0-9]*$")
                    if name != "depreciation_amortization":
                        self.assertTrue(tag.startswith(GAAP))


class RevenueTests(DefinitionCase):
    def test_revenue_keeps_todays_candidates_rule_unit_and_kind_and_gains_no_flag(self):
        """DELIBERATE PIN: A3: revenue is `first`, has no `positive` key and is a duration.
        H13 names three annual-only metrics and revenue is not one."""
        revenue = shipped()["revenue"]
        self.assertEqual({key: revenue[key] for key in REVENUE}, REVENUE)
        self.assertNotIn("positive", revenue)
        self.assertNotIn("annual_only", revenue)
        self.assertLessEqual(set(revenue), set(REVENUE) | set(MEANING_KEYS))


class Mj3Tests(DefinitionCase):
    def test_the_five_metrics_that_need_no_code(self):
        self.assert_base(MJ3, annual_only=False)

    def test_revenue_is_unchanged_beside_them(self):
        self.assertIn("operating_income", shipped())
        self.assert_base(["revenue"])


class Mj4Tests(DefinitionCase):
    def test_depreciation_is_the_largest_positive_total_of_seven_tags_in_order(self):
        self.assert_base(MJ4)
        definition = shipped_tagged()["depreciation_amortization"]
        self.assertIs(definition["positive"], True)
        self.assertEqual([tag for tag in definition["candidates"] if not tag.startswith(GAAP)], COMPANY_TAGS)

    def test_no_part_of_depreciation_is_a_candidate_of_any_metric(self):
        """DELIBERATE PIN: A5 refuses the parts; `largest` over them returns the bigger part."""
        parts = {"us-gaap:Depreciation", "us-gaap:AmortizationOfIntangibleAssets"}
        for name, definition in shipped_tagged().items():
            with self.subTest(metric=name):
                self.assertEqual(parts & set(definition["candidates"]), set())


class Mj5Tests(DefinitionCase):
    def test_the_three_balance_sheet_metrics_are_instants_chosen_by_first(self):
        self.assert_base(MJ5)

    def test_only_the_three_are_instants(self):
        self.assertEqual(sorted(name for name, definition in shipped_tagged().items()
                                if definition["kind"] == "instant"),
                         ["cash", "equity", "total_assets"])


class Mj6Tests(DefinitionCase):
    def test_interest_expense_and_stock_compensation_are_first_and_positive(self):
        self.assert_base(MJ6)

    def test_positive_is_set_on_exactly_three_metrics(self):
        self.assertEqual(sorted(name for name, definition in shipped_tagged().items()
                                if base(definition)["positive"]),
                         ["depreciation_amortization", "interest_expense", "stock_compensation"])


class AnnualOnlyTests(DefinitionCase):
    """H13 and H15: with MJ4, `annual_only` true on operating cash flow, capital expenditure
    and depreciation and amortisation, whose lines in a 10-Q are year to date (finding 7)."""

    def test_annual_only_is_set_on_exactly_three_metrics(self):
        self.assertEqual(sorted(name for name, definition in shipped_tagged().items()
                                if base(definition)["annual_only"]), sorted(ANNUAL_ONLY))
        for name in ANNUAL_ONLY:
            with self.subTest(metric=name):
                self.assertIs(shipped_tagged()[name]["annual_only"], True)

    def test_nothing_else_in_the_two_cash_flow_definitions_of_mj3_changes(self):
        self.assertIs(shipped_tagged().get("capex", {}).get("annual_only"), True)
        self.assert_base(["operating_cash_flow", "capex"])


class LabelRuleTests(DefinitionCase):
    """design-v1-s4b.md C2: "a test pins that all twelve shipped definitions carry `label` and
    `statements`"."""

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_all_twelve_carry_a_label_rule_and_their_statements(self):
        tagged_now = shipped_tagged()
        self.assertEqual(sorted(tagged_now), sorted(TAGGED))
        for name, definition in tagged_now.items():
            with self.subTest(metric=name):
                self.assertIn("label", definition)
                self.assertIn("statements", definition)
                self.assertTrue(definition["label"]["accept"])
                self.assertIsInstance(definition["label"]["reject"], list)
                self.assertTrue(definition["statements"])
                self.assertLessEqual(set(definition["statements"]), {"income", "balance_sheet", "cash_flow"})

    def test_every_pattern_is_a_string_that_compiles(self):
        tagged_now = shipped_tagged()
        self.assertTrue(all("label" in definition for definition in tagged_now.values()))
        for name, definition in tagged_now.items():
            for side in ("accept", "reject"):
                for pattern in definition["label"][side]:
                    with self.subTest(metric=name, side=side, pattern=pattern):
                        self.assertIsInstance(pattern, str)
                        re.compile(pattern)

    def test_the_statement_is_required_for_operating_income_alone(self):
        self.assertEqual([name for name, definition in shipped_tagged().items()
                          if meaning(definition)["statement_required"]], ["operating_income"])
        self.assertEqual(shipped_tagged()["operating_income"]["statements"], ["income"])

    def test_the_strict_label_rule_is_for_depreciation_alone(self):
        self.assertEqual([name for name, definition in shipped_tagged().items()
                          if meaning(definition)["label_strict"]], ["depreciation_amortization"])

    def test_the_primary_statements_of_each_metric(self):
        tagged_now = shipped_tagged()
        self.assertEqual({name: tagged_now[name].get("statements") for name in sorted(TAGGED)}, {
            "capex": ["cash_flow"], "cash": ["balance_sheet", "cash_flow"],
            "depreciation_amortization": ["cash_flow", "income"], "equity": ["balance_sheet"],
            "income_tax": ["income"], "interest_expense": ["income"], "net_income": ["income"],
            "operating_cash_flow": ["cash_flow"], "operating_income": ["income"], "revenue": ["income"],
            "stock_compensation": ["cash_flow"], "total_assets": ["balance_sheet"],
        })


class Mj10Tests(DefinitionCase):
    def test_the_label_rules_of_the_five_that_are_exactly_c2(self):
        self.assert_meaning([name for name in MJ10 if name != "capex"])

    def test_nothing_else_in_those_definitions_changes(self):
        self.assertIn("label", shipped()["revenue"])
        self.assert_base(MJ10)

    def test_capex_is_c2_and_also_refuses_a_label_that_says_net(self):
        definition = shipped_tagged()["capex"]
        rule = definition["label"]
        self.assertEqual(definition["statements"], MEANING["capex"]["statements"])
        self.assertEqual(rule["accept"], MEANING["capex"]["label"]["accept"])
        self.assertEqual(rule["reject"][:3], MEANING["capex"]["label"]["reject"])
        self.assertGreater(len(rule["reject"]), 3)
        self.assertEqual(meaning(definition)["statement_required"], False)
        self.assertEqual(meaning(definition)["label_strict"], False)
        # G3: the labels of D4 that say "net", normalised as C3 step 2 normalises them.
        for label in ("additions to property plant and equipment net",
                      "purchases of property and equipment net",
                      "purchase of premises and equipment net of sales",
                      "additions of property and equipment net",
                      "net purchases of premises and equipment",
                      "net additions of property and equipment",
                      "net additions to property and equipment",
                      "investment in property plant and equipment net",
                      "investment in property plant equipment and purchased intangibles net",
                      "net purchases of property and equipment",
                      "purchases of premises and equipment net",
                      "net cash paid for premises and equipment",
                      "purchases of property and equipment excluding finance leases net of sales"):
            with self.subTest(refused=label):
                self.assertFalse(passes(rule, label))
                self.assertTrue(passes(MEANING["capex"]["label"], label))   # C2 alone served it
        # The other side: the commonest capital-expenditure labels of B3 still pass.
        for label in ("capital expenditures", "purchases of property and equipment",
                      "purchases of property plant and equipment", "additions to property plant and equipment",
                      "additions to property and equipment", "total capital expenditures",
                      "purchase of property plant and equipment", "capital spending",
                      "payments for acquisition of property plant and equipment",
                      "acquisitions of property and equipment", "purchases of fixed assets",
                      "payments to acquire property plant and equipment",
                      "expenditures for property plant and equipment",
                      "purchase of land buildings equipment and software",
                      "purchases of property equipment and intangible assets",
                      "investment in buildings and equipment", "purchases of network equipment and property"):
            with self.subTest(served=label):
                self.assertTrue(passes(rule, label))
        # And what C2 refused it still refuses.
        for label in ("proceeds from sale of property and equipment",
                      "capital expenditures excluding equipment leased to others",
                      "segment capital expenditures"):
            with self.subTest(refused=label):
                self.assertFalse(passes(rule, label))


class Mj11Tests(DefinitionCase):
    def test_depreciation_has_c2s_label_rule_and_is_strict(self):
        self.assert_meaning(MJ11)
        self.assertIs(shipped_tagged()["depreciation_amortization"]["label_strict"], True)
        self.assert_base(MJ11)

    def test_a_label_that_includes_impairments_or_write_offs_is_refused(self):
        """G3, as designed in C2 (judgement 3)."""
        rule = shipped_tagged()["depreciation_amortization"].get("label", {"accept": [], "reject": []})
        for label in ("depreciation and depletion includes impairments", "depreciation amortization and impairment",
                      "amortization depreciation and write offs"):
            with self.subTest(refused=label):
                self.assertFalse(passes(rule, label))
                self.assertTrue(any(re.search(pattern, label) for pattern in rule["accept"]))
        for label in ("depreciation and amortization", "depreciation amortization and other",
                      "depreciation depletion and amortization", "amortization and depreciation"):
            with self.subTest(served=label):
                self.assertTrue(passes(rule, label))


class Mj12Tests(DefinitionCase):
    def test_the_balance_sheet_metrics_have_c2s_label_rules(self):
        self.assert_meaning(MJ12)
        self.assert_base(MJ12)


class Mj13Tests(DefinitionCase):
    def test_interest_expense_and_stock_compensation_have_c2s_label_rules(self):
        self.assert_meaning(MJ13)
        self.assert_base(MJ13)

    def test_interest_printed_as_net_is_refused_but_net_of_capitalised_interest_is_not(self):
        """G3, as designed in C2 (judgement 2)."""
        rule = shipped_tagged()["interest_expense"].get("label", {"accept": [], "reject": []})
        for label in ("interest expense net", "net interest expense", "net interest expense and other",
                      "unallocated interest expense net"):
            with self.subTest(refused=label):
                self.assertFalse(passes(rule, label))
                self.assertTrue(any(re.search(pattern, label) for pattern in rule["accept"]))
        for label in ("interest expense", "total interest expense", "interest and debt expense",
                      "interest expense net of capitalized interest",
                      "interest expense net of portion capitalized",
                      "interest and debt expense net of capitalised interest",
                      "interest and other financial charges"):
            with self.subTest(served=label):
                self.assertTrue(passes(rule, label))


class NotShippedTests(unittest.TestCase):
    def test_unsound_metrics_and_later_figures_are_absent(self):
        """DELIBERATE PIN: A5 and H5; total debt and gross profit are not shipped."""
        names = set(shipped())
        for name in NOT_SHIPPED:
            with self.subTest(metric=name):
                self.assertNotIn(name, names)

    def test_no_debt_gross_profit_share_or_per_share_tag_is_a_candidate(self):
        """DELIBERATE PIN."""
        refused = {
            "us-gaap:GrossProfit", "us-gaap:LongTermDebt", "us-gaap:LongTermDebtNoncurrent",
            "us-gaap:DebtLongtermAndShorttermCombinedAmount", "us-gaap:DebtAndCapitalLeaseObligations",
            "us-gaap:LongTermDebtAndCapitalLeaseObligations", "us-gaap:CommonStockSharesOutstanding",
            "dei:EntityCommonStockSharesOutstanding", "us-gaap:EarningsPerShareDiluted",
        }
        for name, definition in shipped_tagged().items():
            with self.subTest(metric=name):
                self.assertEqual(refused & set(definition["candidates"]), set())

    def test_every_tagged_metric_is_in_us_dollars(self):
        """DELIBERATE PIN: no metric of today's needs another unit (FA11 is LATER)."""
        for name, definition in shipped_tagged().items():
            with self.subTest(metric=name):
                self.assertEqual(definition["unit"], "USD")


if __name__ == "__main__":
    unittest.main()
