# Decisions and open questions

Working log for the Eliza FDE take-home. Newest entries at the bottom of each table.
Status: `[decided]` = Malik chose it. `[delegated]` = Claude chose it and built on it; Malik can overturn it. `[open]` = not settled; the Choice column is Claude's recommendation.

## Decisions

| # | Question | Choice | Why | What the alternative would change | Status |
|---|---|---|---|---|---|
| D1 | Which LLM provider? | OpenAI API, model set in one config value | Eliza's July 2026 press release calls OpenAI its "exclusive frontier model partner" | Any OpenAI-compatible endpoint can be swapped in; provider-specific features would not carry over | [decided] |
| D2 | Wait for the official corpus? | No. Build on a stand-in pulled from SEC EDGAR | The brief gives the document types, the questions and the output shape | Manifest handling is isolated so the real corpus can replace the stand-in | [decided] |
| D3 | What is the product thesis? | Trust: every claim cited to a passage the user can open, a visible retrieval trace, refusal when evidence is missing | Stanford found 17–33% hallucination in cited legal tools; analysts using AI were wrong more often when they did not check it | A productivity-only pitch would rest on vendor claims | [decided] |
| D4 | How is quality shown? | Own evaluation harness with published settings and a results file linked from the slides | Answers the model-vintage objection to every published benchmark | Relying on published numbers alone leaves that objection open | [decided] |
| D5 | Call the gold set what? | Evaluation data, not training data | Nothing is trained | — | [open] |
| D6 | Where does document metadata live? | `data/catalog.sqlite`: companies, classifications, filings, filing_relations | Filters and joins without opening filing text; one file, nothing to deploy | A manifest JSON is simpler but cannot express relationships | [delegated] |
| D7 | How are classification schemes stored? | One row per company, scheme and level | A new scheme is new rows, not a schema change | Columns per scheme are easier to read but need a migration each time | [delegated] |
| D8 | Which classifications? | SIC code and SEC office from SEC; GICS sector and sub-industry from Wikipedia's S&P 500 table | SEC's are free and official; GICS is what investors use, and licensed pricing is not public | A GICS licence would cover companies outside the S&P 500 | [delegated] |
| D9 | Which companies? | S&P 500 constituents | Gives a size cut, a CIK and GICS for every company | All filers in a SIC code adds hundreds of small companies (about 630 in pharma) | [delegated] |
| D10 | What does "2023–2025" mean? | Filing date from 2023-01-01 to 2025-12-31 | Simplest reading | Fiscal-period reading would drop FY2022 10-Ks filed in early 2023 | [delegated] |
| D11 | How is the question parsed? | Rules plus the catalog (companies, sectors, periods). No LLM call before the answer call | Keeps the one-request rule beyond dispute | An LLM planner handles unusual phrasing better; see Q3 | [open] |
| D12 | Which embeddings? | A local model | Exactly one outbound request per question | OpenAI embeddings are likely better; see Q3 | [open] |
| D13 | Evaluation design | Arms: closed book, naive RAG, our RAG, long context, plus oracle evidence where gold exists. Scored correct / incorrect / refused as FinanceBench does | Separates memory, document selection, passage selection and reasoning | Fewer arms cannot say why an answer failed | [open] |
| D14 | Gold sources | SEC structured financial data, FinanceBench, outlook-versus-actual pairs from the filings, hand-written rubric answers, Vals v1 public set (50 questions) | No public gold exists for comparison questions | — | [open] |
| D15 | Research papers in the repo? | Cite and link; do not commit the PDFs | Most are copyrighted; the S&P 451 reprint is marked not for re-posting | — | [open] |
| D16 | SEC contact for downloads | Malik's jobs address, read from `.env`, which is git-ignored | SEC requires a declared contact; the address should not ship in the repo | — | [decided] |
| D17 | What are analyses tested against? | Two separate tests. Grounding: is each claim supported by the cited filing text. Hindsight: did what the filing said hold up in later filings | The brief asks for grounded answers; hindsight is the insight showcase | Treating them as one score would hide which kind of error occurred | [open] |
| D18 | Where do real-world outcomes come from? | Later SEC filings of the same company: subsequent 10-K/10-Q, 8-K event reports, and SEC staff comment letters | Same free source, already keyed by company in the catalog | News or analyst reports need licences and manual matching | [open] |
| D19 | Add 8-K event reports and SEC comment letters to the catalog? | Yes: 18,933 8-Ks and 1,470 letters and replies are catalogued. Text not yet downloaded; letters are not yet linked to the filing they review | Outcome data and expert review from the same source | — | [decided] |
| D20 | How is the model's memory of 2023–2025 kept out of the scores? | Outcome data is the answer key and never enters the prompt. Closed-book arm measures memory. Uncited claims are scored unsupported. Altered-evidence test checks the model follows the passage. Holdout of filings made after the model's training cutoff | Memory cannot be removed from the model, only measured and penalised | Without these, a correct answer cannot be attributed to retrieval | [open] |
| D21 | Which rules from the coding-agent harness design apply here? | The eleven in "Design rules adopted from the harness" below. The loop machinery, the Go runtime and the tier and attestation gates are not adopted | The evaluation and post-answer checks face the same problem the harness layers solve: a pass that can be trusted | Adopting the loop would break the one-request rule | [decided] |
| D22 | Must the reasoning be auditable? | Yes. Every answer is stored as claim-level records: the claim, the passage it cites, the check results for it, and the hash of the exact prompt sent. The interface shows the same trail | Malik's requirement; reasoning errors, not missing citations, were the largest cause of hallucination in the Stanford legal study | Free-text answers with citations cannot be checked claim by claim | [decided] |
| D23 | Which documents of a filing are downloaded? | The main document and every exhibit numbered EX-1 to EX-99, with the raw bytes kept gzip-compressed and a SHA-256 per file. Images and XBRL data files (EX-101, EX-104, XML, Excel, zip) are listed in the catalog but not downloaded; that exclusion is Claude's reading of "every exhibit" | Some filers put risk factors and management discussion in EX-13 (BNY); 8-K substance is in EX-99; raw bytes let the parser change without another download | Including the data files and images adds about 46 GB raw (estimated from 46 sampled filings) that repeat figures already tagged in the main document | [decided] |
| D24 | How are filings parsed into sections? | Recommended: follow the table-of-contents links in the HTML to each section's anchor, with the current line-pattern match as fallback. Built so far: tags stripped to text, then a line-pattern match on "Item N" headings | Pattern matching misses headings written differently (JPMorgan, AEP, BNY "Items 2. and 3.", Moderna from 2024); DocFinQA found parser choice changes retrieval hit rate | A third-party SEC parsing library is less code but another dependency to defend | [open] |
| D25 | Which of Malik's libraries govern the build? | Both the pattern library and the anti-pattern library, across catalog, download, parsing, retrieval, evaluation and front-end, not only the eleven harness rules | Malik's instruction | — | [decided] |
| D26 | When is code accepted? | Only after it has been run through the pattern and anti-pattern library. Before each commit of code, the diff is reviewed against both libraries; each finding is fixed or recorded here with the reason it stands. Commit 6a4b687 is the unreviewed baseline for diffs | Malik's rule; seven anti-patterns were already present in the baseline scripts | Reviewing after the fact is how the baseline got them | [decided] |
| D27 | May this project be recorded in the pattern library? | Yes, when there is built work to record. It is a job-interview build, not client work, so the library's rule against client and employer names does not block it. Updates go through the pattern skill's librarian | Malik's ruling on Q18 | — | [decided] |
| D28 | How are library entries labelled by domain? | A `tags` list beside `category`, not exclusive. Every pattern or anti-pattern that comes up in this build is tagged at that point, and new entries are tagged when written. The rest of the library is tagged later by Malik. `category` keeps its six values | Malik's instruction | A seventh category would force one label per entry | [decided] |
| D29 | Which document of a filing is its main document? | The lowest-sequence HTML or text document whose type equals the filing's form, or the form with `/A` for an amendment. PDF copies are never main. For SEC staff letters (UPLOAD) the text extract is main and the PDF is not | Review 01 found PDF copies and both halves of each letter flagged as main, which pulled the extraction pass rate down and led to a lowered threshold | Keeping the broad flag means the pass rate measures PDFs, not parsing | [delegated] |
| D30 | What does the extraction gate measure? | Per form, the share of fetched main documents that extracted `ok`, over the documents fetched when the run started. Each form must reach 0.98 separately. Documents fetched during the run are reported as awaiting extraction and are outside the gate; the report states the snapshot | Review 01: one pooled 0.90 threshold could pass with every 10-K failing, and the handoff wording did not allow the exclusion the code made | A pooled threshold hides a systematic failure in one form | [delegated] |
| D31 | Who reviews code before it is committed? | An agent that did not write it, following `docs/handoffs/review-against-libraries.md`, writing its findings to `docs/reviews/`. The builder then fixes blocking findings and the fix is reviewed again | D26; the library's entry on benchmarks that grade themselves | A builder reviewing its own diff would repeat its own assumptions | [delegated] |
| D32 | Is extraction status kept as an appended history? | No. Each run overwrites a document's extraction status in place; the history exists as totals in the run reports under `data/reports/`, and the stored parser version says which run produced the current text. The appended-status pattern stays planned for the download step | Review 01, advisory A9: the handoff prescribed status columns, so the pattern was not applied | An appended log would show when a document went from `ok` to `corrupt`; today that needs comparing two run reports | [delegated] |
| D33 | When is build work reported to Malik? | After it has been reviewed against the pattern and anti-pattern libraries, with the verdict first. An author's own summary is not reported as a result | Malik's instruction, after an unreviewed builder summary was relayed | Reporting before review puts unverified claims in front of the person deciding | [decided] |
| D34 | Which review findings on text extraction stand unfixed? | Four, from reviews `01-extract-text` and `01-extract-text-rereview`: empty table cells are removed (N5); `AssertionError` is caught around the converter (N3); a change to `.txt` or extension handling is guarded only by a docstring rule, not the parser version (A4, in part); the parent directory is not synced after a rename and leftover temporary files from a killed run are not removed (A7, in part) | None loses or mislabels text on the filings stored today; each is cheap to revisit | Fixing A7 fully needs a start-of-run sweep of temporary files; fixing A4 needs the version derived from the source file's hash | [delegated] |
| D35 | Is the text extraction step accepted? | Yes, on the third review (`docs/reviews/01-extract-text-review3.md`, accept with advisories, no blocking finding). Standing from that review: a report-write failure exits with the threshold code (T1); a filing whose main document is not yet fetched is counted only by subtraction (T2); a start tag that never ends drops the rest of a document as `ok` (T3); a well-formed document whose last comment opener sits inside a script or attribute is refused as an error (T4); notes P1 to P3 | The converter ran over all 20,748 stored HTML files with none refused and none hitting T3 or T4; T4 fails loudly and counts against the gate. T3 is silent truncation in principle and is carried into the parser replacement (D24), where the converter is reworked | Another fix-and-review round costs about fifteen minutes for cases no stored filing reaches | [delegated] |
| D36 | Use LangChain or LangGraph? | No for the answer path; name LangGraph on the roadmap slide for the multi-step future state | One request and a straight-line pipeline leave a graph framework nothing to do, and the thesis needs the exact prompt bytes visible. Third-party postings for the role list LangChain, so an answer must be ready | A team standardised on it, or a model that routes its own steps, would change this | [open] |
| D37 | How is the answer path built? | Under Malik's multi-model loop (`project-docs/multi-model-loop/docs/multi-model-build-instructions.md`): Claude writes the design and plan, Kimi the tests, Codex the code, fresh processes review. Steps are recorded in `docs/build-log.md` | Malik's instruction of 2026-11-22 | The handoff and library-review loop of D26 and D31 was the earlier method; how the two combine is Q21, still open | [decided] |
| D38 | What is indexed for the demo? | The 246 supplied text files, as given. Design 1 (`docs/design.md`) starts from them; the 500-company catalog is not on the answer path | The corpus arrived on 2026-11-25. Citations must open the files the client supplied | Re-fetching SEC HTML gives cleaner sections but answers from something other than the supplied corpus | [open] |
| D39 | Which language? | Python 3.14 for the back end, checked with pyright in strict mode | Malik's decision of 2026-11-25. Postings name Python as the core skill; the reviewed extraction code stays | TypeScript gives one language with the front-end; Go needs a separate local embedding server | [decided] |
| D40 | One design or two? | Two: the answer path first (Design 1), then the evaluation harness and gold data (Design 2) | About 130 model calls per 40 atoms, and Codex reached its rate limit on 2026-11-22 | One design keeps the harness seams in one review but doubles the size of each step | [open] |

