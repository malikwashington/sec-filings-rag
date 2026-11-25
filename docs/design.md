---
id: design-01-answer-path
title: "Design 1: the answer path"
status: draft, awaiting owner acceptance (step 3 of the multi-model loop)
date: 2026-11-25
depends_on:
  - decision-log.md
---

# Design 1: the answer path

A question about the supplied SEC filings goes in; a structured answer comes out in which every claim cites a passage the user can open, with a trace of what was searched and what was refused. The answer is produced by exactly one request to a language model. Everything before and after that request is deterministic code.

This design covers the path the interview panel will run: corpus load, sectioning, passages, index, question plan, retrieval, evidence pack, the one model request, the checks on its reply, the stored record and the front-end. The evaluation harness is Design 2 and consumes the records this design writes.

Inputs: the brief (`FDE AI RAG Assessment.pdf`), `docs/decision-log.md` (D-numbers, R-numbers and L-numbers below refer to it), and the corpus in `edgar_corpus/`.

## 1. Assumptions to confirm at acceptance

Each is my recommendation. Accepting this file accepts them; changing one changes the sections named.

| # | Assumption | Why | Changes if overturned |
|---|---|---|---|
| A1 | Python 3.14 for the back end (confirmed by the owner, 2026-11-25), checked with pyright in strict mode and ruff | The role's postings name Python as the core skill; every package below has a build for this Python (checked 2026-11-25) | §5 signatures; TypeScript is the alternative |
| A2 | "One API request" is read strictly: one outbound network request of any kind per question. The question is embedded by a local model | Puts the brief's one hard rule beyond dispute (D11, D12, Q3) | R34, S5; an embeddings API would be a second request |
| A3 | The local embedding model runs in process (`fastembed`, model `BAAI/bge-small-en-v1.5`, 384 dimensions) | No second service for the panel to install | S5; Ollama is the alternative |
| A4 | The supplied text files are what is indexed and cited. SEC HTML is not fetched | The answer must come from the corpus the client handed over, and must work on any file of the same shape | §3 corpus rules; sectioning would be easier from HTML |
| A5 | All 246 files are indexed, including the 65 filed outside 2023–2025 (37 in 2022, 27 in 2026, one in 2015) | Nothing supplied is dropped without a record; the 2026 filings may serve as a holdout in Design 2 | R6 |
| A6 | A section label is a ranking preference, never a hard filter | A trial rule found the risk-factors heading in 70 of 89 10-Ks; the text has lost its line breaks and headings vary by filer | R11, R18, R28 |
| A7 | No automatic retry of the model request | A retry is a second request | R35 |
| A8 | The model writes no free prose. The answer is a list of headed groups of claims, and everything shown is a checked claim | Unchecked summary text is where unsupported statements would hide (D22, L10) | §5.9, R40–R45 |
| A9 | The Python scripts under `scripts/` and the 500-company catalog are untouched and are not on the answer path. One data file (company groups by sector) is generated from the catalog once and committed | They become the scale and evaluation story | R24 |
| A10 | `edgar_corpus/` and `edgar_corpus.zip` are git-ignored; the README says where to put them | 98 MB of client-supplied files | README only |

## 2. Corpus facts the design rests on

Measured on the supplied files on 2026-11-25.

