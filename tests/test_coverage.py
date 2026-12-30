import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import results_index as index

ROOT = pathlib.Path(__file__).parents[1]
FIXTURE = ROOT / "fixtures/demo.csv"
MANIFEST = ROOT / "fixtures/demo-manifest.json"


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = pathlib.Path(self.tmp.name) / "index.sqlite"
        self.manifest = index.read_manifest(MANIFEST)

    def test_absence_is_unknown_and_not_career_complete(self):
        index.build(FIXTURE, self.db, "same")
        q = index.query(self.db, "demo-a")
        self.assertEqual(q["coverage"], {
            "coverage_status": "unknown",
            "career_coverage_verified": False,
        })
        self.assertEqual(q["snapshot_id"], "same:" + q["snapshot"]["source_sha256"])

    def test_declared_window_never_certifies_career(self):
        m = {**self.manifest, "coverage_status": "declared_complete_for_window"}
        index.build(FIXTURE, self.db, "demo", m)
        q = index.query(self.db, "demo-a")
        self.assertEqual(q["coverage"], {**m, "career_coverage_verified": False})
        self.assertEqual(q["totals"]["games"], 4)
        empty = index.query(self.db, "unknown-player")
        self.assertFalse(empty["coverage"]["career_coverage_verified"])
        self.assertEqual(empty["totals"]["games"], 0)

    def test_manifest_only_change_invalidates_old_pagination(self):
        index.build(FIXTURE, self.db, "same", self.manifest)
        old = index.query(self.db, "demo-a", limit=1)
        m = {**self.manifest, "end_date": "2026-05-01"}
        index.build(FIXTURE, self.db, "same", m)
        new = index.query(self.db, "demo-a", limit=1)
        self.assertEqual(old["snapshot"]["source_sha256"], new["snapshot"]["source_sha256"])
        self.assertNotEqual(old["snapshot_id"], new["snapshot_id"])
        with self.assertRaises(index.SnapshotChanged):
            index.query(self.db, "demo-a", offset=1, snapshot_id=old["snapshot_id"])
        # Key order is not semantic provenance.
        index.build(FIXTURE, self.db, "same", dict(reversed(list(m.items()))))
        self.assertEqual(index.query(self.db, "demo-a")["snapshot_id"], new["snapshot_id"])

    def test_rejected_manifest_leaves_prior_snapshot_unchanged(self):
        index.build(FIXTURE, self.db, "demo", self.manifest)
        before = self.db.read_bytes()
        for overrides in (
            {"expected_game_count": 7}, {"expected_game_count": True},
            {"expected_game_count": 6.0}, {"start_date": "2026-02-01"},
            {"end_date": "2025-01-01"}, {"source_id": "private name"},
            {"career_coverage_verified": True}, {"coverage_status": "complete_career"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    index.build(FIXTURE, self.db, "bad", {**self.manifest, **overrides})
                self.assertEqual(self.db.read_bytes(), before)

    def test_cli_manifest_and_duplicate_json_rejection(self):
        cmd = [sys.executable, str(ROOT / "results_index.py"), "build",
               str(FIXTURE), str(self.db), "--version", "demo", "--manifest"]
        response = subprocess.run(cmd + [str(MANIFEST)], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(response.stdout)["coverage"]["coverage_status"], "partial")
        before = self.db.read_bytes()
        bad = pathlib.Path(self.tmp.name) / "bad.json"
        bad.write_text(MANIFEST.read_text().replace('"expected_game_count": 6',
                        '"expected_game_count": 7, "expected_game_count": 6'))
        error = subprocess.run(cmd + [str(bad)], capture_output=True, text=True)
        self.assertEqual(error.returncode, 2)
        self.assertEqual(self.db.read_bytes(), before)
        bad.write_bytes(b" " * (index.MANIFEST_MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            index.read_manifest(bad)

    def test_http_reports_coverage_and_rejects_stale_manifest_page(self):
        index.build(FIXTURE, self.db, "same", self.manifest)
        with ThreadingHTTPServer(("127.0.0.1", 0), index.handler(self.db)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/v1/players/demo-a/results?"
                with urlopen(url + "limit=1", timeout=5) as response:
                    first = json.load(response)
                self.assertEqual(first["coverage"]["coverage_status"], "partial")
                self.assertFalse(first["coverage"]["career_coverage_verified"])
                index.build(FIXTURE, self.db, "same",
                            {**self.manifest, "coverage_status": "declared_complete_for_window"})
                with self.assertRaises(HTTPError) as err:
                    urlopen(url + urlencode({"offset": 1, "snapshot": first["snapshot_id"]}), timeout=5)
                self.assertEqual(err.exception.code, 409)
                current = json.load(err.exception)["snapshot_id"]
                with urlopen(url + urlencode({"snapshot": current, "limit": 1}), timeout=5) as response:
                    fresh = json.load(response)
                self.assertEqual(fresh["coverage"]["coverage_status"], "declared_complete_for_window")
                self.assertFalse(fresh["coverage"]["career_coverage_verified"])
            finally:
                server.shutdown()
                thread.join(timeout=5)