## Design rules adopted from the harness

Each rule applies to the evaluation harness and the post-answer checks. Links point into Malik's local pattern library and harness docs; they do not resolve outside this machine.

| # | Rule | Source | Where it applies |
|---|---|---|---|
| R1 | A check is a spec file, a mechanical checker with no model call, and a coverage measure | [ADR-0004](<../../../../Documents/Projects/project-docs/harness/docs/adr/0004-harness-layers.md>) §1 (no library entry) | Post-answer checks: citation exists, quoted figure is in the cited passage, figure matches SEC structured data. Coverage is the share of claims that can be checked mechanically |
| R2 | A pass lists each required check with its own evidence, and every score is recomputed by code from raw records | [Required checks proven one by one, with evidence](<../../../../Documents/Projects/pattern library/patterns/required-check-coverage-with-evidence.md>); [Gating counts are derived, never typed](<../../../../Documents/Projects/pattern library/patterns/gating-counts-derived-not-typed.md>) | Evaluation scores and every number on a slide |
| R3 | A result counts only for the exact prompt template, index version and model it was produced with | [A verdict counts only for the exact content it judged](<../../../../Documents/Projects/pattern library/patterns/verdict-bound-to-exact-content.md>); [Skip only when every input of the judgment is unchanged](<../../../../Documents/Projects/pattern library/patterns/input-fingerprint-skip-cache.md>) | Result records and the regression file |
| R4 | Correct, incorrect, refused and not-evaluated are separate outcomes | [Unevaluated ≠ pass (tri-state gates)](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>); [Absent, corrupt and valid are three different reads](<../../../../Documents/Projects/pattern library/patterns/absent-vs-corrupt-store.md>) | Scoring |
| R5 | Report how many were considered, not only the outcome | [Assert how many were considered, not only the outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>) | Question plan: companies resolved, companies with evidence, passages considered |
| R6 | Context is assembled, measured, then sent, and refused when over budget | [ADR-0002](<../../../../Documents/Projects/project-docs/harness/docs/adr/0002-context-budget.md>) §1 (no library entry) | Evidence pack token budget; share of window recorded per answer |
| R7 | State is serialised by code, never summarised by a model, and anything dropped is marked | [ADR-0002](<../../../../Documents/Projects/project-docs/harness/docs/adr/0002-context-budget.md>) §2; [Declare loss beside the value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>) | Evidence pack construction |
| R8 | Untrusted text is fenced, and the exact bytes sent are hashed and stored | [Content-derived fence tag for untrusted text](<../../../../Documents/Projects/pattern library/patterns/content-derived-fence-tag.md>); [Hash exactly the bytes the model saw](<../../../../Documents/Projects/pattern library/patterns/hash-the-bytes-the-model-saw.md>) | Filing text in the prompt; stored prompt record |
| R9 | No prompt carries more than 40 instructions | [ADR-0002](<../../../../Documents/Projects/project-docs/harness/docs/adr/0002-context-budget.md>) §4b (no library entry) | Prompt template; count recorded in the prompt iteration log |
| R10 | Every defect found by reading an answer becomes a test case or a mechanical check | [ADR-0004](<../../../../Documents/Projects/project-docs/harness/docs/adr/0004-harness-layers.md>) §5 (no library entry); [Pin the bug in the harness, then fix](<../../../../Documents/Projects/pattern library/patterns/pin-bug-then-fix.md>) | Prompt iteration log |
| R11 | Each check declares whether a failure blocks or only warns | [Failure posture declared per stage](<../../../../Documents/Projects/pattern library/patterns/declared-failure-posture.md>) | A missing citation blocks a claim; weaker signals show as warnings |

