import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from filingqa.units import Measure, Unit, read_units  # noqa: E402
from tests.support.s1 import CUSTOM, ISO4217, XBRLI, UNIT_DECLARATIONS, make_extraction  # noqa: E402

USD = Measure(ISO4217, "USD")
SHARES = Measure(XBRLI, "shares")


class ReadUnitsTests(unittest.TestCase):
    def test_declarations_aliases_divided_arbitrary_and_custom_measure(self):
        _, page = make_extraction()
        self.assertEqual(read_units(page), {
            "usd": Unit((USD,), (), False),
            "same_usd": Unit((USD,), (), False),
            "U_MS_USD": Unit((USD,), (), False),
            "USD_per_share": Unit((USD,), (SHARES,), False),
            "customUSD": Unit((Measure(CUSTOM, "USD"),), (), False),
        })

    def test_two_prefixes_for_one_namespace_resolve_to_the_same_measure(self):
        units = read_units(make_extraction()[1])
        self.assertEqual(units["usd"].numerator, units["same_usd"].numerator)
        self.assertEqual(units["usd"].numerator, (USD,))

    def test_measures_are_sorted_and_repeats_are_kept(self):
        page = b'''<html xmlns:xbrli="http://www.xbrl.org/2003/instance"
 xmlns:iso="http://www.xbrl.org/2003/iso4217" xmlns:z="urn:z" xmlns:x="urn:x"><ix:header>
<xbrli:unit id="mixed"><xbrli:divide><xbrli:unitNumerator>
<xbrli:measure>z:Beta</xbrli:measure><xbrli:measure>iso:USD</xbrli:measure>
<xbrli:measure>z:Alpha</xbrli:measure><xbrli:measure>iso:USD</xbrli:measure>
</xbrli:unitNumerator><xbrli:unitDenominator>
<xbrli:measure>x:Zed</xbrli:measure><xbrli:measure>x:Alpha</xbrli:measure>
</xbrli:unitDenominator></xbrli:divide></xbrli:unit></ix:header></html>'''
        self.assertEqual(read_units(page), {"mixed": Unit(
            (USD, USD, Measure("urn:z", "Alpha"), Measure("urn:z", "Beta")),
            (Measure("urn:x", "Alpha"), Measure("urn:x", "Zed")), False,
        )})

    def test_prefixes_are_resolved_in_the_scope_of_the_measure(self):
        page = b'''<html xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:p="urn:outer"><ix:header>
<xbrli:unit id="outer"><xbrli:measure>p:Thing</xbrli:measure></xbrli:unit>
<xbrli:unit id="inner" xmlns:p="urn:inner"><xbrli:measure>p:Thing</xbrli:measure></xbrli:unit>
</ix:header></html>'''
        self.assertEqual(read_units(page), {
            "outer": Unit((Measure("urn:outer", "Thing"),), (), False),
            "inner": Unit((Measure("urn:inner", "Thing"),), (), False),
        })

    def test_no_declarations_and_a_missing_declaration(self):
        _, page = make_extraction(declarations="", unit_id="not_declared")
        self.assertEqual(read_units(page), {})
        # A figure that names a unit the page never declares does not create one.
        _, page = make_extraction(unit_id="not_declared")
        self.assertIn(b'unitRef="not_declared"', page)
        units = read_units(page)
        self.assertNotIn("not_declared", units)
        self.assertEqual(set(units), {"usd", "same_usd", "U_MS_USD", "USD_per_share", "customUSD"})

    def test_conflicting_declarations_are_marked_and_are_not_usd(self):
        declarations = UNIT_DECLARATIONS + '''
<xbrli:unit id="clash"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="clash"><xbrli:measure>custom:USD</xbrli:measure></xbrli:unit>
'''
        units = read_units(make_extraction(declarations=declarations)[1])
        self.assertTrue(units["clash"].conflict)
        self.assertFalse(units["clash"].is_usd())

    def test_identical_duplicate_declarations_do_not_conflict(self):
        declarations = UNIT_DECLARATIONS + '''
<xbrli:unit id="duplicate"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<xbrli:unit id="duplicate"><xbrli:measure>currency:USD</xbrli:measure></xbrli:unit>
'''
        self.assertEqual(read_units(make_extraction(declarations=declarations)[1])["duplicate"],
                         Unit((USD,), (), False))


class UnitBehaviourTests(unittest.TestCase):
    def test_label_joins_numerators_and_marks_the_denominator(self):
        cases = [
            (Unit((USD,), (), False), "USD"),
            (Unit((USD, SHARES), (), False), "USD*shares"),
            (Unit((USD,), (SHARES,), False), "USD/shares"),
            (Unit((USD, USD), (SHARES, SHARES), False), "USD*USD/shares*shares"),
            (Unit((), (), False), ""),
        ]
        for unit, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(unit.label(), expected)

    def test_is_usd_requires_the_exact_measure_no_denominator_and_no_conflict(self):
        cases = [
            (Unit((USD,), (), False), True),
            (Unit((Measure(CUSTOM, "USD"),), (), False), False),
            (Unit((Measure(ISO4217, "usd"),), (), False), False),
            (Unit((USD, USD), (), False), False),
            (Unit((USD,), (SHARES,), False), False),
            (Unit((USD,), (), True), False),
            (Unit((), (), False), False),
        ]
        for unit, expected in cases:
            with self.subTest(unit=unit):
                self.assertIs(unit.is_usd(), expected)

    def test_measure_and_unit_are_frozen(self):
        unit = Unit((USD,), (), False)
        for instance, field in ((USD, "local"), (unit, "conflict")):
            with self.subTest(instance=type(instance).__name__):
                with self.assertRaises(FrozenInstanceError):
                    setattr(instance, field, "changed")


if __name__ == "__main__":
    unittest.main()
