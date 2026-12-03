"""CL41. `filingqa ask --rounds` accepts 1 to 5 and sets the workflow bounds."""

import io
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests.filingqa.cli import test_cli_s8 as s8

MESSAGE = "--rounds must be an integer from 1 to 5"


class AskRoundsTests(s8.CommandCase):
    def setUp(self):
        super().setUp()
        self.install_recorders()

    def refused(self, *flags):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = self.cli.main(["ask", *self.live, "--mode", "workflow",
                                    "--question", s8.QUESTION, *flags])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_values_outside_one_to_five_exit_one(self):
        for flags in (("--rounds", "0"), ("--rounds", "6"), ("--rounds", "two"),
                      ("--rounds", "2.5"), ("--rounds",)):
            with self.subTest(flags=flags):
                status, out, err = self.refused(*flags)
                self.assertEqual(status, 1)
                self.assertIn(MESSAGE, err)
                self.assertEqual(out, "")
        self.ask.assert_not_called()

    def test_valid_values_set_the_bounds(self):
        with patch.object(self.cli, "_workflow_options", wraps=self.cli._workflow_options) as options:
            for rounds in (1, 3, 5):
                with self.subTest(rounds=rounds):
                    options.reset_mock()
                    given, _ = self.question("workflow", "--rounds", str(rounds))
                    self.assertEqual(options.call_args.args[0].rounds, rounds)
                    _, settings, _ = options.spy_return if hasattr(options, "spy_return") else (None, None, None)
                    self.assertEqual(given["settings"]["retrieve"]["bounds"]["rounds"], rounds)

    def test_workflow_options_takes_rounds_from_args(self):
        from argparse import Namespace

        args = Namespace(needs_model=None, judge_model=None, enough_model=None, judge_candidates=None,
                         records=self.folder, no_helpers=True, helper_daily_limit=None, rounds=4)
        _, options, retrieve = self.cli._workflow_options(args, helper_call=None)
        self.assertEqual(options["bounds"]["rounds"], 4)
        self.assertEqual(retrieve["bounds"]["rounds"], 4)
        args.rounds = None
        _, options, _ = self.cli._workflow_options(args, helper_call=None)
        self.assertNotEqual(options["bounds"].get("rounds"), 4)