## Library findings (librarian survey, 2026-11-22)

The librarian read both libraries against a description of the system, not the code. "Present" rows are ones Claude then confirmed in the scripts as they stood at 13:36.

### Anti-patterns

| Anti-pattern | Where | State | Symptom here |
|---|---|---|---|
| [A check command whose verdict is only printed](<../../../../Documents/Projects/pattern library/anti-patterns/print-only-check-verdict.md>) | Parsing, download | present | Coverage is printed and failures go to stderr; nothing can gate on either |
| [Two fields, one name (ambiguous confidence)](<../../../../Documents/Projects/pattern library/anti-patterns/two-meanings-one-name.md>) | Download, parsing | present | One `failed` status covers not-found, throttling, a corrupt file and a code bug |
| [Silent truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>) | Parsing, retrieval | present | Only the main document was downloaded, with no record of what was left out (fixed by D23); budget and quota cuts will need a dropped count |
| [A negative result from an unvalidated probe recorded as confirmed](<../../../../Documents/Projects/pattern library/anti-patterns/negative-from-unvalidated-probe.md>) | Parsing, evaluation | present | "No heading matched" is reported as "section missing" although the pattern is known to miss headings |
| ['Skip if the output exists' used as a freshness test](<../../../../Documents/Projects/pattern library/anti-patterns/exists-check-as-freshness.md>) | Catalog, parsing | present | Cached API responses and existing sections are reused with no parser version or fetch date in the skip test |
| [Fail-open verification](<../../../../Documents/Projects/pattern library/anti-patterns/fail-open-verification.md>) | Download, checks | present | A bug inside the download loop becomes a `failed` row and the run carries on |
| [Destructive writes per item, then a fatal error mid-loop](<../../../../Documents/Projects/pattern library/anti-patterns/partial-apply-then-die.md>) | Parsing | present | `--rebuild` deletes all sections before the new ones exist |
| [Batch-scoped check blinded by incremental skip](<../../../../Documents/Projects/pattern library/anti-patterns/batch-scoped-check-blinded-by-skip.md>) | Download, parsing | risk | After a resume, failure counts cover only the rows that run touched |
| [Integrity checks that exist but aren't applied](<../../../../Documents/Projects/pattern library/anti-patterns/unapplied-integrity-checks.md>) | Download to parsing | risk | A SHA-256 is stored per file; nothing re-checks it yet |
| [Empty or unparsed input passes every check](<../../../../Documents/Projects/pattern library/anti-patterns/vacuous-pass-on-empty-input.md>) | Parsing, checks, evaluation | risk | A near-empty section, an answer with no claims, or an arm with no scored questions would pass |
| [A gate that reads an artifact nobody produces](<../../../../Documents/Projects/pattern library/anti-patterns/gate-without-producer.md>) | Checks | risk | The "figure matches structured data" check has no structured figures in the catalog yet |
| [First fuzzy match wins, with no tie check](<../../../../Documents/Projects/pattern library/anti-patterns/first-fuzzy-match-wins.md>) | Parsing, question parsing | risk | Longest-span-wins picks a section with no tie check; company names in questions will need one match or an error |
| [Flat text search used as evidence](<../../../../Documents/Projects/pattern library/anti-patterns/grep-as-evidence.md>) | Checks | risk | The quoted-figure check must search the cited passage only and normalise both sides |
| [A response file not bound to the request that asked](<../../../../Documents/Projects/pattern library/anti-patterns/response-not-bound-to-request.md>) | Retrieval, evaluation | risk | Citations by position in the pack are valid for one pack only |
| [A per-process randomized hash used where a stable id is needed](<../../../../Documents/Projects/pattern library/anti-patterns/process-randomized-hash-as-stable-id.md>) | Retrieval, evaluation | risk | Passage ids and result keys must use SHA-256, not Python's `hash()` |
| [Benchmarks that grade themselves](<../../../../Documents/Projects/pattern library/anti-patterns/self-grading-benchmarks.md>) | Evaluation | risk | One person writes questions, gold answers and oracle evidence after seeing retrieval output |
| [Apples-to-oranges benchmarks](<../../../../Documents/Projects/pattern library/anti-patterns/apples-to-oranges-benchmarks.md>) | Evaluation | risk | Arms must differ only in what goes into the prompt, with the same denominators |

### Patterns to apply

| Pattern | Where |
|---|---|
| [Bounded fetch with stale-on-error cache](<../../../../Documents/Projects/pattern library/patterns/bounded-fetch-stale-cache.md>) | Catalog |
| [Refuse unknown or ambiguous arguments](<../../../../Documents/Projects/pattern library/patterns/refuse-ambiguous-arguments.md>) | Catalog, question parsing |
| [Retry classification (failure classes before retry)](<../../../../Documents/Projects/pattern library/patterns/retry-classification.md>) | Download |
| [Fatal vs per-item errors](<../../../../Documents/Projects/pattern library/patterns/fatal-vs-per-item-errors.md>) | Download |
| [Write the what and where once; append every status; derive the current one](<../../../../Documents/Projects/pattern library/patterns/write-once-row-appended-status.md>) | Download |
| [Fault-injection suite for unhappy paths](<../../../../Documents/Projects/pattern library/patterns/fault-injection-suite.md>) | Download |
| [Calibrate the checker on a case with a known answer](<../../../../Documents/Projects/pattern library/patterns/known-answer-calibration.md>) | Parsing |
| [Systematic error is a different finding from individual error](<../../../../Documents/Projects/pattern library/patterns/systematic-vs-individual-error.md>) | Parsing |
| [Coverage-ratio guard that runs before the write](<../../../../Documents/Projects/pattern library/patterns/coverage-ratio-guard-before-write.md>) | Parsing |
| [Deterministic stratified sample with a reason per row](<../../../../Documents/Projects/pattern library/patterns/stable-stratified-sample-with-reason.md>) | Parsing |
| [Citations are unit ids verified by lookup](<../../../../Documents/Projects/pattern library/patterns/citations-by-unit-id-lookup.md>) | Retrieval |
| [Provenance is presence checked by code, then support judged](<../../../../Documents/Projects/pattern library/patterns/presence-before-support.md>) | Checks |
| [A locator is a source digest plus an address whose grammar the source type defines](<../../../../Documents/Projects/pattern library/patterns/locator-is-digest-plus-typed-address.md>) | Retrieval |
| [Anchor facts must survive verbatim](<../../../../Documents/Projects/pattern library/patterns/anchor-facts-verbatim-gate.md>) | Checks |
| [The evidence slice shown to a checker is gate logic](<../../../../Documents/Projects/pattern library/patterns/evidence-slice-is-gate-logic.md>) | Retrieval |
| [The eval path must equal the public call](<../../../../Documents/Projects/pattern library/patterns/eval-equals-public-api.md>) | Evaluation |
| [Comparability gates and fingerprint-classified change](<../../../../Documents/Projects/pattern library/patterns/fingerprint-classified-change.md>) | Evaluation |
| [Metamorphic tests (permute, batch, map back)](<../../../../Documents/Projects/pattern library/patterns/metamorphic-tests.md>) | Evaluation |
| [Scenario matrix with unchanged and neighbour controls](<../../../../Documents/Projects/pattern library/patterns/scenario-matrix-with-negative-controls.md>) | Evaluation |
| [Asymmetric error metrics (false action vs missed action)](<../../../../Documents/Projects/pattern library/patterns/asymmetric-error-metrics.md>) | Evaluation |
| [The record is the truth; the rendered file is derived](<../../../../Documents/Projects/pattern library/patterns/record-is-truth-render-is-derived.md>) | Front-end |
| [Per-key config resolution with a visible source](<../../../../Documents/Projects/pattern library/patterns/per-key-config-fallback-with-source.md>) | Config |
| [Seam test built from the emitted requests](<../../../../Documents/Projects/pattern library/patterns/seam-test-from-emitted-requests.md>) | Tests |

## Research lessons and their state

State: **built**, **designed** (in this log, no code yet) or **missing** (not in the design until this table).

| # | Lesson | Source | State | What applying it means here |
|---|---|---|---|---|
| L1 | Parser choice changes retrieval hit rate; a finance-specific parser beat a generic one | DocFinQA p.11 | missing | Replace tag-stripping plus line patterns with a parser that uses the filing's own structure (D24) |
| L2 | Finding the right filing is the largest single gain (19% to 50%) | FinanceBench table 2 | designed | Catalog filter on company and period before any search (D11) |
| L3 | Figure questions need whole financial statements, not passages | FinanceBench p.5, p.7 | missing | Keep each statement table whole as one passage; answer figures from SEC structured data where possible |
| L4 | Arithmetic done by code beats arithmetic done by the model (40.4% to 64.5%) | Program-of-Thoughts, FinQA | missing | Compute growth rates and margins offline from structured data and place them in the evidence pack, since the single call cannot run code |
| L5 | Step-by-step reasoning lifted accuracy (52.3% to 60.4%); a reasoning model alone did not (o1-preview 49% against GPT-4o 72%) | Kim et al.; Fin-o1 | missing | Prompt asks for evidence, then reasoning, then answer; model choice is measured, not assumed |
| L6 | Evidence placed after the question collapsed accuracy (78% against 25%) | FinanceBench p.8 | missing | Fix the order of question and evidence in the template and test both |
| L7 | Evidence in the middle of a long prompt is under-used; beyond 20 passages gains were about 1.5% | Lost in the Middle p.5, p.10 | missing | Cap passages; strongest evidence first and last; record position of the cited passage |
| L8 | Retrieval closes the gap to long context as it retrieves more (20.2 at 1 passage, 44.1 at 50) | Li et al. table 7 | missing | Passage count is a measured setting in the harness, in tension with L7 |
| L9 | Rewording a question dropped retrieval from 80 to under 5; one irrelevant clause cut accuracy by up to 65% | Li et al. table 3; GSM-Symbolic | designed | Robustness set; also drop boilerplate passages so the pack carries no distractors |
| L10 | A cited source that does not support the claim is a hallucination; "inapplicable authority" caused 23–38% of them | Stanford tables 6, p.8 | designed | Check that each cited passage's company and period match the claim, and that an amended filing is not cited over its amendment |
| L11 | Scoring per response penalises long answers | Stanford p.14 | missing | Score per claim |
| L12 | People question AI output less, and wrong answers read as more persuasive; 68% submitted the first draft unedited | Dell'Acqua p.15–17; Noy and Zhang p.5 | designed | Evidence shown beside each claim; unsupported claims visibly marked (D22) |
| L13 | More information lowered accuracy for overloaded analysts | Xue et al. v2 table 9 | missing | Short, ranked answers; conflicts between sources stated, not blended |
| L14 | The decisive fact was in notes, not the spreadsheet | Dell'Acqua p.17 | missing | Retrieve narrative and figures for the same question, never one alone |
| L15 | Models have memorised the test period | Lopez-Lira et al.; Kim et al. p.57 | designed | Closed-book arm, altered-evidence test, post-cutoff holdout (D20). The catalog holds no filings after 2025, so the holdout has no data yet |
| L16 | Benchmark scores moved 9–13 points from judge and harness changes alone | Vals versions | designed | Judge and harness version pinned in every result (R3) |
| L17 | An LLM judge with no human-agreement figure is a standing criticism; Stanford reported kappa 0.77 | Vals limits; Stanford p.13 | missing | Hand-score a sample and report agreement with the automatic scorer |
| L18 | Strict and partial-credit scores differ by about 10 points; category errors are 4–12 points | Vals v2.1 | missing | Report both scores, with sample sizes and intervals |
| L19 | The baseline's settings were never disclosed | FinanceBench | designed | Every setting of every arm is in the results file (D13) |
| L20 | Cost per answer matters and returns diminish above about $1 | Vals paper p.1 | designed | Tokens, cost and latency recorded per answer |
| L21 | Advisers may need to retain AI outputs, and must know whether confidential data was ingested | Regulatory notes | designed | Stored prompt hash and claim records (R8, D22); roadmap slide |
| L22 | No model output was rated client-ready by bankers | BankerToolBench p.1 | missing | Position the system as an analyst aid that speeds checking, not a finished deliverable |

## Open questions

| # | Question | Blocks | Who answers |
|---|---|---|---|
| Q2 | `OPENAI_API_KEY` in the shell | Every model run | Malik |
| Q3 | Does "one API request" forbid LLM or embedding calls at query time before the answer call? Design 1 assumes yes (A2) | Whether evidence can be judged by an LLM at query time (D11, D12, Q7) | Eliza |
| Q6 | Is "2023–2025" filing date or fiscal period? The supplied corpus fits neither: 37 files were filed in 2022, 27 in 2026 and one in 2015 | D10; design A5 indexes all of them | Eliza, if it matters to them |
| Q7 | Where does evidence judgement happen: at index time, by a local reranker at query time, or by an LLM at query time? | Retrieval design | Malik, after Q3 |
| Q8 | Which further relationships should the catalog track? Candidates: fiscal year and quarter, filing sections, peer groups, reported segments, structured financial facts, outlook-to-actual pairs | Catalog schema | Malik |
| Q9 | S&P 500 only, or every filer in chosen SIC codes? | D9, download size | Malik |
| Q10 | Which older OpenAI model is still available for the vintage comparison? | Historical-movement slide | Check once Q2 is answered |
| Q11 | Which of the 50 Vals v1 questions can a single-call system answer? | D14 | Claude, once text is indexed |
| Q12 | The demo is in the week of 2026-11-30 (Malik, 2026-11-25). How long is it and who is on the panel? | Slide count and depth | Eliza |
| Q15 | What is the training cutoff of the OpenAI model used, and which filings fall after it? | Holdout set in D20 | Check once Q2 is answered |
| Q16 | 6 of 500 S&P companies have no 10-K in the window under their current SEC identifier. Which, and why? | Catalog completeness | Claude |
| Q17 | Item-based sectioning misses management discussion in 9 of 245 10-Ks and 33 of 736 10-Qs (as of 981 filings): JPMorgan, AEP, BNY, and Moderna from 2024. Their bodies do not put the discussion under a numbered item heading; BNY's 10-K is a wrapper whose discussion is in a separate exhibit that is not downloaded. Add a title-based fallback, and fetch BNY's annual-report exhibit? | Section-aware retrieval for these companies; JPMorgan is named in a sample question | Claude |
| Q19 | Four ideas here have no library entry: hybrid search fusion, per-company and per-period quotas, token-budget pack assembly, section-boundary choice. Add them once built? | Library | Malik |
| Q20 | The catalog follows only a company's current SEC number. Exxon and BlackRock re-registered, so it holds none of Exxon's 10-K or 10-Q filings and only BlackRock's since late 2024. Which other companies are affected, and should predecessor numbers be followed? | Catalog completeness; likely explains Q16 | Claude |
| Q21 | Does applying the pattern library when the design is written, plus one library review at step 9, replace the per-piece gate of D26 for code built under D37? The loop's reviewers run in safe mode and cannot read the library | Whether D26 is met | Malik |

## Malik's research questions

| Question | State | Where |
|---|---|---|
| Where are analysts more effective than AI, and the reverse? | Answered from primary sources | Conversation of 2026-11-22 (not yet written up); papers in `research/papers/` |
| Where did long context beat retrieval, and why? | Answered (FinanceBench table 2; Li et al.) | same |
| What is naive RAG and what did non-naive variants change? | Answered | same |
| Have models improved relative to analysts, and what caused it? | Answered; Vals versions are not comparable with each other | `research/vals/` |
| Sources biased for, biased against, and independent | Collected; no on-record PE practitioner arguing against AI was found | `research/papers/` |
