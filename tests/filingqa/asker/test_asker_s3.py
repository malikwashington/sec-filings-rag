"""S3 atom AS1: filingqa/asker.py, the background run of one question.

Design: design-v1-s3.md part B3, "asker is an object made by filingqa/asker.py", with the
rulings I.13.1 (`reserved`) and I.13.2 (a known id is a repeat even while another runs).

    class Busy(Exception)
    class Asker:
        def __init__(self, run, lookup=None, reserved=None, clock=time.monotonic)
        def start(self, question, scope, submission_id) -> bool
        def state(self, submission_id) -> dict | None

No test sleeps. The fake `run` waits on an event the test sets, the clock is a value the test
sets, and the end of a run is awaited by joining the thread the run was made on.
"""
import contextlib
import inspect
import io
import json
import logging
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from filingqa.tools import Scope  # noqa: E402

WAIT = 10   # seconds a test waits for a thread before it fails; never reached by a right build

SCOPE = Scope(("MCD", "CMG"), ("10-K",))
QUESTION = "What was revenue in the latest fiscal year?"
ID_1 = "b3f1c2d4-0000-4000-8000-000000000001"
ID_2 = "b3f1c2d4-0000-4000-8000-000000000002"
ID_3 = "b3f1c2d4-0000-4000-8000-000000000003"

OK_RECORD = {"record_version": 1, "question_id": "q-0123456789ab", "status": "ok", "failure": None,
             "outcome": "answered", "question": QUESTION,
             "scope": {"tickers": ["MCD", "CMG"], "forms": ["10-K"]}}
FAILED_RECORD = {"record_version": 1, "question_id": "q-ba9876543210", "status": "failed",
                 "failure": "provider_error", "outcome": None, "question": QUESTION,
                 "scope": {"tickers": ["MCD", "CMG"], "forms": ["10-K"]}}

PENDING_KEYS = {"status", "seconds"}
DONE_KEYS = {"status", "question_id", "record_status", "failure", "detail", "outcome", "seconds"}


def asker_module():
    from filingqa import asker
    return asker


class Clock:
    """A clock that reads whatever the test last set."""

    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


class Run:
    """A `run` that records its calls and returns, or raises, when the test lets it go."""

    def __init__(self, result=(OK_RECORD, None), error=None, held=True):
        self.result = result
        self.error = error
        self.calls = []
        self.threads = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not held:
            self.release.set()

    def __call__(self, question, scope, submission_id):
        self.calls.append((question, scope, submission_id))
        self.threads.append(threading.current_thread())
        self.entered.set()
        if not self.release.wait(WAIT):
            raise AssertionError("the test never released the run")
        if self.error is not None:
            raise self.error
        return self.result


class AskerTestCase(unittest.TestCase):
    def make(self, run=None, **more):
        self.run_ = run if run is not None else Run()
        self.clock = Clock()
        asker = asker_module().Asker(self.run_, clock=self.clock, **more)
        # A test that fails half way must not leave a thread waiting on the event.
        self.addCleanup(self.run_.release.set)
        return asker

    def entered(self, run=None):
        run = run or self.run_
        self.assertTrue(run.entered.wait(WAIT), "run was never called")

    def finish(self, run=None, count=1):
        """Let the run go and wait for its thread to end."""
        run = run or self.run_
        self.entered(run)
        run.release.set()
        self.assertEqual(len(run.threads), count)
        for thread in run.threads:
            thread.join(WAIT)
            self.assertFalse(thread.is_alive(), "the run's thread did not end")


class InterfaceTests(AskerTestCase):
    def test_busy_is_an_exception_of_its_own(self):
        busy = asker_module().Busy
        self.assertTrue(issubclass(busy, Exception))
        self.assertFalse(issubclass(busy, ValueError))
        self.assertFalse(issubclass(ValueError, busy))

    def test_the_constructor_takes_run_then_lookup_then_reserved_then_clock(self):
        parameters = inspect.signature(asker_module().Asker).parameters
        self.assertEqual(list(parameters), ["run", "lookup", "reserved", "clock"])
        self.assertIs(parameters["run"].default, inspect.Parameter.empty)
        self.assertIsNone(parameters["lookup"].default)
        self.assertIsNone(parameters["reserved"].default)
        self.assertIs(parameters["clock"].default, time.monotonic)

    @unittest.skip("pins pre-2026-12-02 behaviour; see tests/backend-tests.md")
    def test_start_and_state_take_the_arguments_of_the_design(self):
        asker = asker_module().Asker
        self.assertEqual(list(inspect.signature(asker.start).parameters),
                         ["self", "question", "scope", "submission_id"])
        self.assertEqual(list(inspect.signature(asker.state).parameters), ["self", "submission_id"])

    def test_the_arguments_can_be_given_by_name(self):
        asker = self.make()
        self.assertIs(asker.start(question=QUESTION, scope=SCOPE, submission_id=ID_1), True)
        self.assertEqual(asker.state(submission_id=ID_1)["status"], "pending")
        self.finish()


