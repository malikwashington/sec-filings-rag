"""Rebuild the store from SEC filings, in one command.

    rebuild.py --root DIR [--tickers T [T ...]] [--from-step STEP] [--dry-run]
               [--index] [--embedder NAME]

Runs, in order, each as the command it prints:

    catalog    build_catalog.py         DIR/data/catalog.sqlite
    fetch      fetch_filings.py         DIR/data/raw/filings (10-K and 10-Q main pages)
    extract    extract_filing.py        DIR/data/extractions/<accession>.json
    check      check_extraction.py      a run in DIR/data/check_extraction/runs.jsonl
    load       filingqa load            DIR/store.sqlite
    index      filingqa index           DIR/index.idx (paid; only with --index or a yes)
    digests    source_digests.py        DIR/store.sqlite.source-digests.json
    companies  build_companies.py       DIR/data/companies.json
    labels     metric_check.py labels   (a check against the committed known labels)

It stops at the first step that fails, says which, and exits with that step's
code. Run the same command again to carry on: a step whose output is already
complete is skipped, and the check, load, index and digests steps count as
complete only when their output was made from what the step before produced
(the same extractions, pins and store). The companies and labels steps take
seconds and always run.

--tickers builds part of the corpus: the companies in corpus/companies.json
that have one of the tickers, with every ticker they have. The catalog is
then built from DIR/data/rebuild/corpus.json, which holds just those
companies, so the catalog is the build's scope. A DIR whose catalog already
holds other companies is refused: use a new DIR.

The pins the check compares against are the committed ones. When DIR is not
the repository, audit/page_readings.jsonl and audit/pins.jsonl are copied to
DIR/audit; a DIR/audit that holds different files is refused.

--from-step STEP leaves the steps before STEP alone and runs STEP and every
step after it, complete or not.

--dry-run prints each step's command, or why it would be skipped, and writes
nothing.

Embedding is a paid Voyage call. Before the index step the estimated tokens
and cost are printed. The step runs with --index, or when you answer y at the
prompt; otherwise it is skipped and the steps after it still run.
--embedder fake builds an index with no network call, for tests.

Exit 0 when every step ran or was complete, otherwise the code of the step
that failed (2 for a refused DIR or bad arguments).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
for path in (str(SCRIPTS), str(REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

import build_catalog  # noqa: E402
import check_extraction  # noqa: E402
import fetch_filings  # noqa: E402

STEPS = ("catalog", "fetch", "extract", "check", "load", "index", "digests", "companies", "labels")
CORPUS = REPO / "corpus" / "companies.json"
PIN_FILES = ("page_readings.jsonl", "pins.jsonl")


class Refused(Exception):
    """The root cannot be used for this build."""


class Build:
    def __init__(self, root: Path, tickers: list[str] | None, embedder: str):
        self.root = root
        self.tickers = tickers
        self.embedder = embedder
        self.data = root / "data"
        self.catalog = self.data / "catalog.sqlite"
        self.extractions = self.data / "extractions"
        self.subset = self.data / "rebuild" / "corpus.json" if tickers else None
        self.audit = root / "audit"
        self.store = root / "store.sqlite"
        self.index = root / "index.idx"
        self.digests = Path(f"{self.store}.source-digests.json")
        self.companies = self.data / "companies.json"
        self.submissions = self.data / "raw" / "sec_submissions"

    # --- what the build covers -------------------------------------------------

    def corpus(self) -> dict:
        """The corpus file the catalog is built from: the committed one, or for
        --tickers the part of it holding those companies."""
        corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
        if self.tickers is None:
            return corpus
        wanted = set(self.tickers)
        companies = [c for c in corpus["companies"] if wanted & set(c["tickers"])]
        unknown = sorted(wanted - {t for c in companies for t in c["tickers"]})
        if unknown:
            raise Refused(f"not in corpus/companies.json: {', '.join(unknown)}")
        return {"about": f"Part of corpus/companies.json, written by scripts/rebuild.py for --tickers "
                         f"{' '.join(self.tickers)}.",
                "window": corpus["window"], "gics_source": corpus["gics_source"], "companies": companies}

    def ciks(self) -> set[int]:
        ciks = {int(c["cik"]) for c in self.corpus()["companies"]}
        # build_catalog.py adds a predecessor registrant under its own number.
        return ciks | {old for current, old in build_catalog.PREDECESSORS.items() if current in ciks}

    def catalog_ciks(self) -> set[int]:
        if not self.catalog.is_file():
            return set()
        with closing(sqlite3.connect(f"{self.catalog.resolve().as_uri()}?mode=ro", uri=True)) as db:
            try:
                return {cik for (cik,) in db.execute("SELECT cik FROM companies")}
            except sqlite3.OperationalError:
                return set()

    # --- before any step -------------------------------------------------------

    def refusals(self) -> list[str]:
        """Why this root cannot hold this build, if it cannot."""
        problems = []
        extra = self.catalog_ciks() - self.ciks()
        if extra:
            problems.append(f"{self.catalog} already holds {len(extra)} companies outside this build "
                            f"(CIK {', '.join(map(str, sorted(extra)[:5]))}{', ...' if len(extra) > 5 else ''}); "
                            f"use a new --root")
        if self.root.resolve() != REPO:
            for name in PIN_FILES:
                copy = self.audit / name
                if copy.exists() and copy.read_bytes() != (REPO / "audit" / name).read_bytes():
                    problems.append(f"{copy} is not the committed audit/{name}; the check compares against the "
                                    f"committed pins. Move it away or use a new --root")
        return problems

    def prepare(self, dry_run: bool) -> None:
        """Write the corpus part and copy the committed pins, as needed."""
        if self.subset is not None:
            text = json.dumps(self.corpus(), indent=1, ensure_ascii=False) + "\n"
            if not self.subset.is_file() or self.subset.read_text(encoding="utf-8") != text:
                say(f"{'would write' if dry_run else 'writing'} {self.subset}")
                if not dry_run:
                    self.subset.parent.mkdir(parents=True, exist_ok=True)
                    self.subset.write_text(text, encoding="utf-8")
        if self.root.resolve() != REPO:
            for name in PIN_FILES:
                if not (self.audit / name).exists():
                    say(f"{'would copy' if dry_run else 'copying'} audit/{name} to {self.audit / name}")
                    if not dry_run:
                        self.audit.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(REPO / "audit" / name, self.audit / name)

    # --- the commands ----------------------------------------------------------

    def command(self, step: str) -> list[str]:
        py = sys.executable
        root, catalog, store = str(self.root), str(self.catalog), str(self.store)
        if step == "catalog":
            return [py, "scripts/build_catalog.py", "--root", root,
                    *(["--corpus", str(self.subset)] if self.subset is not None else [])]
        if step == "fetch":
            return [py, "scripts/fetch_filings.py", "--root", root]
        if step == "extract":
            reuse = self.extractions.is_dir() and any(self.extractions.iterdir())
            return [py, "scripts/extract_filing.py", "--catalog", catalog, "--root", root,
                    "--out", str(self.extractions), *(["--reuse"] if reuse else [])]
        if step == "check":
            return [py, "scripts/check_extraction.py", "--extractions", str(self.extractions), "--root", root]
        if step == "load":
            return [py, "-m", "filingqa", "load", "--extractions", str(self.extractions), "--all",
                    "--out", store, "--root", root, "--progress"]
        if step == "index":
            return [py, "-m", "filingqa", "index", "--store", store, "--out", str(self.index),
                    "--embedder", self.embedder, "--progress"]
        if step == "digests":
            return [py, "scripts/source_digests.py", "--store", store, "--catalog", catalog, "--root", root]
        if step == "companies":
            return [py, "scripts/build_companies.py", "--catalog", catalog, "--submissions", str(self.submissions),
                    "--out", str(self.companies)]
        if step == "labels":
            return [py, "scripts/metric_check.py", "labels", "--store", store]
        raise ValueError(step)

    # --- is a step's output complete? -------------------------------------------
    # Each returns why the step can be skipped, or None when it must run.

    def complete(self, step: str) -> str | None:
        return getattr(self, f"_{step}_complete", lambda: None)()

    def _catalog_complete(self):
        missing = self.ciks() - self.catalog_ciks()
        if missing:
            return None
        return f"the catalog lists all {len(self.ciks())} companies"

    def _fetch_rows(self):
        """(filings still to fetch, main pages that failed), or None with no catalog."""
        if not self.catalog.is_file():
            return None
        with closing(sqlite3.connect(f"{self.catalog.resolve().as_uri()}?mode=ro", uri=True)) as db:
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
            columns = {row[1] for row in db.execute("PRAGMA table_info(filings)")}
            if "documents" not in tables or "index_status" not in columns:
                return None
            todo = fetch_filings.filings_to_do(db, fetch_filings.parse_args(["--root", str(self.root)]))
            failed = db.execute(
                "SELECT d.accession FROM documents d JOIN filings f USING (accession) "
                f"WHERE {fetch_filings.MAIN_PAGE} AND d.status = 'failed' "
                "AND f.form IN ('10-K', '10-Q') ORDER BY d.accession").fetchall()
        return todo, [accession for (accession,) in failed]

    def _fetch_complete(self):
        rows = self._fetch_rows()
        if rows is None or rows[0] or rows[1]:
            return None
        return "every 10-K and 10-Q main page is fetched"

    def pages(self) -> list[str]:
        """Accessions of the fetched main pages the extract and check steps cover."""
        if not self.catalog.is_file():
            return []
        check_extraction.use_root(self.root)
        return [accession for accession, _ in check_extraction.catalog_pages()]

    def _extract_complete(self):
        pages = self.pages()
        if not pages or any(not (self.extractions / f"{a}.json").is_file() for a in pages):
            return None
        return f"{len(pages)} extractions"

    def fingerprints(self) -> tuple[str, str | None]:
        """The extractions' listing digest as the check logs it and the loader
        compares it, and the SHA-256 of the pin table."""
        listing = check_extraction.Listing()
        for accession in self.pages():
            path = self.extractions / f"{accession}.json"
            if path.is_file():
                listing.add(accession, path.read_bytes())
        pins = self.audit / "page_readings.jsonl"
        return listing.hexdigest(), hashlib.sha256(pins.read_bytes()).hexdigest() if pins.is_file() else None

    def _check_complete(self):
        if self._extract_complete() is None:
            return None
        runs = self.data / "check_extraction" / "runs.jsonl"
        if not runs.is_file():
            return None
        extractions, pins = self.fingerprints()
        # The run store.load accepts: completed, whole, met, and of these extractions and pins.
        for line in reversed(runs.read_text(encoding="utf-8", errors="replace").splitlines()):
            try:
                run = json.loads(line)
            except ValueError:
                continue
            summary = run.get("summary") if isinstance(run, dict) else None
            if (run.get("status") == "completed" and "limit" in run and run["limit"] is None
                    and run.get("extractions_sha256") == extractions and run.get("pins_sha256") == pins
                    and isinstance(summary, dict) and summary.get("met") is True
                    and summary.get("unchecked") == 0):
                return f"run {run.get('run')} passed on these extractions"
        return None

    def store_meta(self) -> dict | None:
        if not self.store.is_file():
            return None
        try:
            with closing(sqlite3.connect(f"{self.store.resolve().as_uri()}?mode=ro", uri=True)) as db:
                return dict(db.execute("SELECT key, value FROM meta"))
        except sqlite3.Error:
            return None

    def _load_complete(self):
        meta = self.store_meta()
        if meta is None or self._extract_complete() is None:
            return None
        extractions, pins = self.fingerprints()
        if meta.get("extractions_sha256") == extractions and meta.get("pins_sha256") == pins:
            return "the store was loaded from these extractions and pins"
        return None

    def _index_complete(self):
        from filingqa import embed, index, store
        if not (self.index.is_file() and self.store.is_file()):
            return None
        try:
            # The index names the embedder as it calls itself: "fake" builds "fake-16".
            name = embed.load_embedder(self.embedder).name
            index.open_index(self.index, store.fingerprint(self.store), name).close()
        except (index.IndexMismatch, OSError, ValueError):
            return None
        return f"the index is finished, for this store and {self.embedder}"

    def _digests_complete(self):
        from filingqa import store
        if not (self.digests.is_file() and self.store.is_file()):
            return None
        try:
            written = json.loads(self.digests.read_text(encoding="utf-8")).get("store_sha256")
        except (ValueError, AttributeError):
            return None
        return "the digests are of this store" if written == store.fingerprint(self.store) else None

    def estimate(self) -> str:
        from filingqa import index
        from filingqa.record import embedding_cost_usd
        if not self.store.is_file():
            return "estimate: once the store is built"
        counts = index.estimate(self.store)
        cost = embedding_cost_usd(self.embedder, counts["estimated_tokens"])
        priced = f"about ${cost}" if cost is not None else f"no price for {self.embedder}"
        return (f"estimate: {counts['passages']:,} passages, {counts['characters']:,} characters, "
                f"about {counts['estimated_tokens']:,} tokens, {priced}")


def say(text: str) -> None:
    print(f"rebuild: {text}", flush=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, required=True, help="folder the build writes to")
    parser.add_argument("--tickers", nargs="+", help="build only these companies (commas also separate)")
    parser.add_argument("--from-step", choices=STEPS, help="run this step and every later one, complete or not")
    parser.add_argument("--dry-run", action="store_true", help="print the commands; write nothing")
    parser.add_argument("--index", action="store_true", help="run the paid index step without asking")
    parser.add_argument("--embedder", default="voyage-4-large",
                        help="embedder for the index step (default: voyage-4-large; 'fake' for tests)")
    args = parser.parse_args(argv)
    if args.tickers is not None:
        args.tickers = sorted({t.strip().upper() for item in args.tickers for t in item.split(",") if t.strip()})
        if not args.tickers:
            parser.error("--tickers needs at least one ticker")
    return args


def confirm(prompt: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    build = Build(args.root.resolve(), args.tickers, args.embedder)
    try:
        problems = build.refusals()
        if problems:
            for problem in problems:
                print(f"rebuild: refused: {problem}", file=sys.stderr)
            return 2
        build.prepare(args.dry_run)
    except Refused as refusal:
        print(f"rebuild: refused: {refusal}", file=sys.stderr)
        return 2

    first = STEPS.index(args.from_step) if args.from_step else 0
    for number, step in enumerate(STEPS, 1):
        label = f"[{number}/{len(STEPS)}] {step}"
        if number - 1 < first:
            say(f"{label}: not run (--from-step {args.from_step})")
            continue
        if args.from_step is None:
            done = build.complete(step)
            if done:
                say(f"{label}: complete, skipped ({done})")
                continue
        command = build.command(step)
        if step == "index":
            say(f"{label}: {build.estimate()}")
            if not args.index and (args.dry_run or not confirm(f"embed with {args.embedder}, a paid call?")):
                say(f"{label}: skipped; give --index to embed")
                say(f"{label}: would run: {shlex.join(command)}" if args.dry_run else
                    f"{label}: the command is: {shlex.join(command)}")
                continue
        if step == "fetch":
            rows = build._fetch_rows()
            if rows and rows[1]:
                # fetch_filings.py retries only pending pages; a failed one is set back to pending.
                say(f"{label}: {'would set' if args.dry_run else 'setting'} {len(rows[1])} failed main pages "
                    f"back to pending (first: {rows[1][0]})")
                if not args.dry_run:
                    with closing(sqlite3.connect(build.catalog)) as db, db:
                        db.execute("UPDATE documents AS d SET status = 'pending' "
                                   f"WHERE {fetch_filings.MAIN_PAGE} AND d.status = 'failed'")
        say(f"{label}: {'would run' if args.dry_run else 'running'}: {shlex.join(command)}")
        if args.dry_run:
            continue
        try:
            code = subprocess.run(command, cwd=REPO).returncode
        except KeyboardInterrupt:
            print(f"rebuild: stopped during {step} (interrupted)", file=sys.stderr)
            return 130
        if code != 0:
            hint = (" metric_check found labels not in filingqa/resources/known_labels.json; review them"
                    if step == "labels" else " Fix the cause and run the same command again; complete steps are skipped.")
            print(f"rebuild: stopped: step {step} failed with exit code {code}.{hint}\n"
                  f"rebuild: the command was: {shlex.join(command)}", file=sys.stderr)
            return code
    say("done" if not args.dry_run else "dry run: nothing written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
