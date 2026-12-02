"""CO6 ranking requests at the public company resolver."""
from tests.filingqa.companies.test_companies_s8 import CompanyFixture
from tests.support.s1b import assert_matches


class LargestRequestTests(CompanyFixture):
    def setUp(self):
        super().setUp()
        self.catalog_table = self.table()

    def check_counts(self, examples):
        for question, expected in examples:
            with self.subTest(question=question):
                resolution = self.api.resolve(self.catalog_table, question)
                # True means use the configured bound. Integer 1 means keep one.
                assert_matches(self, resolution["largest"], expected)

    def test_ranking_phrases(self):
        """DELIBERATE PIN. Sector and theme rankings accept a count on either side."""
        self.check_counts([
            ("the three largest banks", 3),
            ("the largest semiconductor companies", True),
            ("top 5 pharma companies", 5),
            ("top 5 banks", 5),
            ("the two biggest banks", 2),
            ("the largest 10 banks", 10),
        ])

    def test_counts_one_through_fifty(self):
        """DELIBERATE PIN. Numeric and spelled-out counts include both endpoints."""
        words = ("one two three four five six seven eight nine ten eleven twelve thirteen "
                 "fourteen fifteen sixteen seventeen eighteen nineteen").split()
        units = words[:9]
        for tens in ("twenty", "thirty", "forty"):
            words.extend([tens, *(f"{tens}-{unit}" for unit in units)])
        words.append("fifty")
        self.check_counts((f"top {count} banks", n)
                          for n, word in enumerate(words, 1) for count in (n, word))

    def test_oversized_count_is_never_partially_consumed(self):
        """DELIBERATE PIN. An oversized count requests the default revenue cut."""
        self.check_counts([
            ("top 1,000", True),
            ("top 5 thousand", True),
            ("the one hundred largest banks", True),
            ("top 51 banks", True),
        ])

    def test_year_and_form_identifiers(self):
        """DELIBERATE PIN. Nearby years and form names cannot supply the count."""
        self.check_counts([
            ("the 2024 top 5 banks", 5),
            ("the 2024 largest banks", True),
            ("five largest 10-K filers", 5),
            ("largest 10-K filers", True),
        ])
        self.assertNotIn("largest", self.api.resolve(self.catalog_table, "10-K"))

    def test_named_company_superlative(self):
        """DELIBERATE PIN. Apple's largest risk is a question about one named company."""
        resolved = self.api.resolve(self.catalog_table, "Apple's largest risk")
        self.assertEqual([row["ticker"] for row in resolved["companies"]], ["AAPL"])
        self.assertNotIn("largest", resolved)
