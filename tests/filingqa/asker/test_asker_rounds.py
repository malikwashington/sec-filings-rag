"""AS4. Asker.start hands `rounds` to the run; None keeps the run's own default."""

import threading
import unittest

from tests.filingqa.asker import test_asker_s3 as s3

WAIT = s3.WAIT


class RoundsTests(unittest.TestCase):
    def run_once(self, **start_options):
        calls = []
        done = threading.Event()

        def run(*args, **kwargs):
            calls.append((args, kwargs))
            done.set()
            return s3.OK_RECORD, None

        asker = s3.asker_module().Asker(run)
        self.assertTrue(asker.start(s3.QUESTION, s3.SCOPE, s3.ID_1, **start_options))
        self.assertTrue(done.wait(WAIT))
        return calls

    def test_rounds_reach_the_run_by_keyword(self):
        for rounds in (1, 3, 5):
            with self.subTest(rounds=rounds):
                self.assertEqual(self.run_once(rounds=rounds),
                                 [((s3.QUESTION, s3.SCOPE, s3.ID_1), {"rounds": rounds})])

    def test_none_and_omitted_keep_the_default(self):
        for options in ({}, {"rounds": None}):
            with self.subTest(options=options):
                self.assertEqual(self.run_once(**options), [((s3.QUESTION, s3.SCOPE, s3.ID_1), {})])
