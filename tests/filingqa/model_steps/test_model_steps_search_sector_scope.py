"""MS12 scope hints through needs(), with the run-7 Q7 membership and proposal."""
from filingqa import model_steps
from tests.filingqa.companies.test_companies_s8 import CompanyFixture
from tests.filingqa.model_steps.test_model_steps_s8 import FORMS, proposal, rubric


PHARMA = "BMY JNJ LLY MRK PFE VTRS ZTS".split()
BIOTECH = "ABBV AMGN BIIB GILD INCY MRNA REGN VRTX".split()
MEMBERS = PHARMA + BIOTECH
PROPOSED = "LLY JNJ MRK PFE ABBV BMY AMGN GILD".split()
LABELS = ["Pharmaceuticals", "Biotechnology"]


class SectorScopeTests(CompanyFixture):
    def setUp(self):
        super().setUp()
        self.filings(MEMBERS + ["MSFT"])
        self.catalog_table = self.api.load(store_path=self.store)

    def scope_hint(self, question, tickers, labels=()):
        resolution = self.api.resolve(self.catalog_table, question)
        value = proposal(companies=list(tickers), sectors=list(labels))

        def client(model, system, user, schema):
            return dict(status="ok", value=value, reason=None, usage={}, cost_usd="0")

        needs = model_steps.needs(client, "fixture", question, resolution, {}, LABELS + ["Systems Software"],
                                  FORMS, rubric("needs"), self.catalog_table)
        self.assertEqual(needs["status"], "scored")
        return needs["scope_hint"]

    def test_q7_resolution_expands_eight_to_fifteen(self):
        """DELIBERATE PIN. The resolved pharma group survives a narrower proposal."""
        hint = self.scope_hint("What regulatory risks do the largest pharmaceutical companies face?",
                               PROPOSED, LABELS)
        self.assertCountEqual(hint, MEMBERS)

    def test_resolved_sector_includes_an_outside_proposal(self):
        """DELIBERATE PIN. An outside proposal joins all sector members exactly once."""
        hint = self.scope_hint("Which are the largest pharmaceutical companies?",
                               ["MSFT"] + PROPOSED[:7])
        self.assertCountEqual(hint, MEMBERS + ["MSFT"])
        self.assertEqual(hint[-1], "MSFT")

    def test_proposed_labels_supply_sector_members(self):
        """DELIBERATE PIN. Accepted sub-industries expand the scope of a theme."""
        hint = self.scope_hint("Which are the largest developers of new therapies?",
                               ["MRK", "MSFT"], LABELS)
        self.assertCountEqual(hint, MEMBERS + ["MSFT"])

    def test_resolved_sector_precedes_proposed_labels(self):
        """DELIBERATE PIN. Labels expand a theme only when code has no resolved sector."""
        hint = self.scope_hint("Which are the largest pharmaceutical companies?",
                               PROPOSED, ["Systems Software"])
        self.assertCountEqual(hint, MEMBERS)

    def test_proposal_only(self):
        """DELIBERATE PIN. Without any sector, scope comes from the proposed companies."""
        hint = self.scope_hint("Which are the largest developers of new therapies?", PROPOSED)
        self.assertCountEqual(hint, PROPOSED)

    def test_named_company_has_precedence(self):
        """DELIBERATE PIN. Naming a company takes precedence over sectors and proposals."""
        hint = self.scope_hint("Compare MSFT with the largest pharmaceutical companies",
                               PROPOSED, LABELS)
        self.assertEqual(hint, ["MSFT"])
