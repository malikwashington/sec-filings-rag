# Group 1 test map

| Requirement or section | What is asserted | Test (file::class::method) |
|---|---|---|
| S1 3.1 `Listing` | An empty listing is SHA-256 of no bytes. | tests/scripts/ingestion/check_extraction/test_listing.py::ListingTests::test_empty_listing_is_the_empty_sha256 |
| S1 3.1 `Listing.add` / `hexdigest` | Exact digest rule `accession + NUL + SHA-256(raw).digest()`, return value, running digest, and a fixed expected hexadecimal digest. | tests/scripts/ingestion/check_extraction/test_listing.py::ListingTests::test_add_hashes_accession_nul_and_raw_digest_in_call_order |
| S1 3.1 digest order | Reversing additions changes the digest. | tests/scripts/ingestion/check_extraction/test_listing.py::ListingTests::test_order_changes_the_digest |
| S1 3.1 `expected_accessions` | Exact sorted catalog/pin union, inclusion of a pinned-only accession, exclusion of filtered catalog rows, and exact page-path mapping. | tests/scripts/ingestion/check_extraction/test_listing.py::ExpectedAccessionsTests::test_order_is_catalog_union_pins_and_paths_cover_only_selected_catalog_rows |
| S1 3.1 `run_check` digest | Recorded digest equals an independent hashlib computation over both extraction files in visit order; completed unlimited run still passes. | tests/scripts/ingestion/check_extraction/test_listing.py::ExpectedAccessionsTests::test_run_check_records_the_hand_computed_digest |
| S1 3.2 `Measure` / `Unit` | Both dataclasses are frozen. | tests/filingqa/units/test_units.py::UnitBehaviourTests::test_measure_and_unit_are_frozen |
| S1 3.2 / L5 declarations | Exact `Unit` values for USD, a second prefix for the same namespace, divided USD/shares, arbitrary id `U_MS_USD`, and custom `USD`. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_declarations_aliases_divided_arbitrary_and_custom_measure |
| S1 3.2 / L5 namespace aliases | Two prefixes produce the identical expanded `Measure`. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_two_prefixes_for_one_namespace_resolve_to_the_same_measure |
| S1 3.2 measure ordering | Numerators and denominators are sorted by expanded measure; repeated USD measures remain repeated. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_measures_are_sorted_and_repeats_are_kept |
| S1 3.2 namespace scope | The same prefix resolves differently when rebound on the declaration in which it is used. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_prefixes_are_resolved_in_the_scope_of_the_measure |
| S1 3.2 / L5 missing declaration | No declarations returns `{}`; an undeclared figure unit id does not invent an entry. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_no_declarations_and_a_missing_declaration |
| S1 3.2 / L5 conflicting declaration | Same id with ISO USD and custom USD is conflicting and is not USD. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_conflicting_declarations_are_marked_and_are_not_usd |
| S1 3.2 duplicate declarations | Identical content written with two namespace aliases is one non-conflicting USD unit. | tests/filingqa/units/test_units.py::ReadUnitsTests::test_identical_duplicate_declarations_do_not_conflict |
| S1 3.2 `Unit.label()` | Exact display strings for one and repeated measures, multiplication, division, and an empty unit. | tests/filingqa/units/test_units.py::UnitBehaviourTests::test_label_joins_numerators_and_marks_the_denominator |
| S1 3.2 `Unit.is_usd()` | True only for one ISO4217 USD numerator, no denominator, and no conflict; custom namespace, case, repeats, division, conflict, and empty units are false. | tests/filingqa/units/test_units.py::UnitBehaviourTests::test_is_usd_requires_the_exact_measure_no_denominator_and_no_conflict |
| S1 3.3 schema | Every required table column is present; `passage_fts` is FTS5 and contains passage text. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_required_schema_columns_and_fts5 |
| S1 3.3 filing row | Exact accession, ticker, form, dates, amendment flag, SEC URL, page SHA-256, and extraction-file SHA-256. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_filing_metadata_and_both_pinned_digests |
| S1 3.3 `rebuild` / L2 / L3a | Rebuilt object equals both the extractor object and parsed JSON; its checker canonical digest equals the pin. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_rebuild_is_the_exact_parsed_input_and_has_the_pinned_reading_digest |
| L2 block and row preservation | Exact block order/boundaries/text, every table row including the empty row, and no invented cells for that row. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_block_boundaries_empty_row_cell_order_and_every_figure_occurrence_survive |
| L2 cell preservation | Exact block, row, physical position, spans, and text for every cell in page order. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_block_boundaries_empty_row_cell_order_and_every_figure_occurrence_survive |
| L2 figure preservation | Exact ordered figure occurrences and fields, including the hidden occurrence with null block/row/position; hidden figures can contribute facts. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_block_boundaries_empty_row_cell_order_and_every_figure_occurrence_survive |
| L2 / L3b original order | Canonically forgiven split prose and a reversed figure list are accepted by the real checker and rebuilt verbatim rather than normalized or rejected. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_canonical_equivalence_does_not_lose_original_prose_or_figure_order |
| S1 3.3 `open_store` | Reading works and an attempted write raises `sqlite3.OperationalError`. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_open_store_is_read_only |
| L1 partial-load allowlist | A whole-folder passing run loads only the explicitly allowed accession into every filing-scoped table; rebuild equals that filing's input. | tests/filingqa/store/test_store.py::SchemaAndRebuildTests::test_allowlist_loads_only_named_accessions_from_the_whole_checked_folder |
| L1 `no_passing_run` | Exact refusal for no run, non-completed status, `met` false, a limit, unchecked filings, and a non-matching extraction digest. | tests/filingqa/store/test_store.py::LoadGateTests::test_no_passing_run_refusals |
| L1 `pins_changed` | Exact refusal when the passing run's pin digest differs from the currently trusted table digest. | tests/filingqa/store/test_store.py::LoadGateTests::test_pins_changed_since_the_passing_run |
| S1 3.3 `not_in_listing` | Exact refusal for an allowlisted accession absent from the catalog scan. | tests/filingqa/store/test_store.py::LoadGateTests::test_allowlist_accession_outside_the_listing |
| S1 3.3 `empty_allowlist` | Exact refusal for `[]`. | tests/filingqa/store/test_store.py::LoadGateTests::test_empty_allowlist |
| L1 `page_changed` | Exact refusal when page bytes no longer have the pinned SHA-256. | tests/filingqa/store/test_store.py::LoadGateTests::test_page_changed_after_pinning |
| L3a `digest_mismatch` | Fault injection makes database readback return a changed value; the proof refuses it with exactly `digest_mismatch`. | tests/filingqa/store/test_store.py::LoadGateTests::test_canonical_digest_mismatch_is_digest_mismatch |
| L3b `order_mismatch` | Fault injection makes database readback split a prose block; the injected change is proved canonically invisible and refused with exactly `order_mismatch`. | tests/filingqa/store/test_store.py::LoadGateTests::test_canonical_equivalence_does_not_hide_ordered_input_mismatch |
| L8 atomic publication | Every refusal test proves no new `out` file; an existing file remains byte-for-byte unchanged after refusal. | tests/filingqa/store/test_store.py::LoadGateTests::test_refusal_does_not_replace_an_existing_store |
| L6 equal-figure grouping | Equal figures with different filing unit ids but the same resolved unit form one fact, with both ordinals and both original unit ids retained. | tests/filingqa/store/test_store.py::FactTests::test_equal_figures_with_alias_unit_ids_group_and_fact_id_uses_resolved_unit |
| L6 fact id formula | Exact `F-` plus first 16 lowercase hex characters of SHA-256 over the canonical six-element identity array; all stored fact fields are asserted. | tests/filingqa/store/test_store.py::FactTests::test_equal_figures_with_alias_unit_ids_group_and_fact_id_uses_resolved_unit |
| L6 conflicts | Different values in one group make one conflict row, retain both ordinals, and increment the report conflict count. | tests/filingqa/store/test_store.py::FactTests::test_different_values_in_one_group_make_one_conflicting_fact |
| L6 exclusions / L5 storage | Missing/conflicting units and skipped/undeclared-context figures remain figure rows but make no facts; a custom local USD unit is not discarded. | tests/filingqa/store/test_store.py::FactTests::test_skip_no_context_missing_unit_and_conflicting_unit_make_no_fact |
| L6 members in identity | Otherwise identical figures with empty and nonempty members are separate facts; members use canonical JSON. | tests/filingqa/store/test_store.py::FactTests::test_members_are_part_of_fact_identity_and_kept_as_canonical_json |
| L7 spans | Exact `instant`, `quarter` at 80 and 100 days, `year` at 350 and 380 days, and `other` at 79, 101, 349, and 381 days, with exact dates. | tests/filingqa/store/test_store.py::FactTests::test_span_rules_include_every_stated_boundary_and_instants |
| L8 report keys | Exact top-level key set. | tests/filingqa/store/test_store.py::LoadReportTests::test_report_keys_counts_size_units_and_store_fingerprint |
| L8 report values | Filing and conflict counts, non-negative seconds, exact output byte size, exact per-accession unit labels, and row counts matching every logical store table. | tests/filingqa/store/test_store.py::LoadReportTests::test_report_keys_counts_size_units_and_store_fingerprint |
| S1 3.3 `fingerprint` | SHA-256 of the actual store bytes, also equal to `store_sha256` in the report. | tests/filingqa/store/test_store.py::LoadReportTests::test_report_keys_counts_size_units_and_store_fingerprint |
| S1 4 extraction producer | Real `extract()` output has exactly `blocks`/`figures`, exact figure keys, values, order, visibility, empty row, and cell ownership. | tests/seams/extraction_store/test_front.py::ExtractionFrontTests::test_page_produces_the_exact_extraction_contract |
| S1 4 checked producer | Emitted JSON and gzip page round-trip; pin hashes are computed from those actual bytes. | tests/seams/extraction_store/test_front.py::ExtractionFrontTests::test_emitted_file_and_gzipped_page_are_what_the_checker_pins |
| S1 4 store consumer | The stated shape is accepted and exactly rebuilt. | tests/seams/extraction_store/test_back.py::StoreBackTests::test_accepts_the_stated_shape_and_rebuilds_it_exactly |
| S1 4 consumer refusals | Injected readback corruption changes cell text, drops a hidden occurrence, or changes prose boundaries; each is refused with the exact applicable proof code and no output. | tests/seams/extraction_store/test_back.py::StoreBackTests::test_refuses_corrupted_content_with_the_exact_proof_failure |
| S1 4 crossing | Actual output from two extracted pages passes the checker, loads together, and rebuilds exactly; hidden placement is checked after crossing. | tests/seams/extraction_store/test_seam.py::ExtractionStoreCrossingTests::test_actual_extractor_output_crosses_through_a_passing_check_into_the_store |