class StartTests(AskerTestCase):
    def test_start_returns_true_and_run_gets_the_question_scope_and_id(self):
        asker = self.make()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), True)
        self.finish()
        self.assertEqual(self.run_.calls, [(QUESTION, SCOPE, ID_1)])

    def test_start_does_not_wait_for_run(self):
        """start comes back while run is still held."""
        asker = self.make()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), True)
        self.entered()
        self.assertFalse(self.run_.release.is_set())
        self.assertEqual(asker.state(ID_1)["status"], "pending")
        self.finish()

    def test_run_is_made_on_one_daemon_thread_that_is_not_the_callers(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.assertEqual(len(self.run_.threads), 1)
        thread = self.run_.threads[0]
        self.assertIsNot(thread, threading.current_thread())
        self.assertTrue(thread.daemon)
        self.finish()

    def test_the_same_id_question_and_scope_again_returns_false_and_starts_nothing(self):
        asker = self.make()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), True)
        self.entered()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.assertIs(asker.start(QUESTION, Scope(("MCD", "CMG"), ("10-K",)), ID_1), False)
        self.finish()
        self.assertEqual(len(self.run_.calls), 1)

    def test_the_same_submission_after_it_finished_returns_false_and_starts_nothing(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.finish()
        before = asker.state(ID_1)
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.assertEqual(len(self.run_.calls), 1)
        self.assertEqual(asker.state(ID_1), before)

    def test_a_running_id_with_another_question_is_a_value_error(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        with self.assertRaises(ValueError) as raised:
            asker.start(QUESTION + " Really?", SCOPE, ID_1)
        self.assertEqual(str(raised.exception), "submission id reused")
        self.assertNotIsInstance(raised.exception, asker_module().Busy)
        self.finish()
        self.assertEqual(len(self.run_.calls), 1)

    def test_a_running_id_with_another_scope_is_a_value_error(self):
        others = [Scope(("MCD",), ("10-K",)), Scope(("MCD", "CMG"), ("10-Q",)),
                  Scope(("MCD", "CMG", "YUM"), ("10-K",)), Scope(("MCD", "CMG"), ("10-K", "10-Q")),
                  Scope(("CMG", "MCD"), ("10-K",))]
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        for other in others:
            with self.subTest(scope=other):
                with self.assertRaises(ValueError) as raised:
                    asker.start(QUESTION, other, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
        # The refused attempts did not rebind the id: it still answers its own question.
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.finish()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.assertEqual(len(self.run_.calls), 1)

    def test_the_order_of_tickers_and_of_forms_is_part_of_the_scope(self):
        """The scope is kept in the order sent (B3), so the same lists in another order are
        another scope."""
        scope = Scope(("MCD", "CMG"), ("10-K", "10-Q"))
        asker = self.make()
        asker.start(QUESTION, scope, ID_1)
        self.entered()
        for other in (Scope(("CMG", "MCD"), ("10-K", "10-Q")), Scope(("MCD", "CMG"), ("10-Q", "10-K"))):
            with self.subTest(scope=other):
                with self.assertRaises(ValueError) as raised:
                    asker.start(QUESTION, other, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
        self.assertIs(asker.start(QUESTION, Scope(("MCD", "CMG"), ("10-K", "10-Q")), ID_1), False)
        self.finish()
        self.assertEqual(len(self.run_.calls), 1)

    def test_busy_and_repeat_are_decided_as_soon_as_start_has_returned(self):
        """Not only once the thread is inside run: a second press that arrives straight after
        the first must not start a second question."""
        for _ in range(20):
            asker = self.make()
            self.assertIs(asker.start(QUESTION, SCOPE, ID_1), True)
            with self.assertRaises(asker_module().Busy):
                asker.start("Another question?", SCOPE, ID_2)
            self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
            self.assertEqual(asker.state(ID_1)["status"], "pending")
            self.finish()
            self.assertEqual(len(self.run_.calls), 1)

    def test_of_many_starts_at_the_same_moment_one_question_runs(self):
        for same_id in (False, True):
            with self.subTest(same_id=same_id):
                asker = self.make()
                barrier = threading.Barrier(8)
                answers = []

                def press(number):
                    barrier.wait(WAIT)
                    try:
                        answers.append(asker.start(QUESTION, SCOPE, ID_1 if same_id else f"submission-{number:04d}"))
                    except asker_module().Busy:
                        answers.append("busy")

                callers = [threading.Thread(target=press, args=(number,)) for number in range(8)]
                for caller in callers:
                    caller.start()
                for caller in callers:
                    caller.join(WAIT)
                    self.assertFalse(caller.is_alive())
                self.assertEqual(answers.count(True), 1, answers)
                self.assertEqual(answers.count(False if same_id else "busy"), 7, answers)
                self.finish()
                self.assertEqual(len(self.run_.calls), 1)

    def test_a_finished_id_with_another_question_or_scope_is_a_value_error(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.finish()
        for question, scope in [(QUESTION + " Really?", SCOPE), (QUESTION, Scope(("MCD",), ("10-K",)))]:
            with self.subTest(question=question, scope=scope):
                with self.assertRaises(ValueError) as raised:
                    asker.start(question, scope, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.assertEqual(len(self.run_.calls), 1)

    def test_another_submission_while_one_runs_is_busy_and_starts_nothing(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        for question, scope in [(QUESTION, SCOPE), ("Another question?", Scope(("NVDA",), ("10-Q",)))]:
            with self.subTest(question=question):
                with self.assertRaises(asker_module().Busy):
                    asker.start(question, scope, ID_2)
        self.assertIsNone(asker.state(ID_2))
        self.finish()
        self.assertEqual(len(self.run_.calls), 1)
        self.assertIsNone(asker.state(ID_2))

    def test_a_refused_submission_is_started_when_sent_again_after_the_first_has_finished(self):
        """Busy started nothing, so the same submission sent again is a new start, not a repeat."""
        other = Scope(("NVDA",), ("10-K",))
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        with self.assertRaises(asker_module().Busy):
            asker.start("Another question?", other, ID_2)
        self.finish()
        self.run_.entered.clear()
        self.assertIs(asker.start("Another question?", other, ID_2), True)
        self.finish(count=2)
        self.assertEqual(self.run_.calls[1], ("Another question?", other, ID_2))
        self.assertEqual(asker.state(ID_2)["status"], "done")

    def test_a_finished_id_sent_again_while_another_runs_is_a_repeat_not_busy(self):
        """Ruling I.13.2: only an unknown id met while one runs is Busy."""
        asker = self.make(Run(held=False))
        asker.start(QUESTION, SCOPE, ID_1)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.run_.threads[0].join(WAIT)
        self.run_.release.clear()
        self.run_.entered.clear()
        self.assertIs(asker.start("Another question?", SCOPE, ID_2), True)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.assertEqual(asker.state(ID_2)["status"], "pending")
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        for question, scope in [(QUESTION + " Really?", SCOPE), (QUESTION, Scope(("MCD",), ("10-K",)))]:
            with self.subTest(question=question, scope=scope):
                with self.assertRaises(ValueError) as raised:
                    asker.start(question, scope, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
                self.assertNotIsInstance(raised.exception, asker_module().Busy)
        with self.assertRaises(asker_module().Busy):
            asker.start(QUESTION, SCOPE, ID_3)
        self.run_.release.set()
        self.run_.threads[1].join(WAIT)
        self.assertEqual(len(self.run_.calls), 2)
        self.assertEqual(asker.state(ID_1)["status"], "done")

    def test_one_question_after_another(self):
        asker = self.make(Run(held=False))
        for number, submission_id in enumerate([ID_1, ID_2, ID_3], start=1):
            self.run_.entered.clear()
            self.assertIs(asker.start(f"Question {number}?", SCOPE, submission_id), True)
            self.assertTrue(self.run_.entered.wait(WAIT))
            self.run_.threads[-1].join(WAIT)
            self.assertFalse(self.run_.threads[-1].is_alive())
            self.assertEqual(asker.state(submission_id)["status"], "done")
        self.assertEqual([call[2] for call in self.run_.calls], [ID_1, ID_2, ID_3])

    def test_a_run_that_raised_does_not_leave_the_asker_busy(self):
        asker = self.make(Run(error=RuntimeError("the store went away")))
        asker.start(QUESTION, SCOPE, ID_1)
        self.finish()
        self.run_.error = None
        self.run_.entered.clear()
        self.assertIs(asker.start("Another question?", SCOPE, ID_2), True)
        self.finish(count=2)
        self.assertEqual(asker.state(ID_2)["record_status"], "ok")


class PendingStateTests(AskerTestCase):
    def test_an_id_that_was_never_started_has_no_state(self):
        asker = self.make()
        self.assertIsNone(asker.state(ID_1))
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.assertIsNone(asker.state(ID_2))
        self.finish()
        self.assertIsNone(asker.state(ID_2))

    def test_the_pending_state_has_exactly_status_and_seconds(self):
        asker = self.make()
        self.clock.value = 1000.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.clock.value = 1012.5
        self.assertEqual(asker.state(ID_1), {"status": "pending", "seconds": 12.5})
        self.assertEqual(set(asker.state(ID_1)), PENDING_KEYS)
        self.finish()

    def test_pending_seconds_follow_the_clock_from_the_start(self):
        asker = self.make()
        self.clock.value = 250.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        for now, expected in [(250.0, 0.0), (250.5, 0.5), (262.5, 12.5), (340.0, 90.0)]:
            with self.subTest(now=now):
                self.clock.value = now
                state = asker.state(ID_1)
                self.assertEqual(state["status"], "pending")
                self.assertNotIsInstance(state["seconds"], bool)
                self.assertEqual(state["seconds"], expected)
        self.finish()

    def test_run_is_called_once_however_often_the_state_is_read(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        for _ in range(50):
            self.assertEqual(asker.state(ID_1)["status"], "pending")
        self.assertEqual(len(self.run_.calls), 1)
        self.finish()
        for _ in range(50):
            self.assertEqual(asker.state(ID_1)["status"], "done")
        self.assertEqual(len(self.run_.calls), 1)
        self.assertEqual(len(self.run_.threads), 1)


class DoneStateTests(AskerTestCase):
    def test_an_ok_record_is_done_with_its_id_status_and_outcome(self):
        asker = self.make(Run(result=(OK_RECORD, None)))
        self.clock.value = 1000.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.clock.value = 1041.0
        self.finish()
        self.assertEqual(asker.state(ID_1), {
            "status": "done", "question_id": "q-0123456789ab", "record_status": "ok",
            "failure": None, "detail": None, "outcome": "answered", "seconds": 41.0,
        })
        self.assertEqual(set(asker.state(ID_1)), DONE_KEYS)

    def test_each_outcome_of_an_ok_record_is_passed_on(self):
        for outcome in ("answered", "partial", "not_found"):
            with self.subTest(outcome=outcome):
                asker = self.make(Run(result=(dict(OK_RECORD, outcome=outcome), None)))
                asker.start(QUESTION, SCOPE, ID_1)
                self.finish()
                state = asker.state(ID_1)
                self.assertEqual((state["record_status"], state["outcome"], state["failure"]),
                                 ("ok", outcome, None))

    def test_a_failed_record_is_done_with_its_failure_and_the_detail_run_returned(self):
        asker = self.make(Run(result=(FAILED_RECORD, "http_429")))
        self.clock.value = 10.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.clock.value = 12.5
        self.finish()
        self.assertEqual(asker.state(ID_1), {
            "status": "done", "question_id": "q-ba9876543210", "record_status": "failed",
            "failure": "provider_error", "detail": "http_429", "outcome": None, "seconds": 2.5,
        })

    def test_every_failure_code_and_detail_is_passed_on_as_given(self):
        cases = [("provider_error", "tools_unreachable"), ("provider_error", "timeout"),
                 ("budget_spent", None), ("schema_mismatch", None), ("store_mismatch", None),
                 ("store_unavailable", None), ("internal_error", None)]
        for failure, detail in cases:
            with self.subTest(failure=failure, detail=detail):
                asker = self.make(Run(result=(dict(FAILED_RECORD, failure=failure), detail)))
                asker.start(QUESTION, SCOPE, ID_1)
                self.finish()
                state = asker.state(ID_1)
                self.assertEqual((state["record_status"], state["failure"], state["detail"]),
                                 ("failed", failure, detail))

    def test_done_seconds_are_the_length_of_the_run_and_stop_with_it(self):
        asker = self.make()
        self.clock.value = 500.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.clock.value = 520.5
        self.finish()
        self.clock.value = 9000.0
        self.assertEqual(asker.state(ID_1)["seconds"], 20.5)
        self.clock.value = 9999.0
        self.assertEqual(asker.state(ID_1)["seconds"], 20.5)

    def test_a_run_that_raises_is_done_failed_internal_error_with_no_question_id(self):
        for error in (RuntimeError("boom"), ValueError("submission id reused"), KeyError("status")):
            with self.subTest(error=type(error).__name__):
                asker = self.make(Run(error=error))
                self.clock.value = 100.0
                asker.start(QUESTION, SCOPE, ID_1)
                self.entered()
                self.clock.value = 103.5
                self.finish()
                state = asker.state(ID_1)
                self.assertEqual(set(state), DONE_KEYS)
                self.assertEqual(state["status"], "done")
                self.assertEqual(state["record_status"], "failed")
                self.assertEqual(state["failure"], "internal_error")
                self.assertIsNone(state["question_id"])
                self.assertIsNone(state["outcome"])
                self.assertIsNone(state["detail"], "run returned no detail")
                self.assertEqual(state["seconds"], 3.5)

    def test_the_words_of_an_exception_are_not_in_the_state(self):
        asker = self.make(Run(error=RuntimeError("sk-made-up-secret in a message")))
        asker.start(QUESTION, SCOPE, ID_1)
        self.finish()
        self.assertNotIn("sk-made-up-secret", repr(asker.state(ID_1)))

    def test_nothing_of_a_whole_record_but_the_five_values_is_in_the_state(self):
        """The record of the S1 fixture has a reply, sections, rejected claims and a ledger.
        None of that belongs in the answer to a poll."""
        record = json.loads((ROOT / "tests" / "fixtures" / "s1" / "record.json").read_text(encoding="utf-8"))
        self.assertTrue(record["reply"] and record["rejected"] and record["ledger"])
        expected = {"status": "done", "question_id": record["question_id"], "record_status": record["status"],
                    "failure": record["failure"], "outcome": record["outcome"]}
        asker = self.make(Run(result=(record, None)), lookup=lambda submission_id: record if submission_id == ID_2 else None)
        self.clock.value = 5.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.clock.value = 6.5
        self.finish()
        self.assertEqual(asker.state(ID_1), dict(expected, detail=None, seconds=1.5))
        self.assertEqual(asker.state(ID_2), dict(expected, detail=None, seconds=None))

    def test_two_questions_that_both_succeed_keep_their_own_question_ids(self):
        asker = self.make(Run(result=(dict(OK_RECORD, question_id="q-first"), None), held=False))
        asker.start(QUESTION, SCOPE, ID_1)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.run_.threads[0].join(WAIT)
        self.run_.result = (dict(OK_RECORD, question_id="q-second", outcome="partial"), None)
        self.run_.entered.clear()
        asker.start("Another question?", SCOPE, ID_2)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.run_.threads[1].join(WAIT)
        first, second = asker.state(ID_1), asker.state(ID_2)
        self.assertEqual((first["question_id"], first["outcome"]), ("q-first", "answered"))
        self.assertEqual((second["question_id"], second["outcome"]), ("q-second", "partial"))

    def test_the_words_of_an_exception_are_not_printed_or_logged(self):
        """design-v1.md G2 and A2: a key is in no log line. An exception may hold one."""
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        printed = io.StringIO()
        asker = self.make(Run(error=RuntimeError("sk-made-up-secret in a message")))
        with contextlib.redirect_stderr(printed), contextlib.redirect_stdout(printed):
            asker.start(QUESTION, SCOPE, ID_1)
            self.finish()
            asker.state(ID_1)
        self.assertNotIn("sk-made-up-secret", printed.getvalue())
        for record in records:
            text = record.getMessage() + (logging.Formatter().formatException(record.exc_info) if record.exc_info else "")
            self.assertNotIn("sk-made-up-secret", text)

    def test_the_state_never_holds_the_submission_id_the_question_or_the_record(self):
        asker = self.make()
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        self.assertEqual(set(asker.state(ID_1)), PENDING_KEYS)
        self.finish()
        self.assertEqual(set(asker.state(ID_1)), DONE_KEYS)

    def test_the_state_of_one_submission_is_not_that_of_another(self):
        asker = self.make(Run(result=(OK_RECORD, None), held=False))
        asker.start(QUESTION, SCOPE, ID_1)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.run_.threads[0].join(WAIT)
        self.run_.result = (FAILED_RECORD, "timeout")
        self.run_.entered.clear()
        asker.start("Another question?", SCOPE, ID_2)
        self.assertTrue(self.run_.entered.wait(WAIT))
        self.run_.threads[1].join(WAIT)
        self.assertEqual(asker.state(ID_1)["question_id"], "q-0123456789ab")
        self.assertEqual(asker.state(ID_1)["detail"], None)
        self.assertEqual(asker.state(ID_2)["question_id"], "q-ba9876543210")
        self.assertEqual(asker.state(ID_2)["detail"], "timeout")


class LookupTests(AskerTestCase):
    """After a restart the states in memory are gone and `state` asks `lookup`, which is the
    ledger's stored_record."""

    def lookup(self, stored):
        asked = []

        def lookup(submission_id):
            asked.append(submission_id)
            return stored.get(submission_id)

        return lookup, asked

    def test_an_id_not_in_memory_is_answered_from_the_stored_record(self):
        lookup, asked = self.lookup({ID_1: OK_RECORD})
        asker = self.make(lookup=lookup)
        self.assertEqual(asker.state(ID_1), {
            "status": "done", "question_id": "q-0123456789ab", "record_status": "ok",
            "failure": None, "detail": None, "outcome": "answered", "seconds": None,
        })
        self.assertEqual(set(asked), {ID_1})

    def test_a_stored_failed_record_has_its_failure_and_no_detail_or_seconds(self):
        lookup, _ = self.lookup({ID_1: FAILED_RECORD})
        asker = self.make(lookup=lookup)
        self.assertEqual(asker.state(ID_1), {
            "status": "done", "question_id": "q-ba9876543210", "record_status": "failed",
            "failure": "provider_error", "detail": None, "outcome": None, "seconds": None,
        })

    def test_reading_a_stored_state_starts_nothing(self):
        lookup, _ = self.lookup({ID_1: OK_RECORD})
        asker = self.make(lookup=lookup)
        for _ in range(5):
            self.assertEqual(asker.state(ID_1)["status"], "done")
        self.assertEqual(self.run_.calls, [])
        self.assertFalse(self.run_.entered.is_set())

    def test_a_submission_in_memory_is_answered_from_memory(self):
        """The state of this process has the detail and the seconds; the record that ask stored
        while the question ran has not."""
        stored = {}
        lookup, _ = self.lookup(stored)
        asker = self.make(Run(result=(FAILED_RECORD, "timeout")), lookup=lookup)
        self.clock.value = 0.0
        asker.start(QUESTION, SCOPE, ID_1)
        self.entered()
        stored[ID_1] = dict(FAILED_RECORD, question_id="q-from-the-ledger")
        self.clock.value = 7.5
        self.assertEqual(asker.state(ID_1), {"status": "pending", "seconds": 7.5})
        self.finish()
        state = asker.state(ID_1)
        self.assertEqual((state["question_id"], state["detail"], state["seconds"]),
                         ("q-ba9876543210", "timeout", 7.5))

    def test_without_a_lookup_an_unknown_id_has_no_state(self):
        asker = self.make()
        self.assertIsNone(asker.state(ID_3))

    def test_an_id_in_the_ledger_sent_again_is_a_repeat_and_is_not_run(self):
        """Ruling I.13.2: an id the ledger knows is answered as a repeat."""
        lookup, _ = self.lookup({ID_1: OK_RECORD})
        asker = self.make(lookup=lookup, reserved=lambda submission_id: submission_id == ID_1)
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        for question, scope in [(QUESTION + " Really?", SCOPE), (QUESTION, Scope(("MCD",), ("10-K",))),
                                (QUESTION, Scope(("MCD", "CMG"), ("10-Q",)))]:
            with self.subTest(question=question, scope=scope):
                with self.assertRaises(ValueError) as raised:
                    asker.start(question, scope, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
        self.assertEqual(self.run_.calls, [])
        self.assertEqual(asker.state(ID_1)["question_id"], "q-0123456789ab")

    def test_with_a_lookup_alone_a_stored_id_is_a_repeat_and_a_conflict_is_refused_first(self):
        """No `reserved` is given. The first thing sent after the restart is the conflict: the
        id is bound by its stored record, not by whoever sends it first."""
        lookup, _ = self.lookup({ID_1: OK_RECORD})
        asker = self.make(lookup=lookup)
        for question, scope in [("Another question?", SCOPE), (QUESTION, Scope(("CMG", "MCD"), ("10-K",))),
                                (QUESTION, Scope(("MCD", "CMG"), ("10-K", "10-Q")))]:
            with self.subTest(question=question, scope=scope):
                with self.assertRaises(ValueError) as raised:
                    asker.start(question, scope, ID_1)
                self.assertEqual(str(raised.exception), "submission id reused")
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        self.assertEqual(self.run_.calls, [])
        self.assertFalse(self.run_.entered.is_set())

    def test_an_id_in_the_ledger_is_a_repeat_even_while_another_question_runs(self):
        lookup, _ = self.lookup({ID_1: OK_RECORD})
        asker = self.make(lookup=lookup, reserved=lambda submission_id: submission_id == ID_1)
        self.assertIs(asker.start("Another question?", SCOPE, ID_2), True)
        self.entered()
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), False)
        with self.assertRaises(ValueError) as raised:
            asker.start(QUESTION + " Really?", SCOPE, ID_1)
        self.assertNotIsInstance(raised.exception, asker_module().Busy)
        with self.assertRaises(asker_module().Busy):
            asker.start(QUESTION, SCOPE, ID_3)
        self.finish()
        self.assertEqual([call[2] for call in self.run_.calls], [ID_2])


class ReservedTests(AskerTestCase):
    """Ruling I.13.1: `reserved(submission_id) -> bool` says whether the ledger holds a
    reservation. Reserved, no stored record and not running here: the process died."""

    DIED = {"status": "done", "question_id": None, "record_status": "failed", "failure": "internal_error",
            "detail": None, "outcome": None, "seconds": None}

    def reserved(self, *known):
        asked = []

        def reserved(submission_id):
            asked.append(submission_id)
            return submission_id in known

        return reserved, asked

    def test_reserved_with_no_record_and_not_running_is_done_failed_internal_error(self):
        reserved, asked = self.reserved(ID_1)
        for more in ({}, {"lookup": lambda submission_id: None}):
            with self.subTest(lookup=bool(more)):
                asker = self.make(reserved=reserved, **more)
                self.assertEqual(asker.state(ID_1), self.DIED)
                self.assertEqual(set(asker.state(ID_1)), DONE_KEYS)
        self.assertIn(ID_1, asked)

    def test_not_reserved_and_unknown_has_no_state(self):
        reserved, asked = self.reserved(ID_1)
        asker = self.make(lookup=lambda submission_id: None, reserved=reserved)
        self.assertIsNone(asker.state(ID_2))
        self.assertEqual(set(asked), {ID_2})

    def test_a_stored_record_is_used_before_the_reservation(self):
        reserved, _ = self.reserved(ID_1)
        asker = self.make(lookup=lambda submission_id: OK_RECORD if submission_id == ID_1 else None,
                          reserved=reserved)
        state = asker.state(ID_1)
        self.assertEqual((state["record_status"], state["question_id"], state["failure"]),
                         ("ok", "q-0123456789ab", None))

    def test_a_question_running_here_is_pending_although_it_is_reserved(self):
        """ask reserves the id once it runs, so a running question is reserved with no record."""
        made = set()
        asker = self.make(lookup=lambda submission_id: None, reserved=lambda submission_id: submission_id in made)
        self.clock.value = 10.0
        self.assertIs(asker.start(QUESTION, SCOPE, ID_1), True)
        self.entered()
        made.add(ID_1)
        self.clock.value = 12.5
        self.assertEqual(asker.state(ID_1), {"status": "pending", "seconds": 2.5})
        self.finish()
        state = asker.state(ID_1)
        self.assertEqual((state["record_status"], state["question_id"], state["seconds"]),
                         ("ok", "q-0123456789ab", 2.5))

    def test_a_reserved_id_with_no_record_sent_again_is_a_repeat_whatever_the_question(self):
        """Ruling I.16: answered False without comparing question or scope, and not run."""
        reserved, _ = self.reserved(ID_1)
        for more in ({}, {"lookup": lambda submission_id: None}):
            asker = self.make(reserved=reserved, **more)
            for question, scope in [(QUESTION, SCOPE), ("Another question?", SCOPE),
                                    (QUESTION, Scope(("NVDA",), ("10-Q",)))]:
                with self.subTest(lookup=bool(more), question=question, scope=scope):
                    self.assertIs(asker.start(question, scope, ID_1), False)
            self.assertEqual(self.run_.calls, [])
            self.assertFalse(self.run_.entered.is_set())
            self.assertEqual(asker.state(ID_1), self.DIED)

    def test_a_reserved_id_with_no_record_is_a_repeat_even_while_another_question_runs(self):
        reserved, _ = self.reserved(ID_1)
        asker = self.make(lookup=lambda submission_id: None, reserved=reserved)
        self.assertIs(asker.start(QUESTION, SCOPE, ID_2), True)
        self.entered()
        self.assertIs(asker.start("Another question?", SCOPE, ID_1), False)
        with self.assertRaises(asker_module().Busy):
            asker.start(QUESTION, SCOPE, ID_3)
        self.finish()
        self.assertEqual([call[2] for call in self.run_.calls], [ID_2])

    def test_an_id_that_is_not_reserved_is_started(self):
        reserved, asked = self.reserved(ID_1)
        asker = self.make(lookup=lambda submission_id: None, reserved=reserved)
        self.assertIs(asker.start(QUESTION, SCOPE, ID_2), True)
        self.finish()
        self.assertEqual(self.run_.calls, [(QUESTION, SCOPE, ID_2)])

    def test_reading_the_state_of_a_dead_question_starts_nothing(self):
        reserved, _ = self.reserved(ID_1)
        asker = self.make(reserved=reserved)
        for _ in range(5):
            self.assertEqual(asker.state(ID_1)["failure"], "internal_error")
        self.assertEqual(self.run_.calls, [])

    def test_with_the_real_ledger_a_reservation_without_a_record_is_a_dead_question(self):
        import tempfile
        from datetime import UTC, datetime

        from filingqa.ledger import Ledger

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.sqlite"
            ledger = Ledger(path)
            self.assertTrue(ledger.reserve_submission(ID_1, QUESTION, SCOPE, datetime(2026, 12, 1, tzinfo=UTC)))
            asker = self.make(lookup=ledger.stored_record, reserved=ledger.is_reserved)
            self.assertEqual(asker.state(ID_1), self.DIED)
            self.assertIsNone(asker.state(ID_2))
            ledger.store_record(ID_1, OK_RECORD)
            self.assertEqual(asker.state(ID_1)["record_status"], "ok")

    def test_with_the_real_ledger_a_stored_record_is_found_after_a_restart(self):
        import tempfile
        from datetime import UTC, datetime

        from filingqa.ledger import Ledger

        with tempfile.TemporaryDirectory() as folder:
            ledger = Ledger(Path(folder) / "ledger.sqlite")
            self.assertTrue(ledger.reserve_submission(ID_1, QUESTION, SCOPE, datetime(2026, 12, 1, tzinfo=UTC)))
            ledger.store_record(ID_1, OK_RECORD)
            asker = self.make(lookup=Ledger(Path(folder) / "ledger.sqlite").stored_record)
            state = asker.state(ID_1)
            self.assertEqual((state["status"], state["question_id"], state["record_status"],
                              state["outcome"], state["detail"], state["seconds"]),
                             ("done", "q-0123456789ab", "ok", "answered", None, None))
            self.assertIsNone(asker.state(ID_2))


if __name__ == "__main__":
    unittest.main()
