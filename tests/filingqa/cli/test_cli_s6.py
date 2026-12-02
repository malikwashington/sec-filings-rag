"""S6 CLI contracts CL25 and CL26, exercised through cli.main."""
import builtins
import gzip
import hashlib
import inspect
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.request
from contextlib import chdir, redirect_stderr, redirect_stdout
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

CONTACT = "filings-reader@example.invalid"
CONTACT_ERROR = "set SEC_CONTACT to a contact email; the SEC refuses undeclared clients"
NO_FETCH_TIME = "fetch time was not recorded when this corpus was fetched"
LIVE_ENV = {"OPENAI_API_KEY": "sk-made-up-s6-key", "FILINGQA_TOKEN": "made-up-s6-token"}
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/"
ACCESSIONS = ("0000950170-23-000078", "0000950170-22-000016", "0000950170-24-000010")
PAGE = b"<html>original\x00\xff\r\n</html>"
OTHER_PAGE = b"<html>other filing\r\n</html>"
CHANGED = b"<html>changed filing\n</html>"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(accession, page, filename, cik="2488"):
    return {
        "accession": accession, "document_sha256": digest(page),
        "document_canonical_sha256": digest(page),
        "sec_url": f"{ARCHIVE}{cik}/{accession.replace('-', '')}/{filename}",
        "extraction_sha256": "e" * 64, "fetched_at": None, "fetched_at_basis": None,
        "errors": {"fetched_at": NO_FETCH_TIME},
    }


class CommandCase(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.folder))
        self.enterContext(patch.object(os, "environ", {}))
        # Check calls after main returns too: verification may catch transport exceptions.
        self.opener = Mock(side_effect=AssertionError("unexpected network access"))
        for owner, name in ((urllib.request, "urlopen"), (urllib.request.OpenerDirector, "open"),
                            (socket, "create_connection"), (socket, "getaddrinfo"),
                            (socket.socket, "connect"), (socket.socket, "connect_ex")):
            self.enterContext(patch.object(owner, name, self.opener))
        self.addCleanup(self.opener.assert_not_called)

    def invoke(self, *args):
        from filingqa import cli

        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(list(args))
        return status, stdout.getvalue(), stderr.getvalue()


