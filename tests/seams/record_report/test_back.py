import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node.js is not installed; record/report consumer tests need node")
class RecordReportBackTests(unittest.TestCase):
    def run_renderer(self, source):
        completed = subprocess.run(
            [NODE, "--input-type=module", "--eval", source],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def test_renderer_accepts_the_fixture_and_refuses_malformed_records(self):
        fixture = ROOT / "tests" / "fixtures" / "s1" / "record.json"
        renderer = (ROOT / "web" / "report" / "render.mjs").as_uri()
        source = f"""
import assert from 'node:assert/strict';
import {{readFileSync}} from 'node:fs';
import {{renderReport}} from {json.dumps(renderer)};
const fixture = JSON.parse(readFileSync({json.dumps(str(fixture))}, 'utf8'));
const html = renderReport(fixture);
assert.ok(html.includes('215,938'));
assert.ok(html.includes(fixture.sections[0].blocks[1].parts[1].rendered.quote));
const malformed = [
  null,
  {{}},
  {{...fixture, record_version: 2}},
  {{...fixture, sections: null}},
  {{...fixture, ledger: {{}}}},
  {{...fixture, sections: [{{kind: 'summary', blocks: [{{type: 'claim', parts: null}}]}}]}},
];
for (const record of malformed) {{
  let rendered;
  assert.doesNotThrow(() => {{ rendered = renderReport(record); }});
  assert.equal(typeof rendered, 'string');
  assert.match(rendered, /error/i);
  assert.equal(rendered.includes('215,938'), false);
}}
"""
        self.run_renderer(source)


if __name__ == "__main__":
    unittest.main()
