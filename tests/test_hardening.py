import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import results_index as index

ROOT = pathlib.Path(__file__).parents[1]
FIXTURE = ROOT / "fixtures/demo.csv"
MANIFEST = ROOT / "fixtures/demo-manifest.json"


class HardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.db = self.root / "index.sqlite"
        index.build(FIXTURE, self.db, "before")

    def test_capped_pagination_is_distinct_from_exhaustion(self):
        # Keep the small real fixture; temporarily lower the offset cap.
        # Four matching games: reading two at offsets 0 and 2 exhausts.
        with patch.object(index, "MAX_PAGE_OFFSET", 1):
            first = index.query(self.db, "demo-a", limit=1)
            self.assertEqual(first["next_offset"], 1)
            self.assertFalse(first["pagination_truncated"])
            capped = index.query(self.db, "demo-a", limit=2, offset=1,
                                 snapshot_id=first["snapshot_id"])
            self.assertIsNone(capped["next_offset"])
            self.assertTrue(capped["pagination_truncated"])
            self.assertEqual(capped["totals"]["games"],4)
            self.assertEqual(len(capped["rows"]),2)
            exhausted = index.query(self.db,"demo-a",limit=3,offset=1,
                                    snapshot_id=first["snapshot_id"])
            self.assertIsNone(exhausted["next_offset"])
            self.assertFalse(exhausted["pagination_truncated"])

    def test_manifest_input_is_not_replaced_by_output(self):
        manifest = self.root/"source.json"
        manifest.write_bytes(MANIFEST.read_bytes())
        before=manifest.read_bytes()
        nested = self.root / "nested"
        nested.mkdir()
        for output in (manifest, nested / ".." / manifest.name):
            with self.subTest(output=output):
                r = subprocess.run([sys.executable,str(ROOT/"results_index.py"),"build",
                                    str(FIXTURE),str(output),"--version","bad",
                                    "--manifest",str(manifest)],capture_output=True)
                self.assertEqual(r.returncode,2)
                self.assertIn(b"manifest and output must differ", r.stderr)
                self.assertEqual(manifest.read_bytes(),before)

    def test_explicit_empty_manifest_preserves_previous_snapshot(self):
        before=self.db.read_bytes()
        r = subprocess.run([sys.executable,str(ROOT/"results_index.py"),"build",
                            str(FIXTURE),str(self.db),"--version","bad",
                            "--manifest",""],capture_output=True)
        self.assertEqual(r.returncode,2)
        self.assertEqual(self.db.read_bytes(),before)
