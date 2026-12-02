"""metric_check.py: the committed inputs and their defaults (rebuild audit G8).

`labels` reads filingqa/resources/known_labels.json unless --known names another list;
--write-known never replaces that tracked list unless it is named. `select` reads
filingqa/resources/metric_sample.json unless --sample names another. `labels` ends with
one total line, the figure the README quotes (withheld of served plus withheld).
"""
import contextlib
import io
import json
from pathlib import Path
from unittest import mock

from filingqa import facts

from . import test_metric_check_s4 as s4
from .test_metric_check_s4 import STORES, MetricCheckCase

RESOURCES = Path(facts.__file__).resolve().parent / "resources"
TAGGED = sorted(name for name, definition in facts.load_metrics(RESOURCES / "metrics.json").items()
                if definition["kind"] in {"duration", "instant"})


def setUpModule():
    s4.setUpModule()


def tearDownModule():
    s4.tearDownModule()


class DefaultsCase(MetricCheckCase):
    def patch(self, name, value):
        patcher = mock.patch.object(self.tool, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self, output):
        return [json.loads(line) for line in output.splitlines()]


class LabelsDefaultTests(DefaultsCase):
    def test_without_known_the_default_list_is_read(self):
        known = self.work / "known.json"
        self.assertEqual(self.run_tool("labels", "--store", STORES["store"], "--known", known,
                                       "--write-known")[0], 0)
        self.patch("KNOWN_LABELS", known)
        written = known.read_bytes()
        code, _ = self.run_tool("labels", "--store", STORES["store"])
        self.assertEqual(code, 0)
        # The larger store's extra label is new against the default list.
        code, output = self.run_tool("labels", "--store", STORES["larger"])
        self.assertEqual(code, 1)
        self.assertIn("Income from operations", output)
        self.assertEqual(known.read_bytes(), written)

    def test_write_known_needs_known_named(self):
        default = self.work / "default.json"
        default.write_bytes(b"{}")
        self.patch("KNOWN_LABELS", default)
        code, _ = self.run_tool("labels", "--store", STORES["store"], "--write-known")
        self.assertEqual(code, 2)
        self.assertEqual(default.read_bytes(), b"{}")

    def test_a_missing_list_is_said_on_stderr(self):
        absent = self.work / "absent.json"
        with mock.patch("sys.stderr") as stderr, contextlib.redirect_stdout(io.StringIO()):
            code = self.tool.main(["labels", "--store", str(STORES["store"]), "--known", str(absent)])
        self.assertEqual(code, 1)
        said = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn(str(absent), said)
        self.assertIn("not found", said)

    def test_the_last_line_totals_the_metric_lines(self):
        known = self.work / "known.json"
        code, output = self.run_tool("labels", "--store", STORES["store"], "--known", known, "--write-known")
        self.assertEqual(code, 0)
        *metrics, last = self.lines(output)
        self.assertEqual([line["metric"] for line in metrics], TAGGED)
        causes = ("label mismatch", "not in statement", "no printed label")
        by_cause = {cause: sum(line["refused"].get(cause, 0) for line in metrics) for cause in causes}
        served = sum(line["served"] for line in metrics)
        withheld = sum(by_cause.values())
        self.assertGreater(withheld, 0)
        self.assertEqual(last, {"total": {
            "served": served, "withheld": withheld, "of": served + withheld,
            "withheld_by_cause": by_cause,
            "new_labels": sum(len(line["new_labels"]) for line in metrics)}})
        code, output = self.run_tool("labels", "--store", STORES["larger"], "--known", known)
        self.assertEqual(code, 1)
        self.assertEqual(self.lines(output)[-1]["total"]["new_labels"],
                         sum(len(line["new_labels"]) for line in self.lines(output)[:-1]))


class SelectDefaultTests(DefaultsCase):
    def test_without_sample_the_default_sample_is_read(self):
        sample = self.write("default-sample.json", s4.SAMPLE)
        self.patch("SAMPLE", sample)
        code, _ = self.run_tool("select", "--store", STORES["store"], "--out", self.work / "out")
        self.assertEqual(code, 0)
        selected = json.loads((self.work / "out" / "selected.json").read_text(encoding="utf-8"))
        self.assertEqual([(row["accession"], row["metric"]) for row in selected],
                         [(row["accession"], row["metric"]) for row in s4.SAMPLE])


class CommittedInputTests(DefaultsCase):
    def test_the_defaults_are_the_committed_files(self):
        self.assertEqual(self.tool.KNOWN_LABELS.resolve(), RESOURCES / "known_labels.json")
        self.assertEqual(self.tool.SAMPLE.resolve(), RESOURCES / "metric_sample.json")

    def test_the_known_list_holds_every_tagged_metric_as_a_sorted_list(self):
        known = json.loads((RESOURCES / "known_labels.json").read_bytes())
        self.assertEqual(sorted(known), TAGGED)
        for metric, labels in known.items():
            with self.subTest(metric=metric):
                self.assertTrue(labels)
                self.assertTrue(all(isinstance(label, str) and label for label in labels))
                self.assertEqual(labels, sorted(set(labels)))

    def test_the_sample_is_accession_and_tagged_metric_pairs(self):
        sample = json.loads((RESOURCES / "metric_sample.json").read_bytes())
        self.assertTrue(sample)
        pairs = [(row["accession"], row["metric"]) for row in sample]
        self.assertTrue(all(set(row) == {"accession", "metric"} for row in sample))
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertLessEqual({metric for _, metric in pairs}, set(TAGGED))
        self.assertTrue(all(len(accession) == 20 for accession, _ in pairs))