## Seams

| Seam | Front tests | Back tests | Crossing tests |
|---|---|---|---|
| `extraction_store` | `test_front.py::ExtractionFrontTests::test_page_produces_the_exact_extraction_contract`<br>`test_front.py::ExtractionFrontTests::test_emitted_file_and_gzipped_page_are_what_the_checker_pins` | `test_back.py::StoreBackTests::test_accepts_the_stated_shape_and_rebuilds_it_exactly`<br>`test_back.py::StoreBackTests::test_refuses_corrupted_content_with_the_exact_proof_failure` | `test_seam.py::ExtractionStoreCrossingTests::test_actual_extractor_output_crosses_through_a_passing_check_into_the_store` |

## Questions for the owner

1. **S1 3.2, conflicting declarations:** when two declarations conflict, which declaration's numerator and denominator, if either, should remain on `Unit`? The tests assert only `conflict=True` and `is_usd() is False`, because retaining either declaration's content is not specified.
2. **S1 3.3, load report:** is `filings_without_figures` a count or an ordered list of accessions? Its key is tested, but its value shape is not stated.
3. **S1 3.3, `meta`:** what are the exact keys for store version, extraction-folder digest, pins digest, and creation time, and what is the initial store-version value? Only the required `key`/`value` columns are tested.
4. **S1 3.3, malformed extraction input:** which listed refusal code covers invalid JSON or an extraction missing required keys? `digest_mismatch` covers a canonical reading mismatch and `order_mismatch` covers L3b, but neither expressly names malformed input. The seam's malformed-data cases therefore inject corrupted database readback and assert the two expressly assigned proof codes.

## Not covered here

- **S1 3.3 / L1, no extraction file is read twice:** explicitly skipped as requested. The digest and allowlist behavior are covered without counting reads.
- **L3 proof after a store has already been published:** there is no public revalidate interface accepting both a connection and the original parsed input. During `load`, the proofs are tested by replacing the public `rebuild` readback with corrupted results; no post-publication revalidation API is assumed.
- **The value of `filings_without_figures`:** awaiting the representation question above; only its required report key is covered.
- **Exact `meta` content:** awaiting the key/version question above.
- **Syntactically malformed JSON and missing-key extraction refusals:** awaiting the refusal-code question above.
- **L4 grid columns:** expressly outside S1 and not part of this task.