- 246 `.txt` files and `manifest.json`, whose `files` list matches the directory exactly. 89 10-Ks, 157 10-Qs, 54 tickers.
- Each file opens with a header of `Key: value` lines, then a line of 60 `=` characters, then the body. `Company`, `Ticker`, `Filing Type`, `Filing Date`, `CIK`, `Source` and `URL` are present in all 246. `Report Period` and `Quarter` are present in 192.
- The `URL` contains an 18-digit SEC accession number, unique across the corpus.
- `Quarter` is the calendar quarter of the period end, not the company's fiscal quarter (NVIDIA's fiscal third quarter of 2024 is labelled `2023Q4`).
- All 246 bodies contain `UNITED STATES SECURITIES AND EXCHANGE COMMISSION` (allowing for missing spaces). Text before it is machine data from the filing's hidden header: between 25 and 284,260 characters, median 30,461.
- A period end can be read from the cover page in 241 files; with the header, only one file (JPMorgan's 10-K filed 2026-02-13) has neither.
- Line breaks inside the body mark block boundaries, but many blocks are joined: the median file's longest line is over 51,000 characters, and headings run into the text around them (`…references only.Item 1A.    Risk FactorsThe Company’s business…`).
- Table rows are single lines with cells joined by ` | `.
- Contents-page entries are table rows (`Item 1A. | Risk Factors | 5`).

## 3. Requirements

One checkable behaviour each. "Raises" names an exception from §5.1. Library entries are linked where a requirement applies one.

### Corpus load

| # | Requirement |
|---|---|
| R1 | `load_corpus` raises `CorpusError` when `manifest.json` is missing or is not valid JSON with a `files` list, and when the set of `.txt` files in the directory differs from `files`. The message lists the files on each side of the difference. |
| R2 | A file whose header lacks any of `Company`, `Ticker`, `Filing Type`, `Filing Date`, `CIK`, `URL`, lacks the separator line, or has a `URL` without an 18-digit accession number is not loaded. It appears in `LoadReport.rejected` with a reason code, and loading continues. |
| R3 | `Filing.form` is `10-K` or `10-Q`, taken from the start of `Filing Type`. Any other value rejects the file (R2). |
| R4 | `Filing.filing_id` is the accession number as `NNNNNNNNNN-NN-NNNNNN`. Two files with the same `filing_id` raise `CorpusError`. |
| R5 | The body starts at the first match of the cover-page marker (§2). `Filing.preamble_chars` records how much was skipped. If the marker is absent the whole body is kept and `preamble_chars` is `None`; nothing is guessed. |
| R6 | `Filing.period_end` comes from `Report Period` when present, otherwise from the cover-page phrase, otherwise it is `None`. `period_end_source` is `header`, `cover_page` or `unknown` accordingly. `Filing.calendar_quarter` carries the header's `Quarter` unchanged. No field is named or documented as a fiscal quarter. |
| R7 | Every file named in the manifest is in exactly one of `LoadReport.loaded` and `LoadReport.rejected`. |

Applies [Fatal vs per-item errors](<../../../../Documents/Projects/pattern library/patterns/fatal-vs-per-item-errors.md>) and counters [Two fields, one name](<../../../../Documents/Projects/pattern library/anti-patterns/two-meanings-one-name.md>). R6 follows [Stated value beats inference where inference has a known systematic error](<../../../../Documents/Projects/pattern library/patterns/declared-value-beats-inference.md>).

### Sections and passages

| # | Requirement |
|---|---|
| R8 | `find_sections` returns sections that tile the filing body exactly: sorted, no gaps, no overlaps, first starting at the body start and last ending at the body end. |
| R9 | A heading is accepted only where an item number is followed directly by that item's standard title for the form. A contents-page row (title followed by ` | ` and a page number) and a cross-reference (preceded by a word, comma or opening quote and a space) are not headings. When an item has several accepted headings, the one with the longest span to the next accepted heading is used. |
| R10 | Text with no accepted heading before it has kind `unknown`. A filing with no accepted heading yields one section of kind `unknown` with `method` `none`. |
| R11 | `BuildReport.section_coverage` gives, for each form and each of `risk_factors`, `mda` and `financial_statements`, how many filings have that section and how many filings there are. |
| R12 | Every case in `tests/fixtures/section_calibration.json` passes: for a named file and kind, the section exists, a given phrase occurs within its first 400 characters, and a given later phrase (when one is given) does not occur in it. |
| R13 | `chunk_filing` returns passages in body order that do not overlap and together contain every non-whitespace character of the body. |
| R14 | No passage is longer than `chunk.max_chars`, except that consecutive table rows are kept in one passage up to `chunk.table_max_chars`; a longer table is split between rows and the first row is repeated at the top of each part. |
| R15 | `Passage.passage_id` is the first 16 hexadecimal characters of the SHA-256 of `filing_id`, `char_start`, `char_end` and the SHA-256 of the text, joined by the unit-separator character. The same file always yields the same ids. |
| R16 | `char_start` and `char_end` index into the decoded text of the supplied file, so `file_text[char_start:char_end]` equals `Passage.text`. |

Applies [Calibrate the checker on a case with a known answer](<../../../../Documents/Projects/pattern library/patterns/known-answer-calibration.md>), [A locator is a source digest plus an address](<../../../../Documents/Projects/pattern library/patterns/locator-is-digest-plus-typed-address.md>); counters [Silent truncation](<../../../../Documents/Projects/pattern library/anti-patterns/silent-truncation.md>), [A negative result from an unvalidated probe](<../../../../Documents/Projects/pattern library/anti-patterns/negative-from-unvalidated-probe.md>), [First fuzzy match wins](<../../../../Documents/Projects/pattern library/anti-patterns/first-fuzzy-match-wins.md>) and [A per-process randomized hash used where a stable id is needed](<../../../../Documents/Projects/pattern library/anti-patterns/process-randomized-hash-as-stable-id.md>).

### Index

| # | Requirement |
|---|---|
| R17 | `build_index` writes into a new temporary directory beside `index_dir` and renames it into place only after every check in R18 has passed. A failed build leaves any existing index unchanged. |
| R18 | A build fails with `BuildGateError`, stating got and needed, when: any section-coverage ratio (R11) is below its threshold in settings; the number of stored vectors differs from the number of passages; two passages share an id; or more than `index.max_rejected_files` files were rejected. |
| R19 | `index.json` records the index fingerprint: the SHA-256 over the sorted list of file names and file hashes, the builder version, the embedding model name and dimension, and the chunk settings. It also records counts of filings, sections and passages, and the load report. |
| R20 | `open_index` raises `IndexAbsent` when `index_dir` or `index.json` does not exist, `IndexCorrupt` when a file is unreadable or the counts in `index.json` disagree with the stored rows, and `IndexStale` when the fingerprint recomputed from the corpus directory and current settings differs from the stored one. It never returns an index in any of these cases. |
| R21 | `Index.keyword_search` and `Index.vector_search` return only passages from the given filings, and from the given section kinds when kinds are given, ordered best first, at most `limit`. |

Applies [Coverage-ratio guard that runs before the write](<../../../../Documents/Projects/pattern library/patterns/coverage-ratio-guard-before-write.md>), [Absent, corrupt and valid are three different reads](<../../../../Documents/Projects/pattern library/patterns/absent-vs-corrupt-store.md>), [Skip only when every input of the judgment is unchanged](<../../../../Documents/Projects/pattern library/patterns/input-fingerprint-skip-cache.md>); counters ['Skip if the output exists' used as a freshness test](<../../../../Documents/Projects/pattern library/anti-patterns/exists-check-as-freshness.md>) and [Destructive writes per item, then a fatal error mid-loop](<../../../../Documents/Projects/pattern library/anti-patterns/partial-apply-then-die.md>).

### Question plan

| # | Requirement |
|---|---|
| R22 | `plan_question` makes no network request and calls no model. The same question and catalog always give the same plan. |
| R23 | A company is recognised by its header name, by an alias in `data/aliases.json`, or by its ticker written in capitals as a whole word. A ticker of one or two letters is recognised only when written with a leading `$`. `QuestionPlan.company_source` says which rule matched each company. |
| R24 | A group word from `data/groups.json` (for example "pharmaceutical") adds every company in that group, with source `group:<name>`. |
| R25 | When one phrase matches two companies by different rules, the plan has status `ambiguous` and lists both. When nothing matches, `scope` is `all` and a note says no known company was recognised. |
| R26 | The period rule is: `last_n_years` for "last/past N years" (filings filed within N years before that company's latest filing in the corpus); `year` for a named year (filings whose `period_end` falls in that calendar year, with a note stating that reading); otherwise `latest` (the company's latest 10-K and any 10-Q filed after it). |
| R27 | Section kinds are chosen by the keyword table in `data/section_intents.json`; a question matching no entry has no section preference. |

Applies [Refuse unknown or ambiguous arguments](<../../../../Documents/Projects/pattern library/patterns/refuse-ambiguous-arguments.md>).

### Retrieval and evidence pack

| # | Requirement |
|---|---|
| R28 | For each company in the plan, candidates are the top `retrieval.per_method` keyword hits and the top `retrieval.per_method` vector hits among that company's filings in the plan's period, restricted to the plan's section kinds. If that restriction leaves a company with no passages, the search is repeated without it and `CompanyTrace.section_fallback` is true. |
| R29 | Candidates are ordered by reciprocal rank fusion with constant `retrieval.rrf_k`. Passages with identical text within one company are reduced to the one from the latest filing, and the number removed is in the trace. Equal fused scores are ordered by passage id. |
| R30 | The `retrieval.total_passages` budget is split equally between companies, the remainder going to companies in plan order. Within a company whose plan covers several filings, passages are taken in turn from each filing in fused-rank order. A company with fewer candidates than its share gives the unused share to the others. |
| R31 | `CompanyTrace` reports filings in scope, passages considered, keyword hits, vector hits, selected, dropped by quota and duplicates removed. A company in the plan with no filing in the corpus for the period appears with zeros, not omitted. |
| R32 | `build_pack` orders passages by company in plan order, then filing date, then position in the filing. Each is wrapped in an opening and closing tag carrying a nonce derived from the pack's content; the nonce does not occur in any passage text. The opening tag carries the passage id, ticker, form, filing date, period end and section kind. No pipeline label or instruction appears inside a fenced passage. |
| R33 | The pack is measured in tokens with the tokenizer named in settings. While it exceeds `pack.max_tokens`, the lowest-ranked passage is removed, never the last passage of a company; removed ids are listed in `dropped_for_budget`. If it still exceeds the budget, `PackOverBudget` is raised. |

Applies [Citations are unit ids verified by lookup](<../../../../Documents/Projects/pattern library/patterns/citations-by-unit-id-lookup.md>), [The evidence slice shown to a checker is gate logic](<../../../../Documents/Projects/pattern library/patterns/evidence-slice-is-gate-logic.md>), [Content-derived fence tag for untrusted text](<../../../../Documents/Projects/pattern library/patterns/content-derived-fence-tag.md>), [Assert how many were considered, not only the outcome](<../../../../Documents/Projects/pattern library/patterns/assert-denominator-not-outcome.md>), [Declare loss beside the value](<../../../../Documents/Projects/pattern library/patterns/declare-loss-beside-value.md>); [Deterministic ordering with an explicit final tie-break](<../../../../Documents/Projects/pattern library/patterns/deterministic-order-final-tiebreak.md>) (tagged for Go; the idea is general); counters [A directive embedded in evidence is obeyed by the wrong reader](<../../../../Documents/Projects/pattern library/anti-patterns/directive-in-evidence.md>); R6 and R7 of the decision log.

### The model request

| # | Requirement |
|---|---|
| R34 | Answering one question makes at most one outbound network request, to the model endpoint. Embedding the question makes none. A test that forbids all sockets except a fake endpoint proves both. |
| R35 | The model client's automatic retries are disabled. A failed request produces outcome `error` with the failure class (`auth`, `rate_limit`, `timeout`, `server`, `bad_response`); nothing is sent again. |
| R36 | No request is sent when the plan is `ambiguous` or the pack is empty. The outcomes are `refused_ambiguous_question` and `refused_no_evidence`. |
| R37 | The prompt template is one file with a version line and numbered instructions. `load_template` raises `TemplateError` if it has more than 40 instructions or lacks the evidence and question placeholders. Evidence is placed before the question. |
| R38 | `request_bytes` is the canonical JSON (sorted keys, UTF-8) of the model name, instructions, input and output schema. Its SHA-256 is stored in the record, and the bytes are stored under `runs/prompts/`. The request sent is built from the same object. |
| R39 | The model name is read from configuration and has no default in code. A missing model name or API key raises `ConfigError` naming the key, before any work is done. |

Applies [Hash exactly the bytes the model saw](<../../../../Documents/Projects/pattern library/patterns/hash-the-bytes-the-model-saw.md>), [Failure posture declared per stage](<../../../../Documents/Projects/pattern library/patterns/declared-failure-posture.md>), [Per-key config resolution with a visible source](<../../../../Documents/Projects/pattern library/patterns/per-key-config-fallback-with-source.md>); [A transport raises on failure and never fabricates an empty answer](<../../../../Documents/Projects/pattern library/patterns/runner-raises-never-empty.md>); R9 of the decision log.

### Checks on the reply

| # | Requirement |
|---|---|
| R40 | A reply that is not valid JSON for the schema in §5.9 gives outcome `error` with class `bad_response`. It is never shown as an answer. |
| R41 | A claim is `unsupported` when it has no citation, or any cited passage id is not in the pack. |
| R42 | A claim is `unsupported` when any citation's quote is not found in its cited passage after both are normalised (case, whitespace, quote marks, dashes). The search is in that passage only. |
| R43 | A claim is `unsupported` when a company it names has no cited passage from that company's filings. |
| R44 | Each number in a claim's text is looked for in the claim's cited passages after normalising separators and units words. A `stated` claim with a number not found gets the warning `figure_unverified`. A `derived` claim is labelled as computed by the model. Neither changes the verdict. |
| R45 | The outcome is `answered` when every claim is supported, `answered_with_unsupported_claims` when some are, `refused_all_claims_unsupported` when none are, and `refused_by_model` when the model's status is `insufficient_evidence`. Counts of claims by verdict are computed from the claim records. |

Applies [Provenance is presence checked by code, then support judged](<../../../../Documents/Projects/pattern library/patterns/presence-before-support.md>), [Anchor facts must survive verbatim](<../../../../Documents/Projects/pattern library/patterns/anchor-facts-verbatim-gate.md>), [Unevaluated ≠ pass](<../../../../Documents/Projects/pattern library/patterns/unevaluated-is-not-pass.md>), [Gating counts are derived, never typed](<../../../../Documents/Projects/pattern library/patterns/gating-counts-derived-not-typed.md>); [Provenance or it didn't happen](<../../../../Documents/Projects/pattern library/patterns/provenance-or-drop.md>) in its keep-and-flag form, [The pipeline stamps identity; the model never supplies it](<../../../../Documents/Projects/pattern library/patterns/pipeline-stamps-identity.md>) (the reply schema has no field for an id, a hash or a verdict); counters [A support verdict with no presence check behind it](<../../../../Documents/Projects/pattern library/anti-patterns/support-verdict-without-presence-check.md>), [Flat text search used as evidence](<../../../../Documents/Projects/pattern library/anti-patterns/grep-as-evidence.md>), [Empty or unparsed input passes every check](<../../../../Documents/Projects/pattern library/anti-patterns/vacuous-pass-on-empty-input.md>), [A response file not bound to the request that asked](<../../../../Documents/Projects/pattern library/anti-patterns/response-not-bound-to-request.md>) and [Fail-open verification](<../../../../Documents/Projects/pattern library/anti-patterns/fail-open-verification.md>).

### Record, front-end and command line

| # | Requirement |
|---|---|
| R46 | Every call to `answer_question` appends one `AnswerRecord` to `runs/answers.jsonl`, whatever the outcome. The record holds the question, plan, trace, pack summary, template version and hash, index fingerprint, model name, request hash, raw reply, checked claims, outcome, token counts and latency. |
| R47 | `AnswerRecord.config_fingerprint` is the SHA-256 of the template hash, index fingerprint, model name and retrieval and pack settings. |
| R48 | `read_records` raises `RecordCorrupt` with the line number on a line that is not a valid record. A missing file yields no records. |
| R49 | `POST /api/ask` with `{"question": …}` returns the `AnswerRecord` as JSON with status 200 for every outcome, including refusals and `error`. A body without a non-empty `question` returns 400. |
| R50 | `GET /api/passage/<id>` returns the passage, its filing's header fields including the SEC URL, and the passage before and after it. An unknown id returns 404. |
| R51 | `GET /` returns a page with a question input, a button that fills in the example question, and containers for the answer, the passage viewer and the trace. The page renders only from the `AnswerRecord` returned by `/api/ask`. |
| R52 | The page shows each claim with its verdict, shows unsupported claims marked as such and never styled as supported, shows warnings, and shows refusals and errors with their reason. |
| R53 | `python -m filingqa index` exits 0 on success, 1 on `BuildGateError`, 2 on `CorpusError`. `python -m filingqa ask "<question>"` prints the rendered answer and exits 0 for answered outcomes, 3 for refusals, 4 for `error`. `python -m filingqa serve` starts the front-end and exits 2 with the reason if the index is absent, stale or corrupt. |
| R54 | `python -m filingqa config` prints every setting with its value and where it came from (default, settings file, environment). The API key is printed as set or not set, never its value. |
| R55 | Each refusal guard is proven through the public entry point, not only in its own function: a stale index (R20) through `serve` and `ask`; an ambiguous plan and an empty pack (R36), a citation outside the pack (R41), a quote not in its passage (R42) and a company without a citation (R43) through `answer_question` with a fake model client. |

Applies [The record is the truth; the rendered file is derived](<../../../../Documents/Projects/pattern library/patterns/record-is-truth-render-is-derived.md>), [A verdict counts only for the exact content it judged](<../../../../Documents/Projects/pattern library/patterns/verdict-bound-to-exact-content.md>), [The eval path must equal the public call](<../../../../Documents/Projects/pattern library/patterns/eval-equals-public-api.md>); [Prove the guard is wired, not only correct](<../../../../Documents/Projects/pattern library/patterns/wired-not-just-correct-test.md>); counters [A check command whose verdict is only printed](<../../../../Documents/Projects/pattern library/anti-patterns/print-only-check-verdict.md>).

## 4. Files

```
filingqa/
  errors.py  settings.py  corpus.py  sections.py  chunks.py  embed.py  index.py
  plan.py  retrieve.py  pack.py  prompt.py  llm.py  checks.py  pipeline.py
  store.py  server.py  cli.py  __main__.py
  data/aliases.json  data/groups.json  data/section_intents.json  data/settings.toml
  prompts/answer.md
  web/index.html  web/app.js  web/app.css
tests/fixtures/section_calibration.json     (written with this design; 11 cases from 6 companies)
examples/ask_example.sh
pyproject.toml  README.md  .env.example
```

Dependencies: `numpy`, `fastembed`, `tiktoken`, `openai`, `pydantic`. Development: `pyright`, `ruff`. The server uses the standard library.

## 5. Interfaces

All record types are frozen pydantic models. `Path` is `pathlib.Path`; `date` is `datetime.date`.

### 5.1 `errors.py`

```python
class FilingQAError(Exception): ...
class ConfigError(FilingQAError): ...
class CorpusError(FilingQAError): ...
class BuildGateError(FilingQAError): ...        # .gate: str, .got: float, .needed: float
class IndexAbsent(FilingQAError): ...
class IndexStale(FilingQAError): ...
class IndexCorrupt(FilingQAError): ...
class PassageNotFound(FilingQAError): ...
class EmbedderError(FilingQAError): ...
class PackOverBudget(FilingQAError): ...
class TemplateError(FilingQAError): ...
class LLMError(FilingQAError): ...              # .kind: "auth"|"rate_limit"|"timeout"|"server"|"bad_response"
class AnswerFormatError(FilingQAError): ...
class RecordCorrupt(FilingQAError): ...         # .line: int
```

`TypeError`, `AttributeError`, `NameError` and `KeyError` are never caught; no function catches bare `Exception`.

### 5.2 `settings.py`

```python
class Setting(BaseModel): key: str; value: object; source: Literal["default", "file", "env"]
class Settings(BaseModel): ...   # typed fields for every key in data/settings.toml, plus answer_model, api_key_set
def load_settings(env: Mapping[str, str], settings_file: Path | None = None) -> Settings
def describe(settings: Settings) -> list[Setting]
def require_model_config(settings: Settings) -> None      # raises ConfigError
```

Environment keys: `OPENAI_API_KEY`, `FILINGQA_ANSWER_MODEL`, and `FILINGQA_<SECTION>_<KEY>` for any key in the settings file.

### 5.3 `corpus.py`

```python
class Filing(BaseModel):
    filing_id: str; file_name: str; file_sha256: str
    ticker: str; company: str; cik: str; form: Literal["10-K", "10-Q"]
    filing_date: date
    period_end: date | None; period_end_source: Literal["header", "cover_page", "unknown"]
    calendar_quarter: str | None
    source_url: str
    text: str                    # the whole decoded file
    body_start: int              # index into text where the body begins (after the preamble)
    preamble_chars: int | None
class RejectedFile(BaseModel): file_name: str; reason: Literal["no_separator", "missing_header_key", "bad_form", "no_accession", "not_utf8"]; detail: str
class LoadReport(BaseModel): loaded: list[str]; rejected: list[RejectedFile]
def load_corpus(corpus_dir: Path) -> tuple[list[Filing], LoadReport]
def corpus_hash(corpus_dir: Path) -> str
```

### 5.4 `sections.py` and `chunks.py`

```python
SectionKind = Literal["business", "risk_factors", "legal_proceedings", "mda", "market_risk",
                      "financial_statements", "controls", "other_item", "unknown"]
class Section(BaseModel):
    filing_id: str; kind: SectionKind; item_label: str | None
    char_start: int; char_end: int; method: Literal["item_heading", "none"]
def find_sections(filing: Filing) -> list[Section]

class Passage(BaseModel):
    passage_id: str; filing_id: str; section_kind: SectionKind; ordinal: int
    char_start: int; char_end: int; text: str; is_table: bool
def chunk_filing(filing: Filing, sections: Sequence[Section], settings: Settings) -> list[Passage]
```

### 5.5 `embed.py`

```python
class Embedder(Protocol):
    name: str; dim: int
    def embed(self, texts: Sequence[str]) -> NDArray[np.float32]: ...   # shape (len(texts), dim), rows of unit length
def local_embedder(settings: Settings, allow_download: bool) -> Embedder  # raises EmbedderError
```

`allow_download` is true only for `index`. With it false, a model that is not already on disk raises `EmbedderError` and no network request is made.

### 5.6 `index.py`

```python
class Company(BaseModel): ticker: str; name: str; cik: str
class FilingMeta(BaseModel): ...   # Filing without text, body_start
class Hit(BaseModel): passage_id: str; filing_id: str; rank: int; score: float
class BuildReport(BaseModel):
    fingerprint: str; filings: int; sections: int; passages: int
    section_coverage: dict[str, tuple[int, int]]      # "10-K/risk_factors" -> (found, total)
    load_report: LoadReport
def build_index(corpus_dir: Path, index_dir: Path, settings: Settings, embedder: Embedder) -> BuildReport
def open_index(index_dir: Path, corpus_dir: Path, settings: Settings) -> Index
class Index:
    fingerprint: str
    def companies(self) -> list[Company]
    def filings(self, ticker: str | None = None) -> list[FilingMeta]
    def passage(self, passage_id: str) -> Passage                  # raises PassageNotFound
    def neighbours(self, passage_id: str) -> tuple[Passage | None, Passage | None]
    def count_passages(self, filing_ids: Sequence[str], kinds: Sequence[SectionKind] | None) -> int
    def keyword_search(self, terms: Sequence[str], filing_ids: Sequence[str],
                       kinds: Sequence[SectionKind] | None, limit: int) -> list[Hit]
    def vector_search(self, vector: NDArray[np.float32], filing_ids: Sequence[str],
                      kinds: Sequence[SectionKind] | None, limit: int) -> list[Hit]
```

On disk: `index.sqlite` (tables `filings`, `sections`, `passages`, and a full-text table over passage text), `vectors.npy` with one row per passage in passage row order, and `index.json`.

### 5.7 `plan.py`

```python
class PeriodRule(BaseModel): kind: Literal["latest", "last_n_years", "year"]; n: int | None; year: int | None
class Ambiguity(BaseModel): phrase: str; candidates: list[str]
class QuestionPlan(BaseModel):
    question: str; status: Literal["ok", "ambiguous"]
    companies: list[str]; company_source: dict[str, str]; scope: Literal["named", "all"]
    period: PeriodRule; section_kinds: list[SectionKind]
    search_terms: list[str]; notes: list[str]; ambiguities: list[Ambiguity]
class Catalog(BaseModel): companies: list[Company]; aliases: dict[str, str]; groups: dict[str, list[str]]; section_intents: dict[str, list[SectionKind]]
def load_catalog(index: Index, data_dir: Path) -> Catalog     # raises ConfigError if an alias or group names a ticker not in the index
def plan_question(question: str, catalog: Catalog) -> QuestionPlan
```

### 5.8 `retrieve.py` and `pack.py`

```python
class SelectedPassage(BaseModel): passage_id: str; ticker: str; filing_id: str; fused_rank: int; keyword_rank: int | None; vector_rank: int | None
class CompanyTrace(BaseModel):
    ticker: str; filings_in_scope: int; passages_considered: int
    keyword_hits: int; vector_hits: int; selected: int; dropped_by_quota: int
    duplicates_removed: int; section_fallback: bool
class RetrievalResult(BaseModel): selected: list[SelectedPassage]; trace: list[CompanyTrace]
def retrieve(plan: QuestionPlan, index: Index, embedder: Embedder, settings: Settings) -> RetrievalResult

class PackedPassage(BaseModel): passage_id: str; position: int; tokens: int
class EvidencePack(BaseModel): passages: list[PackedPassage]; dropped_for_budget: list[str]; nonce: str; text: str; tokens: int
def build_pack(plan: QuestionPlan, result: RetrievalResult, index: Index, settings: Settings) -> EvidencePack   # raises PackOverBudget
```

### 5.9 `prompt.py`, `llm.py`, `checks.py`

```python
class PromptTemplate(BaseModel): version: str; sha256: str; instruction_count: int; text: str
def load_template(path: Path) -> PromptTemplate                 # raises TemplateError
class LLMRequest(BaseModel): model: str; instructions: str; input: str; output_schema: dict[str, object]; max_output_tokens: int
def render_request(template: PromptTemplate, plan: QuestionPlan, pack: EvidencePack, settings: Settings) -> LLMRequest
def request_bytes(request: LLMRequest) -> bytes

class LLMResponse(BaseModel): text: str; model_reported: str; input_tokens: int; output_tokens: int; latency_ms: int
class LLMClient(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse: ...  # one HTTP request; raises LLMError
def openai_client(settings: Settings, env: Mapping[str, str]) -> LLMClient
```

The model's reply, as a JSON schema enforced by the endpoint and re-validated here:

```python
class Citation(BaseModel): passage_id: str; quote: str
class Claim(BaseModel): text: str; companies: list[str]; kind: Literal["stated", "derived"]; citations: list[Citation]
class AnswerSection(BaseModel): heading: str; claims: list[Claim]
class ModelAnswer(BaseModel): status: Literal["answered", "insufficient_evidence"]; sections: list[AnswerSection]; gaps: list[str]

class ClaimCheck(BaseModel):
    verdict: Literal["supported", "unsupported"]
    reasons: list[Literal["no_citation", "citation_not_in_pack", "quote_not_found", "company_without_citation"]]
    warnings: list[Literal["figure_unverified", "derived_by_model"]]
class CheckedClaim(BaseModel): claim: Claim; check: ClaimCheck
class CheckedAnswer(BaseModel): status: str; sections: list[tuple[str, list[CheckedClaim]]]; gaps: list[str]; supported: int; unsupported: int
def parse_answer(text: str) -> ModelAnswer                       # raises AnswerFormatError
def check_answer(answer: ModelAnswer, pack: EvidencePack, index: Index) -> CheckedAnswer
```

### 5.10 `pipeline.py`, `store.py`, `server.py`

```python
Outcome = Literal["answered", "answered_with_unsupported_claims", "refused_by_model",
                  "refused_no_evidence", "refused_all_claims_unsupported",
                  "refused_ambiguous_question", "error"]
class Deps(BaseModel): index: Index; catalog: Catalog; embedder: Embedder; llm: LLMClient; template: PromptTemplate; settings: Settings; runs_dir: Path
class AnswerRecord(BaseModel): ...   # fields listed in R46 and R47, plus record_id, created_at, error_kind
def answer_question(question: str, deps: Deps) -> AnswerRecord
def append_record(record: AnswerRecord, runs_dir: Path) -> None
def read_records(runs_dir: Path) -> Iterator[AnswerRecord]      # raises RecordCorrupt
def make_server(deps: Deps, host: str, port: int) -> ThreadingHTTPServer
```

`answer_question` returns a record for every per-question failure (`LLMError`, `AnswerFormatError`, `PackOverBudget`, `EmbedderError`) with outcome `error` or a refusal. It lets programming errors propagate. It is the only entry point: the command line, the server and Design 2's harness all call it.

## 6. Seams

| # | Seam | Producer → consumer | Shape |
|---|---|---|---|
| S1 | Corpus files | file system → `load_corpus` | header lines, separator, body; `manifest.json` |
| S2 | Loaded filing | `load_corpus` → `find_sections`, `chunk_filing` | `Filing` |
| S3 | Sections | `find_sections` → `chunk_filing` | `list[Section]` tiling the body |
| S4 | Passages | `chunk_filing` → `build_index` | `list[Passage]` |
| S5 | Embedding model | `fastembed` and its model files → `Embedder` | float32 unit rows of `dim` |
| S6 | Index on disk | `build_index` → `open_index` | `index.sqlite`, `vectors.npy`, `index.json` |
| S7 | Catalog data | `data/*.json` and `Index.companies` → `load_catalog` | aliases, groups, section intents |
| S8 | Plan | `plan_question` → `retrieve`, `build_pack` | `QuestionPlan` |
| S9 | Retrieval result | `retrieve` → `build_pack` | `RetrievalResult` |
| S10 | Request | `render_request` → `LLMClient.complete` → the model endpoint | `LLMRequest`; one HTTP request |
| S11 | Reply | the model endpoint → `parse_answer` | untrusted JSON text |
| S12 | Checked answer | `check_answer` → `answer_question` | `CheckedAnswer` |
| S13 | Record file | `append_record` → `read_records` (and Design 2) | one JSON `AnswerRecord` per line |
| S14 | HTTP | `make_server` → the page's script | `AnswerRecord` JSON; passage JSON; status codes of R49–R50 |
| S15 | Configuration | environment and `settings.toml` → `load_settings` | typed `Settings` with a source per key |
| S16 | Command line | shell → `cli` | arguments and exit codes of R53 |

Applies [Seam test built from the emitted requests](<../../../../Documents/Projects/pattern library/patterns/seam-test-from-emitted-requests.md>); counters [Both ends of a seam tested, the seam itself not](<../../../../Documents/Projects/pattern library/anti-patterns/seam-untested-ends-tested.md>).

## 7. Base commit and scope

**Base commit.** To be created with the owner's go-ahead: `6a4b687` plus the accepted text-extraction code, the review files, this design, the calibration fixture and the ignore rules of A10. Its hash is recorded in `docs/build-log.md` at acceptance.

**Out of scope for this design:**

- The evaluation harness, its arms, scoring, gold data and robustness set (Design 2). This design's obligation to it is S13 and the single entry point in §5.10.
- Figures from SEC structured data, and growth rates computed by code (L3, L4). Until then a computed figure is labelled `derived_by_model` (R44).
- Any model call other than the answer request: no model-based question planning, reranking or judging.
- Follow-up questions, sign-in, and deployment.
- `scripts/`, `data/` and the 500-company catalog.
- The prompt iteration log, README, evaluation notes and slides, which are written documents, not built code. The log is `docs/prompt-log.md`, one entry per template hash.

## 8. Known limits

- A question about a company that is not in the corpus resolves to no company, searches everything, and relies on the model to refuse. Nothing mechanical catches a wrong answer there; Design 2 measures it.
- The library's entry on citing by id records that its measured citation rate held with one item per call. This design asks for many claims in one call, so the rate here is unmeasured until Design 2.
- The quote check proves a quotation is in the cited passage, not that the claim follows from it.
- JPMorgan's 10-K has an Item 7 heading that only points to page numbers; its management discussion sits under no item heading. R28's fallback covers it, and there is no calibration case for it.
- Sectioning thresholds in `settings.toml` are set from a trial rule, not a finished one. If the built rule cannot reach them, that comes back to the owner; it is not lowered in place (D30).
- The first index build downloads the embedding model from its public host. Asking a question does not.
