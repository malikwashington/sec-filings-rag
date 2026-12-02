"""S8 CLI contracts at the ask, workflow and server boundaries (CL28, CL29, CL33, CL30)."""
import builtins
import inspect
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from collections.abc import Mapping
from contextlib import chdir, redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import create_autospec, patch

import filingqa
from tests.support.s1b import build_store, filing

PACKAGE = Path(filingqa.__file__).resolve().parent
OPENAI_KEY = "sk-offline-answer-fixture"
ANTHROPIC_KEY = "sk-ant-offline-helper-fixture"
OPUS = "claude-opus-5-5"
STEPS = ("needs", "judge", "enough")
# DELIBERATE PIN on builds with WJ2. Both workflow settings carry these bounds.
BOUNDS = {"companies": 8, "per_company": 6, "rounds": 2, "seconds": 60, "cost_usd": "0.75",
          "needs_per_company": 4, "candidate_searches": 3}
QUESTION = "Which companies discussed shipping costs?"
RECORD = {"question_id": "q-fixture", "status": "ok", "outcome": "answered", "failure": None}


def load(store_path=None, companies_path=None, aliases_path=None):
    """Signature of CO1, also used before the companies module exists."""


def helper_call(model, system, user, schema, *, api_key, effort="low", max_tokens=2000,
                timeout=60.0, price=None, transport=None, clock=None):
    """AN1 signature, including its optional transport and clock."""


def mcp_app(store_path, ledger, bearer_token, clock=None, settings=None, index_path=None,
            companies=None, soft_stop=False, quota=False):
    """MC12 extends the six existing positions."""


def clear_package():
    return {k: sys.modules.pop(k) for k in tuple(sys.modules)
            if k == "filingqa" or k.startswith("filingqa.")}


def guard_open(opener, attempts):
    def guarded(*args, **kwargs):
        path = args[0] if args else kwargs.get("file", kwargs.get("path"))
        if isinstance(path, (str, bytes, os.PathLike)) and Path(os.fsdecode(path)).name.startswith(".env"):
            attempts.append(os.fsdecode(path))
            raise AssertionError("attempted to open an environment file")
        return opener(*args, **kwargs)
    return guarded


def bound_arguments(recorder, call):
    bound = inspect.signature(recorder).bind(*call.args, **call.kwargs)
    bound.apply_defaults()
    return bound.arguments


class CommandCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(os, "environ", {
            "OPENAI_API_KEY": OPENAI_KEY, "ANTHROPIC_API_KEY": ANTHROPIC_KEY,
            "FILINGQA_TOKEN": "offline-bearer-fixture",
        }))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.folder))
        self.store = build_store(self.folder / "corpus.sqlite", [
            filing("0000063908-26-000011", "MCD", "10-K", "2026-02-20", ["Shipping costs fell."])
        ])
        self.files = (self.folder / "fixture-catalog.json", self.folder / "fixture-aliases.json")
        self.flags = ["--companies", str(self.files[0]), "--company-aliases", str(self.files[1])]
        self.common = ["--store", str(self.store), "--ledger", str(self.folder / "ledger.sqlite")]
        self.live = [*self.common, "--records", str(self.folder / "records"),
                     "--mcp-url", "http://127.0.0.1:9/mcp"]

        # A fresh import sees the fixture even if resources or adapters are bound at import time.
        package = shutil.copytree(PACKAGE, self.folder / "filingqa",
                                  ignore=shutil.ignore_patterns(".env*", "__pycache__", "*.pyc"))
        self.resources = package / "resources"
        old = clear_package()

        def restore():
            clear_package()
            sys.modules.update(old)

        self.addCleanup(restore)
        self.enterContext(patch.object(sys, "path", [str(self.folder), *sys.path]))
        attempts = []
        self.addCleanup(self.assertEqual, attempts, [], "environment file access")
        for target in (builtins, io, os):
            self.enterContext(patch.object(target, "open", guard_open(target.open, attempts)))
        for name in ("connect", "connect_ex"):
            self.enterContext(patch.object(socket.socket, name, side_effect=AssertionError("unexpected network")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("unexpected DNS")))

    def module(self, name):
        """Supply only the missing S8 collaborator when exercising a pre-S8 CLI."""
        fullname = "filingqa." + name
        try:
            return import_module(fullname)
        except ModuleNotFoundError as error:
            if error.name != fullname:
                raise
        module = ModuleType(fullname)
        sys.modules[fullname] = module
        setattr(import_module("filingqa"), name, module)
        return module

    def install_recorders(self, *, inject_helper=False):
        self.table = SimpleNamespace(sha256=sha256(b"fixture companies and aliases").hexdigest())
        self.load = create_autospec(load, return_value=self.table)
        self.enterContext(patch.object(self.module("companies"), "load", self.load, create=True))
        self.inject_helper = inject_helper
        if inject_helper:
            self.helper = create_autospec(helper_call, return_value={
                "status": "ok", "value": {}, "usage": {}, "cost_usd": "0.0000", "seconds": 0, "reason": None,
            })
            self.enterContext(patch.object(self.module("anthropic_client"), "call", self.helper, create=True))
        from filingqa import ask, asker, openai_provider, retrieve_first, server_http, server_mcp

        self.ask = self.enterContext(patch.object(ask, "ask", autospec=True, return_value=RECORD))
        self.adapter = self.enterContext(patch.object(openai_provider, "OpenAIProvider", autospec=True))
        self.adapter.return_value.last_error = None

        # W14 calls the third parameter judge_client. RF7 calls it helpers.
        def workflow(inner, table, helpers=None, settings=None, *, judge_client=None):
            return SimpleNamespace(inner=inner, table=table, client=helpers if helpers is not None else judge_client,
                                   settings=settings)

        self.enterContext(patch.object(retrieve_first, "WorkflowProvider", workflow, create=True))
        self.enterContext(patch.object(asker, "Asker", side_effect=lambda run, **kw: run))
        self.page = self.enterContext(patch.object(server_http, "build_app", autospec=True))
        self.mcp = create_autospec(mcp_app)
        self.enterContext(patch.object(server_mcp, "build_app", self.mcp))
        self.serve = self.enterContext(patch("uvicorn.run", autospec=True))
        from filingqa import cli
        self.cli = cli

    def invoke(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            if self.inject_helper and "helper_call" in inspect.signature(self.cli.main).parameters:
                status = self.cli.main(argv, helper_call=self.helper)
            else:
                status = self.cli.main(argv)
        self.assertEqual(status, 0, stderr.getvalue())
        for secret in (OPENAI_KEY, ANTHROPIC_KEY):
            self.assertNotIn(secret, stdout.getvalue() + stderr.getvalue())
        return json.loads(stdout.getvalue()), stderr.getvalue()

    def question(self, mode, *flags):
        before = self.ask.call_count
        _, err = self.invoke(["ask", *self.live, "--mode", mode, "--question", QUESTION, *flags])
        self.assertEqual(self.ask.call_count, before + 1)
        return bound_arguments(self.ask, self.ask.call_args), err

    def page_asker(self, mode, *flags):
        with patch.object(self.module("standin"), "run_calls", return_value=[]):
            _, err = self.invoke(["serve-page", *self.live, "--port", "8080", "--mode", mode, *flags])
        return bound_arguments(self.page, self.page.call_args)["asker"], err

    def page_question(self, run, index, tickers=()):
        from filingqa.tools import Scope

        before = self.ask.call_count
        run(f"Market question {index}?", Scope(tickers, ("10-K",)), f"page-{index}")
        self.assertEqual(self.ask.call_count, before + 1)
        return bound_arguments(self.ask, self.ask.call_args)

    def assert_files(self, *, named):
        self.load.assert_called_once()
        args = bound_arguments(self.load, self.load.call_args)
        self.assertEqual(Path(args["store_path"]), self.store)
        paths = tuple(Path(args[k]) if args[k] is not None else None for k in ("companies_path", "aliases_path"))
        if named:
            self.assertEqual(paths, self.files)
        else:
            for path, filename in zip(paths, ("companies.json", "company_aliases.json"), strict=True):
                self.assertIn(path, (None, self.resources / filename))


class CompanyCommandTests(CommandCase):
    def setUp(self):
        super().setUp()
        self.install_recorders()

    def test_unscoped_ask(self):
        for mode in ("loop", "retrieve", "workflow"):
            with self.subTest(mode=mode):
                self.load.reset_mock()
                given, _ = self.question(mode)
                self.assertEqual(given["scope"].tickers, ())
                self.assertIs(given["settings"]["companies"], self.table)
                self.assert_files(named=False)

    def test_ask_loads_named_files_and_store(self):
        given, _ = self.question("loop", "--tickers", "MCD", *self.flags)
        self.assert_files(named=True)
        self.assertIs(given["settings"]["companies"], self.table)
        self.assertEqual(given["scope"].tickers, ("MCD",))

    def test_ask_continues_after_table_error(self):
        self.load.side_effect = ValueError("broken alias target")
        for mode in ("loop", "workflow"):
            with self.subTest(mode=mode):
                self.load.reset_mock()
                given, err = self.question(mode, *self.flags)
                self.assert_files(named=True)
                self.assertIsNone(given["settings"]["companies"])
                lines = err.splitlines()
                if mode == "workflow":
                    self.assertIsNone(given["provider"].table)
                    lines = [line for line in lines if line.startswith("company table not loaded")]
                self.assertEqual(lines, ["company table not loaded: broken alias target"])

    def check_mcp(self, table, *, named=True):
        flags = self.flags if named else []
        start, err = self.invoke(["serve-mcp", *self.common, "--port", "8765", *flags])
        self.assert_files(named=named)
        self.mcp.assert_called_once()
        options = bound_arguments(self.mcp, self.mcp.call_args)
        self.assertIs(options["companies"], table)
        self.assertIs(options["soft_stop"], True)
        self.assertIs(options["quota"], True)
        self.assertEqual(start["companies"], table.sha256 if table is not None else None)
        self.serve.assert_called_once()
        self.assertIs(bound_arguments(self.serve, self.serve.call_args)["app"], self.mcp.return_value)
        return err

    def test_mcp_enables_options_with_default_files(self):
        self.check_mcp(self.table, named=False)

    def test_mcp_options_and_table_digest(self):
        self.check_mcp(self.table)

    def test_mcp_continues_with_null_digest_after_error(self):
        self.load.side_effect = ValueError("catalog missing")
        self.assertEqual(self.check_mcp(None).splitlines(), ["company table not loaded: catalog missing"])

    def test_page_reuses_table_for_two_questions(self):
        for mode in ("loop", "retrieve", "workflow"):
            with self.subTest(mode=mode):
                self.load.reset_mock()
                run, _ = self.page_asker(mode, *self.flags)
                for index in (1, 2):
                    given = self.page_question(run, index)
                    self.assertIs(given["settings"]["companies"], self.table)
                    if mode == "workflow":
                        self.assertIs(given["provider"].table, self.table)
                self.assert_files(named=True)

    def test_workflow_preserves_explicit_narrowing(self):
        given, _ = self.question("workflow", "--tickers", "MCD")
        self.assertEqual(given["scope"].tickers, ("MCD",))
        self.load.reset_mock()
        run, _ = self.page_asker("workflow")
        for index, tickers in enumerate((("MCD",), ())):
            given = self.page_question(run, index, tickers)
            self.assertEqual(given["scope"].tickers, tickers)
            self.assertIs(given["settings"]["companies"], self.table)
        self.assert_files(named=False)

    def test_workflow_page_continues_after_one_default_table_load_error(self):
        self.load.side_effect = ValueError("unreadable table")
        run, err = self.page_asker("workflow")
        self.assert_files(named=False)
        with redirect_stderr(io.StringIO()) as during_questions:
            for index in (1, 2):
                given = self.page_question(run, index)
                self.assertIsNone(given["settings"]["companies"])
                self.assertIsNone(given["provider"].table)
        self.assert_files(named=False)
        lines = (err + during_questions.getvalue()).splitlines()
        self.assertEqual(lines.count("company table not loaded: unreadable table"), 1)


class WorkflowCommandTests(CommandCase):
    def check_workflow(self, given, models, candidates, answer_model="gpt-6.2-sol", *, bounds=BOUNDS):
        provider, settings = given["provider"], given["settings"]
        self.assertIs(provider.inner, self.adapter.return_value)
        self.assertIs(provider.table, self.table)
        self.assertIs(settings["companies"], self.table)
        adapter = bound_arguments(self.adapter, self.adapter.call_args)
        self.assertEqual((adapter["model"], adapter["api_key"]), (answer_model, OPENAI_KEY))
        self.assertEqual(adapter["extra"]["reasoning"], {"effort": "medium"})

        rubrics = json.loads((self.resources / "workflow.json").read_text(encoding="utf-8"))["rubrics"]
        digests = {s: sha256(rubrics[s + "-1"]["text"].encode("utf-8")).hexdigest() for s in STEPS}
        model_settings = dict(zip((s + "_model" for s in STEPS), models, strict=True))
        self.assertEqual(settings["ask_mode"], "workflow")
        self.assertEqual(settings["per_call"], 32000)
        keyed = bool(os.environ.get("ANTHROPIC_API_KEY"))
        helpers = {"on": keyed, "reason": "key" if keyed else "no_key", "daily_limit_usd": None,
                   "note": None if keyed else "helper steps ran in code: no ANTHROPIC_API_KEY was set"}
        self.assertEqual(settings["retrieve"], {"mode": "workflow", "helpers": helpers, **model_settings, "candidates": candidates,
                                               "bounds": bounds, "rubric_sha256": digests})
        for key, value in {**model_settings, "candidates": candidates, "bounds": bounds}.items():
            self.assertEqual(provider.settings[key], value, key)
        self.assertEqual(settings["instructions_version"], "s8-1w")
        entries = json.loads((self.resources / "instructions.json").read_text(encoding="utf-8"))
        metrics = json.loads((self.resources / "metrics.json").read_text(encoding="utf-8"))
        expected = entries["s8-1w"]["text"].replace("{metrics}", ", ".join(metrics))
        expected = expected.replace("{max_tool_calls}", str(settings["max_tool_calls"]))
        self.assertEqual(settings["instructions"], expected)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_default_models_and_provenance(self):
        self.install_recorders(inject_helper=True)
        given, _ = self.question("workflow", "--max-tool-calls", "60", "--max-result-chars", "600000")
        self.check_workflow(given, (OPUS, OPUS, OPUS), 20)
        self.assertEqual((given["settings"]["max_tool_calls"], given["settings"]["max_result_chars"]), (60, 600000))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_defaults_and_rubric_digests_follow_the_resource(self):
        path = self.resources / "workflow.json"
        if path.is_file():
            config = json.loads(path.read_text(encoding="utf-8"))
            defaults = json.dumps(config["defaults"]).replace(json.dumps(OPUS), '"fixture-opus"')
            config["defaults"] = json.loads(defaults)
            defaults = config["defaults"]
            defaults["candidates"] = 13
            defaults.get("bounds", defaults)["rounds"] = 1
            for step in STEPS:
                config["rubrics"][step + "-1"]["text"] += f"\n{step} – changed fixture."
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.install_recorders(inject_helper=True)
        given, _ = self.question("workflow")
        self.check_workflow(given, ("fixture-opus",) * 3, 13, bounds={**BOUNDS, "rounds": 1})

    def check_helper_calls(self, provider):
        # Exercise the client the provider receives for each enabled step.
        for step in STEPS:
            model = provider.settings[step + "_model"]
            if model == "none":
                continue
            with self.subTest(step=step):
                helpers = provider.client
                self.assertIsNotNone(helpers, f"no client for enabled {step} helper")
                if callable(helpers):
                    call = helpers
                elif isinstance(helpers, Mapping):
                    call = helpers[step]
                else:
                    call = getattr(helpers, step)
                arguments = (model, f"{step} system fixture", f"{step} user fixture", {"type": "object"})
                self.helper.reset_mock()
                self.assertEqual(call(*arguments), self.helper.return_value)
                self.helper.assert_called_once()
                sent = bound_arguments(helper_call, self.helper.call_args)
                self.assertEqual(tuple(sent[k] for k in ("model", "system", "user", "schema")), arguments)
                self.assertEqual((sent["api_key"], sent["effort"]), (ANTHROPIC_KEY, "low"))

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_live_workflow_uses_default_helpers_with_a_key(self):
        self.install_recorders(inject_helper=True)
        self.inject_helper = False  # Patch the module client and exercise main(argv) without injection.
        for command in ("ask", "serve-page"):
            for flags in ([], ["--judge-model", OPUS]):
                with self.subTest(command=command, flags=flags):
                    if command == "ask":
                        given, _ = self.question("workflow", *flags)
                    else:
                        run, _ = self.page_asker("workflow", *flags)
                        given = self.page_question(run, 1)
                    self.check_workflow(given, (OPUS,) * 3, 20)
                    self.check_helper_calls(given["provider"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_flags_reach_workflow_and_provenance(self):
        self.install_recorders(inject_helper=True)
        for command in ("ask", "serve-page"):
            with self.subTest(command=command):
                for disabled in STEPS:
                    models = tuple("none" if s == disabled else f"fixture-{s}" for s in STEPS)
                    options = ["--model", "fixture-answer", "--judge-candidates", "7",
                               "--max-tool-calls", "17", "--max-result-chars", "123456"]
                    for step, model in zip(STEPS, models, strict=True):
                        options.extend([f"--{step}-model", model])
                    if command == "ask":
                        given, _ = self.question("workflow", *options)
                    else:
                        run, _ = self.page_asker("workflow", *options)
                        given = self.page_question(run, 1)
                    self.check_workflow(given, models, 7, "fixture-answer")
                    settings = given["settings"]
                    self.assertEqual((settings["max_tool_calls"], settings["max_result_chars"]), (17, 123456))
                    self.check_helper_calls(given["provider"])

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_missing_or_empty_key_disables_all_helpers(self):
        self.install_recorders(inject_helper=True)
        flags = ["--needs-model", "fixture-needs", "--judge-model", "fixture-judge",
                 "--enough-model", "fixture-enough"]
        for key in (None, ""):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            if key is not None:
                os.environ["ANTHROPIC_API_KEY"] = key
            for command in ("ask", "serve-page"):
                with self.subTest(key=key, command=command):
                    if command == "ask":
                        given, err = self.question("workflow", *flags)
                    else:
                        run, err = self.page_asker("workflow", *flags)
                        with redirect_stderr(io.StringIO()) as during_question:
                            given = self.page_question(run, 1)
                            self.check_workflow(given, ("none",) * 3, 20)
                            given = self.page_question(run, 2)
                        err += during_question.getvalue()
                    self.check_workflow(given, ("none", "none", "none"), 20)
                    self.assertEqual(len(err.splitlines()), 1)
                    # CL33 fixes the meaning, but gives no literal warning text.
                    self.assertRegex(err.lower(), r"anthropic|helper|model|needs|judge|enough|code.only|fallback")
                    self.assertRegex(err.lower(), r"disabl|\boff\b|\bnone\b|fallback|fall(?:ing)? back|"
                                                  r"code.only|using code|skip|no helpers|not enabled|"
                                                  r"without (?:model|helper)")


class InstructionVersionTests(CommandCase):
    def check_versions(self, available, loop, retrieve):
        # Distinct marker texts let a stale prompt fail even when the recorded key is right.
        entries = {k: {"mode": "retrieve" if k.endswith("r") else "loop", "text": f"Use fixture {k}."}
                   for k in (*available, "s3-1r", "s3-1")}
        entries["s8-1w"] = {"mode": "workflow", "text": "Workflow fixture."}
        (self.resources / "instructions.json").write_text(json.dumps(entries), encoding="utf-8")
        self.install_recorders()
        for command in ("ask", "serve-page"):
            for mode, expected in (("loop", loop), ("retrieve", retrieve)):
                with self.subTest(command=command, mode=mode):
                    if command == "ask":
                        given, _ = self.question(mode, "--tickers", "MCD")
                    else:
                        run, _ = self.page_asker(mode)
                        given = self.page_question(run, 1)
                    settings = given["settings"]
                    self.assertEqual(settings["instructions_version"], expected)
                    self.assertEqual(settings["instructions"], entries[expected]["text"])
                    self.assertEqual(settings["ask_mode"], mode)
                    self.assertEqual(settings.get("per_call", 6000), 6000)
                    if mode == "loop":
                        self.assertIsNone(settings["retrieve"])
                        self.assertIs(given["provider"], self.adapter.return_value)
                    else:
                        from filingqa.retrieve_first import RetrieveFirstProvider

                        self.assertEqual(settings["retrieve"], {"max_calls": 8, "all_words": False})
                        self.assertIsInstance(given["provider"], RetrieveFirstProvider)
                        self.assertIs(given["provider"].inner, self.adapter.return_value)

    def test_both_s8_entries(self):
        self.check_versions(("s8-1", "s8-1r", "s4-1", "s4-1r"), "s8-1", "s8-1r")

    def test_loop_s8_retrieve_s4(self):
        self.check_versions(("s8-1", "s4-1", "s4-1r"), "s8-1", "s4-1r")

    def test_loop_s4_retrieve_s8(self):
        self.check_versions(("s8-1r", "s4-1", "s4-1r"), "s4-1", "s8-1r")

    def test_loop_s8_retrieve_s3(self):
        self.check_versions(("s8-1", "s4-1"), "s8-1", "s3-1r")

    def test_loop_s3_retrieve_s8(self):
        self.check_versions(("s8-1r", "s4-1r"), "s3-1", "s8-1r")
