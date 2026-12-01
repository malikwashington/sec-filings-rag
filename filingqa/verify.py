def targets(record) -> list:
    if not isinstance(record, dict) or record.get("provenance") is None:
        raise ValueError("the record has no provenance")

    result = []
    for source in record["provenance"]["sources"]:
        sec_url = source["sec_url"]
        expected = source["document_sha256"]
        reason = None
        if expected is None:
            reason = "no document digest"
        elif not isinstance(sec_url, str) or not sec_url.startswith(
            "https://www.sec.gov/Archives/edgar/data/"
        ):
            reason = "not an SEC archive address"
        result.append({
            "accession": source["accession"],
            "sec_url": sec_url,
            "expected": expected,
            "reason": reason,
        })
    return result
