"""CK9. Replay the regulation claim from each partial comparison."""
import unittest
from copy import deepcopy

from filingqa.check import check
from tests.filingqa.check.test_check import EVIDENCE, TEXT, claim, reply_with


# Verbatim text parts, including trailing spaces, and the S- handles served in each run.
RUNS = {
    "q-3b9f8be553d5": (
        "Regulation matters across all three businesses, but through different channels: "
        "digital platform and privacy rules for Apple, product safety requirements and vehicle "
        "incentives for Tesla, and financial services regulation and compliance for JPMorgan "
        "Chase. ",
        (
            "S-0000320193-25-000008/64@12633-13833",
            "S-0001628280-25-018911/91@5734-6934",
            "S-0001628280-25-003063/17@111653-112113",
            "S-0000019617-22-000272/30@9-1209",
            "S-0000019617-25-000270/550@1723-2923",
        ),
    ),
    "q-fcc9ec7185fd": (
        "Regulation matters to all three, but in different ways: Apple highlights rules "
        "governing digital platforms and personal data; Tesla highlights product safety "
        "requirements and factory permits; JPMorgan Chase highlights financial-services "
        "compliance, including sanctions. ",
        (
            "S-0000320193-25-000008/64@12633-13833",
            "S-0001628280-24-002390/17@67998-68974",
            "S-0001628280-26-003952/17@54819-56019",
            "S-0000019617-22-000272/30@9-1209",
            "S-0000019617-24-000225/552@1499-2699",
        ),
    ),
    "q-9f75b076629c": (
        "Regulation matters to all three, but through different channels: Apple faces rules "
        "governing digital platforms and personal data, Tesla faces vehicle safety and trade "
        "requirements, and JPMorgan faces financial services oversight and compliance "
        "obligations. Apple and JPMorgan both flag cybersecurity, with Apple emphasizing "
        "confidential data and JPMorgan also emphasizing continuity of critical operations.",
        (
            "S-0000320193-25-000008/64@12633-13833",
            "S-0000320193-26-000026/22@66068-66944",
            "S-0001628280-25-018911/91@5734-6934",
            "S-0000019617-22-000272/30@9-1209",
            "S-0000019617-25-000270/550@1723-2923",
        ),
    ),
    "q-ee3c9a3a280d": (
        "Regulation matters to all three, but through different channels: Apple faces rules "
        "governing platforms and data, Tesla faces vehicle safety requirements and changes to "
        "incentives that support demand, and JPMorgan Chase faces banking compliance and "
        "enforcement. The bank also stands apart because credit deterioration and market "
        "repricing can directly affect its balance sheet.",
        (
            "S-0000320193-25-000008/64@12633-13833",
            "S-0001628280-25-018911/91@5734-6934",
            "S-0001628280-25-035806/96@5778-6794",
            "S-0000019617-22-000272/32@19-1219",
            "S-0000019617-25-000270/550@1723-2923",
            "S-0000019617-23-000231/291@1380-2580",
        ),
    ),
    "q-5d3dfbb08cf4": (
        "Regulation matters to all three, but in different ways: Apple highlights rules "
        "governing data and digital platforms; Tesla faces vehicle safety requirements and "
        "policy changes that can affect demand; JPMorgan Chase faces financial industry "
        "oversight and risks from compliance and conduct failures. ",
        (
            "S-0000320193-25-000008/64@12633-13833",
            "S-0001628280-26-003952/17@70709-71595",
            "S-0001628280-25-003063/17@111653-112113",
            "S-0000019617-22-000272/30@9-1209",
            "S-0000019617-25-000270/550@1723-2923",
        ),
    ),
}


class CompanyCountTests(unittest.TestCase):
    def replay(self, count, *, keep):
        for record, (text, handles) in RUNS.items():
            with self.subTest(record=record, company_count=count):
                block = claim({"text": text}, *({"ref": handle} for handle in handles))
                reply = reply_with(block)
                reply["sections"][0]["kind"] = "comparison"
                evidence = {h: {"kind": "evidence", "handle": h} for h in handles}
                result = check(deepcopy(reply), evidence, company_count=count)
                if keep:
                    self.assertEqual(result["outcome"], "answered")
                    self.assertEqual(result["rejected"], [])
                    self.assertEqual(result["sections"], reply["sections"])
                else:
                    self.assertEqual(result["sections"], [])
                    self.assertEqual([r["reason"] for r in result["rejected"]], ["literal_number"])

    def test_five_claims_with_three_companies(self):
        self.replay(3, keep=True)

    def test_five_claims_without_a_count(self):
        self.replay(None, keep=False)

    def test_five_claims_with_eight_companies(self):
        self.replay(8, keep=False)

    def test_prefixes_and_counts_two_through_twelve(self):
        words = "two three four five six seven eight nine ten eleven twelve".split()
        for count, word in enumerate(words, 2):
            for prefix in ("All", "THE", "these", "Those", "Each of the"):
                with self.subTest(count=count, prefix=prefix):
                    text = f"{prefix} {word.upper()} face regulation. The {word} cite different risks."
                    reply = reply_with(claim({"text": text}, {"ref": TEXT}))
                    result = check(deepcopy(reply), EVIDENCE, company_count=count)
                    self.assertEqual(result["outcome"], "answered")
                    self.assertEqual(result["rejected"], [])
                    self.assertEqual(result["sections"], reply["sections"])

    def test_filing_numbers_and_nonmatching_phrases(self):
        cases = (
            (3, "Apple names three supply risks."),
            (3, "Revenue rose three percent."),
            (3, "Revenue was 215.9 billion"),
            (3, "All three reported 215.9."),
            (3, "All three face two risks."),
            (3, "All three companies report three risks."),
            (3, "They recall three risks."),
            (8, "Regulation matters to all three companies."),
            (None, "Regulation matters to all three companies."),
            (1, "The one company names a risk."),
            (13, "All thirteen companies name a risk."),
        )
        for count, text in cases:
            with self.subTest(count=count, text=text):
                self.assert_number_rejected(text, company_count=count)

    def assert_number_rejected(self, text, **kwargs):
        reply = reply_with(claim({"text": text}, {"ref": TEXT}))
        result = check(reply, EVIDENCE, **kwargs)
        self.assertEqual(result["sections"], [])
        self.assertEqual([r["reason"] for r in result["rejected"]], ["literal_number"])

    def test_default_keeps_case_e_and_all_three_rejected(self):
        """DELIBERATE PIN. Omitting the keyword retains case E and the original count rule."""
        self.assert_number_rejected("Revenue was 215.9 billion")
        self.assert_number_rejected("Regulation matters to all three companies.")
