import threading
import time

from filingqa.tools import Scope


class Busy(Exception):
    pass


def _done(record=None, detail=None, seconds=None):
    if record is None:
        record = {
            "question_id": None,
            "status": "failed",
            "failure": "internal_error",
            "outcome": None,
        }
    return {
        "status": "done",
        "question_id": record["question_id"],
        "record_status": record["status"],
        "failure": record["failure"],
        "detail": detail,
        "outcome": record["outcome"],
        "seconds": seconds,
    }


class Asker:
    def __init__(self, run, lookup=None, reserved=None, clock=time.monotonic):
        self._run = run
        self._lookup = lookup
        self._reserved = reserved
        self._clock = clock
        self._lock = threading.Lock()
        self._requests = {}
        self._finished = {}
        self._active = None

    def start(self, question: str, scope: Scope, submission_id: str, rounds=None) -> bool:
        request = (question, scope)
        with self._lock:
            known = self._requests.get(submission_id)
            if known is None and self._lookup is not None:
                record = self._lookup(submission_id)
                if record is not None:
                    stored_scope = record.get("scope_requested") or record["scope"]
                    known = (
                        record["question"],
                        Scope(tuple(stored_scope["tickers"]), tuple(stored_scope["forms"])),
                    )
            if known is not None:
                if known != request:
                    raise ValueError("submission id reused")
                return False
            if self._reserved is not None and self._reserved(submission_id):
                return False
            if self._active is not None:
                raise Busy

            started = self._clock()
            thread = threading.Thread(
                target=self._finish,
                args=(question, scope, submission_id, started, rounds),
                daemon=True,
            )
            thread.start()
            self._requests[submission_id] = request
            self._active = (submission_id, started)
            return True

    def state(self, submission_id: str) -> dict | None:
        with self._lock:
            if submission_id in self._finished:
                return self._finished[submission_id].copy()
            if self._active is not None:
                active_id, started = self._active
                if active_id == submission_id:
                    return {"status": "pending", "seconds": self._clock() - started}
            if self._lookup is not None:
                record = self._lookup(submission_id)
                if record is not None:
                    return _done(record)
            if self._reserved is not None and self._reserved(submission_id):
                return _done()
            return None

    def _finish(self, question, scope, submission_id, started, rounds):
        try:
            if rounds is None:
                record, detail = self._run(question, scope, submission_id)
            else:
                record, detail = self._run(question, scope, submission_id, rounds=rounds)
        except BaseException:
            record, detail = None, None
        result = _done(record, detail, self._clock() - started)
        with self._lock:
            self._finished[submission_id] = result
            self._active = None