class AskSettingsTests(CommandCase):
    def use_s3_instructions(self):
        """Exercise CL20's S3 fallback so each mode has one exact version and prompt."""
        import filingqa

        installed = Path(filingqa.__file__).parent
        package = shutil.copytree(installed, self.folder / "filingqa",
                                  ignore=shutil.ignore_patterns(".env*", "__pycache__", "*.pyc"))
        path = package / "resources/instructions.json"
        versions = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({key: versions[key] for key in ("s3-1", "s3-1r")}), encoding="utf-8")

        def pop_package():
            return {name: sys.modules.pop(name) for name in tuple(sys.modules)
                    if name == "filingqa" or name.startswith("filingqa.")}

        paths = [str(self.folder), str(installed.parent / "scripts"), *sys.path]
        self.enterContext(patch.object(sys, "path", paths))
        original = pop_package()

        def restore_package():
            pop_package()
            sys.modules.update(original)

        self.addCleanup(restore_package)

    def ask_arguments(self, *options, command="ask"):
        from filingqa import ask

        answer = {"status": "ok", "question_id": "q-test", "outcome": "answered"}
        common = ["--store", "store.sqlite", "--ledger", "ledger.sqlite", "--records", "records",
                  "--mcp-url", "http://127.0.0.1:9/mcp"]
        question = "What was annual revenue?"
        with patch.object(ask, "ask", autospec=True, return_value=answer) as run:
            if command == "serve-page":
                from filingqa import asker, server_http
                from filingqa.tools import Scope

                # Invoke the callback given to the page's asker synchronously.
                with patch.object(asker, "Asker", side_effect=lambda run, **kw: run), \
                        patch.object(server_http, "build_app", autospec=True) as build, \
                        patch("filingqa.standin.run_calls", return_value=[]), patch("uvicorn.run"):
                    status, _, stderr = self.invoke(command, "--port", "8000", *common, *options)
                self.assertEqual((status, stderr), (0, "company table not loaded: unable to open database file\n"))
                page = inspect.signature(server_http.build_app).bind(*build.call_args.args, **build.call_args.kwargs)
                page.arguments["asker"](question, Scope(("MCD",), ("10-K",)), "submission")
            else:
                status, _, stderr = self.invoke(command, "--question", question, *common, *options)
                self.assertEqual((status, stderr), (0, ""))
        run.assert_called_once()
        return inspect.signature(run).bind(*run.call_args.args, **run.call_args.kwargs).arguments

    def check_live(self, mode, *, capped, budget=12, all_words=False, fallback=False, command="ask"):
        if fallback:
            self.use_s3_instructions()
        from filingqa import cli, openai_provider, retrieve_first, store

        os.environ.update(LIVE_ENV)
        options = ["--mode", mode, "--model", "fixture-model",
                   "--max-tool-calls", str(budget), "--max-result-chars", "9100"]
        if command == "ask":
            options.extend(["--tickers", "MCD"])
        if not capped:
            options.append("--no-output-cap")
        if all_words:
            options.append("--all-words")
        with patch.object(openai_provider, "OpenAIProvider", autospec=True) as adapter, \
                patch.object(retrieve_first, "RetrieveFirstProvider", autospec=True) as wrapper:
            adapter.return_value.last_error = None
            call = self.ask_arguments(*options, command=command)

        settings = call["settings"]
        self.assertIn("ask_mode", settings.keys())
        self.assertEqual(settings["ask_mode"], mode)
        adapter.assert_called_once()
        extra = inspect.signature(openai_provider.OpenAIProvider).bind(
            *adapter.call_args.args, **adapter.call_args.kwargs).arguments["extra"]
        expected = {"parallel_tool_calls": False, "reasoning": {"effort": "medium"}}
        if mode == "loop":
            expected["max_tool_calls"] = budget + 4
        if capped:
            expected["max_output_tokens"] = 8000
        self.assertEqual(extra, expected)
        self.assertIs(extra["parallel_tool_calls"], False)
        self.assertEqual(settings["provider_extra"], extra)
        self.assertIsNot(settings["provider_extra"], extra)
        self.assertIs(settings["provider_extra"]["parallel_tool_calls"], False)
        if mode == "loop":
            self.assertIs(call["provider"], adapter.return_value)
            self.assertIsNone(settings["retrieve"])
        else:
            wrapper.assert_called_once()
            self.assertIs(call["provider"], wrapper.return_value)
            given = inspect.signature(retrieve_first.RetrieveFirstProvider).bind(
                *wrapper.call_args.args, **wrapper.call_args.kwargs)
            given.apply_defaults()
            self.assertIs(given.arguments["inner"], adapter.return_value)
            retrieval = settings["retrieve"]
            self.assertEqual(retrieval, {"max_calls": min(8, budget), "all_words": all_words})
            self.assertIs(type(retrieval["max_calls"]), int)
            self.assertIs(retrieval["all_words"], all_words)
            self.assertEqual(retrieval, {key: given.arguments[key] for key in ("max_calls", "all_words")})

        resources = Path(cli.__file__).with_name("resources")
        versions = json.loads((resources / "instructions.json").read_text(encoding="utf-8"))
        metrics = json.loads((resources / "metrics.json").read_text(encoding="utf-8"))
        version = ("s3-1" if fallback else "s8-1") + ("r" if mode == "retrieve" else "")
        self.assertEqual(settings["instructions_version"], version)
        entry = versions[version]
        prompt = entry["text"].replace("{metrics}", ", ".join(metrics)).replace("{max_tool_calls}", str(budget))
        self.assertEqual(settings["instructions"], prompt)
        self.assertEqual(settings["reply_schema"], openai_provider.live_reply_schema())
        self.assertIs(settings["scope_in_input"], True)
        self.assertIs(settings["fingerprint"], store.cached_fingerprint)
        self.assertEqual(settings["model"], "fixture-model")
        self.assertEqual(settings["key_ttl_seconds"], 300)
        for key, value in (("max_tool_calls", budget), ("max_result_chars", 9100)):
            self.assertIs(type(settings[key]), int)
            self.assertEqual(settings[key], value)
        for secret in LIVE_ENV.values():
            self.assertNotIn(secret, repr(settings))

    def test_loop_with_cap(self):
        self.check_live("loop", capped=True)

    def test_loop_without_cap(self):
        self.check_live("loop", capped=False, fallback=True)

    def test_retrieve_with_cap(self):
        self.check_live("retrieve", capped=True)

    def test_retrieve_without_cap(self):
        self.check_live("retrieve", capped=False, budget=5, all_words=True, fallback=True)

    def test_retrieve_all_words_with_cap(self):
        self.check_live("retrieve", capped=True, all_words=True)

    def test_serve_page_loop(self):
        self.check_live("loop", capped=True, command="serve-page")

    def test_serve_page_retrieve(self):
        self.check_live("retrieve", capped=True, command="serve-page")

    def test_script_settings(self):
        os.environ["FILINGQA_TOKEN"] = LIVE_ENV["FILINGQA_TOKEN"]
        script = self.folder / "script.json"
        script.write_text(json.dumps({"calls": [], "reply": {"sections": [], "not_found": []}}), encoding="utf-8")
        call = self.ask_arguments("--script", str(script))
        self.assertEqual(call["settings"], {
            "ask_mode": "script", "provider_extra": None, "retrieve": None,
            "instructions_version": "s1-1", "model": "stand-in", "key_ttl_seconds": 300,
            "max_tool_calls": 8, "max_result_chars": 24000,
        })


class VerifySourceTests(CommandCase):
    def setUp(self):
        # Its default opener is bound at import. Keep mocks out of that shared default.
        if find_spec("filingqa.verify") is not None:
            import_module("filingqa.verify")
        super().setUp()
        self.record = self.folder / "records" / "q-test.json"
        self.record.parent.mkdir()
        self.archive = self.folder / "raw"
        self.archive.mkdir()
        self.first = source(ACCESSIONS[0], PAGE, "annual.htm")
        self.second = source(ACCESSIONS[1], OTHER_PAGE, "quarter.htm", cik="7890")
        self.third = source(ACCESSIONS[2], PAGE, "missing.htm")
        self.write_sources(self.first, self.second)

    def write_sources(self, *sources):
        value = {"provenance": {"v": 1, "setup": {"fingerprint": None, "parts": {},
                 "errors": {"setup": "not given to build_record"}}, "sources": list(sources)}}
        self.record.write_text(json.dumps(value), encoding="utf-8")

    def local_copy(self, item, data, *, compressed=False):
        cik, _, filename = item["sec_url"].removeprefix(ARCHIVE).split("/")
        path = self.archive / cik / item["accession"] / (filename + ".gz" if compressed else filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(data) if compressed else data)

    def replace_reader(self, name, read):
        self.assertIsNotNone(find_spec("filingqa.verify"), "verify-source requires the filingqa.verify readers")
        from filingqa import cli, verify

        original = getattr(verify, name)
        factory = Mock(spec=original, return_value=read)
        if getattr(cli, name, None) is original:
            self.enterContext(patch.object(cli, name, factory))
        self.enterContext(patch.object(verify, name, factory))
        return factory

    def verify(self, *, offline=True):
        options = ["--offline", str(self.archive)] if offline else []
        return self.invoke("verify-source", "--record", str(self.record), *options)

    def test_plain_and_gzip_match(self):
        """DELIBERATE PIN. Both tag-free copies match their recorded digests."""
        os.environ["SEC_CONTACT"] = CONTACT
        online = self.replace_reader("sec_reader", Mock(side_effect=[PAGE, OTHER_PAGE]))
        self.local_copy(self.first, PAGE)
        self.local_copy(self.second, OTHER_PAGE, compressed=True)
        self.assertEqual(self.verify(), (0, f"match {ACCESSIONS[0]} {digest(PAGE)}\n"
                                       f"match {ACCESSIONS[1]} {digest(OTHER_PAGE)}\n"
                                       "2 filings: 2 match, 0 mismatch, 0 not checked\n", ""))
        online.assert_not_called()

    def test_changed_plain_file_takes_precedence_over_matching_gzip(self):
        """DELIBERATE PIN. The changed tag-free file mismatches both recorded digests."""
        self.write_sources(self.first)
        self.local_copy(self.first, PAGE, compressed=True)
        self.local_copy(self.first, CHANGED)
        self.assertEqual(self.verify(), (1, f"mismatch {ACCESSIONS[0]} expected {digest(PAGE)} got {digest(CHANGED)}\n"
                                       "1 filings: 0 match, 1 mismatch, 0 not checked\n", ""))

    def test_mismatch_wins_over_missing(self):
        """DELIBERATE PIN. Equal fixture digests preserve the match and mismatch lines."""
        self.write_sources(self.first, self.second, self.third)
        self.local_copy(self.first, PAGE)
        self.local_copy(self.second, CHANGED, compressed=True)
        self.assertEqual(self.verify(), (1, f"match {ACCESSIONS[0]} {digest(PAGE)}\n"
                                       f"mismatch {ACCESSIONS[1]} expected {digest(OTHER_PAGE)} got {digest(CHANGED)}\n"
                                       f"not checked {ACCESSIONS[2]} no local copy\n"
                                       "3 filings: 1 match, 1 mismatch, 1 not checked\n", ""))

    def test_missing_copy_exits_two(self):
        """DELIBERATE PIN. The available tag-free copy matches either recorded digest."""
        # Both near misses contain the expected bytes, but neither is the named document.
        for cik, filename in (("7890", "annual.htm"), ("2488", "another.htm")):
            decoy = self.archive / cik / ACCESSIONS[0] / filename
            decoy.parent.mkdir(parents=True)
            decoy.write_bytes(PAGE)
        self.local_copy(self.second, OTHER_PAGE, compressed=True)
        self.assertEqual(self.verify(), (2, f"not checked {ACCESSIONS[0]} no local copy\n"
                                       f"match {ACCESSIONS[1]} {digest(OTHER_PAGE)}\n"
                                       "2 filings: 1 match, 0 mismatch, 1 not checked\n", ""))

    def test_empty_sources(self):
        self.write_sources()
        self.assertEqual(self.verify(), (2, "0 filings: 0 match, 0 mismatch, 0 not checked\n", ""))

    def test_contact_unset_or_empty(self):
        for contact in (None, ""):
            with self.subTest(contact=contact):
                if contact is not None:
                    os.environ["SEC_CONTACT"] = contact
                self.assertEqual(self.verify(offline=False), (2, "", CONTACT_ERROR + "\n"))
                self.opener.assert_not_called()

    def test_dotenv_is_never_opened(self):
        import filingqa

        (self.folder / ".env").write_text(f"SEC_CONTACT={CONTACT}\n", encoding="utf-8")
        attempts = []

        def guarded(open_file):
            def check(path, *args, **kwargs):
                if not isinstance(path, int) and os.path.basename(os.fsdecode(path)) == ".env":
                    attempts.append(path)
                    raise AssertionError("attempted to open .env")
                return open_file(path, *args, **kwargs)
            return check

        for module in (builtins, io, os):
            self.enterContext(patch.object(module, "open", guarded(module.open)))
        # A default dotenv loader can search from the module's directory instead of cwd.
        dotenv = ModuleType("dotenv")
        dotenv.load_dotenv = Mock()
        dotenv.dotenv_values = Mock(return_value={"SEC_CONTACT": CONTACT})
        with patch.dict(sys.modules, {"dotenv": dotenv}), patch.object(filingqa, "cli", None, create=True):
            sys.modules.pop("filingqa.cli", None)
            import_module("filingqa.cli")
            self.assertEqual(self.verify(offline=False), (2, "", CONTACT_ERROR + "\n"))
        dotenv.load_dotenv.assert_not_called()
        dotenv.dotenv_values.assert_not_called()
        self.assertEqual(attempts, [])

    def test_online_mismatch_uses_downloaded_bytes(self):
        """DELIBERATE PIN. Both fields give the same expected digest to the reader."""
        os.environ["SEC_CONTACT"] = CONTACT
        self.write_sources(self.first)
        read = Mock(return_value=CHANGED)
        factory = self.replace_reader("sec_reader", read)
        self.assertEqual(self.verify(offline=False), (1,
            f"mismatch {ACCESSIONS[0]} expected {digest(PAGE)} got {digest(CHANGED)}\n"
            "1 filings: 0 match, 1 mismatch, 0 not checked\n", ""))
        factory.assert_called_once_with(CONTACT)
        read.assert_called_once_with({"sec_url": self.first["sec_url"], "accession": ACCESSIONS[0],
                                      "expected": digest(PAGE), "reason": None})

    def test_online_read_failure_keeps_the_reason_and_next_match(self):
        """DELIBERATE PIN. The second tag-free response matches either recorded digest."""
        os.environ["SEC_CONTACT"] = CONTACT
        read = Mock(side_effect=[LookupError("HTTP 503 from SEC"), OTHER_PAGE])
        self.replace_reader("sec_reader", read)
        self.assertEqual(self.verify(offline=False), (2,
            f"not checked {ACCESSIONS[0]} HTTP 503 from SEC\n"
            f"match {ACCESSIONS[1]} {digest(OTHER_PAGE)}\n"
            "2 filings: 1 match, 0 mismatch, 1 not checked\n", ""))
        self.assertEqual([c.args[0]["sec_url"] for c in read.call_args_list],
                         [self.first["sec_url"], self.second["sec_url"]])

    def watch_document_reads(self):
        os.environ["SEC_CONTACT"] = CONTACT
        read = Mock(return_value=PAGE)
        self.replace_reader("sec_reader", read)
        self.replace_reader("local_reader", read)
        return read

    def check_skipped_source(self, reason, read):
        self.write_sources(self.first)
        for offline in (False, True):
            with self.subTest(offline=offline):
                self.assertEqual(self.verify(offline=offline), (2,
                    f"not checked {ACCESSIONS[0]} {reason}\n"
                    "1 filings: 0 match, 0 mismatch, 1 not checked\n", ""))
                read.assert_not_called()

    def test_no_document_digest_skips_read(self):
        self.first["document_sha256"] = None
        self.first["document_canonical_sha256"] = None
        self.check_skipped_source("no canonical digest recorded", self.watch_document_reads())

    def test_only_https_sec_archive_addresses_are_read(self):
        """DELIBERATE PIN. With both digests present, the archive-address refusal still applies."""
        tail = self.first["sec_url"].removeprefix(ARCHIVE)
        read = self.watch_document_reads()
        for prefix in ("https://example.invalid/Archives/edgar/data/",
                       "https://www.sec.gov.attacker.example/Archives/edgar/data/",
                       "https://notsec.gov/Archives/edgar/data/",
                       "http://www.sec.gov/Archives/edgar/data/",
                       "https://www.sec.gov/cgi-bin/"):
            with self.subTest(prefix=prefix):
                self.first["sec_url"] = prefix + tail
                self.check_skipped_source("not an SEC archive address", read)

    def test_unreadable_record(self):
        self.record.unlink()
        with self.assertRaises(FileNotFoundError) as missing:
            self.record.read_bytes()
        code, stdout, stderr = self.verify()
        self.assertEqual((code, stdout), (2, ""), stderr)
        self.assertIn(missing.exception.strerror, stderr)

    def test_malformed_json(self):
        self.record.write_text('{"provenance":', encoding="utf-8")
        code, stdout, stderr = self.verify()
        self.assertEqual((code, stdout), (2, ""), stderr)
        self.assertRegex(stderr, r"(?i)expect(?:ing|ed) (?:a )?value|unexpected (?:end|EOF)|"
                                 r"(?:invalid|malformed|incomplete|parse|decode) JSON|JSON (?:pars|decod|syntax)")

    def test_absent_or_null_provenance(self):
        for value in ({}, {"provenance": None}, [], "text"):
            with self.subTest(record=value):
                self.record.write_text(json.dumps(value), encoding="utf-8")
                code, stdout, stderr = self.verify()
                self.assertEqual((code, stdout), (2, ""), stderr)
                self.assertIn("the record has no provenance", stderr)
