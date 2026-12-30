"""Deterministic integration tests for the single-writer snapshot boundary."""
import json
import pathlib
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import results_index as index

FIXTURE = pathlib.Path(__file__).parents[1] / "fixtures/demo.csv"


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = pathlib.Path(self.tmp.name) / "index.sqlite"
        self.revised = pathlib.Path(self.tmp.name) / "revised.csv"
        self.revised.write_text(
            FIXTURE.read_text().replace("1750,2000,1-0", "1750,1999,1-0"),
            encoding="utf-8",
        )
        index.build(FIXTURE, self.db, "original")
        self.original = index.query(self.db, "demo-a", limit=2)
        index.build(self.revised, self.db, "revised")
        self.replacement = index.query(self.db, "demo-a", limit=2)
        index.build(FIXTURE, self.db, "original")
        self.assertNotEqual(self.original["totals"], self.replacement["totals"])
        self.expected = {
            self.original["snapshot_id"]: self.original,
            self.replacement["snapshot_id"]: self.replacement,
        }
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), index.handler(self.db))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def get(self, **params):
        url = (
            f"http://127.0.0.1:{self.server.server_port}"
            "/v1/players/demo-a/results?" + urlencode(params)
        )
        with urlopen(url, timeout=10) as response:
            return json.load(response)

    def test_inflight_reader_keeps_its_original_snapshot(self):
        # Pause exactly after metadata is read, but before totals are fetched.
        # SQLite and HTTP are real; a trace callback only coordinates the race.
        ready = threading.Event()
        release = threading.Event()
        timed_out = threading.Event()
        real_connect = index.sqlite3.connect

        def connect(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            if kwargs.get("uri"):
                def trace(sql):
                    if sql.startswith("SELECT p.result,count(*)"):
                        ready.set()
                        if not release.wait(10):
                            timed_out.set()
                db.set_trace_callback(trace)
            return db

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = None
            try:
                with patch.object(index.sqlite3, "connect", side_effect=connect):
                    pending = pool.submit(self.get, limit=2)
                    self.assertTrue(ready.wait(5), "reader did not reach totals query")
                    index.build(self.revised, self.db, "revised")
                # Another HTTP request can immediately observe the revised snapshot.
                self.assertEqual(self.get(limit=2), self.replacement)
            finally:
                release.set()
            self.assertIsNotNone(pending)
            self.assertEqual(pending.result(timeout=10), self.original)
            self.assertFalse(timed_out.is_set())

        with self.assertRaises(HTTPError) as err:
            self.get(limit=2, offset=2, snapshot=self.original["snapshot_id"])
        self.assertEqual(err.exception.code, 409)
        self.assertEqual(json.load(err.exception)["snapshot_id"], self.replacement["snapshot_id"])

    def test_many_readers_during_repeated_publication(self):
        # Four readers and one writer start at the same barrier. Each 200
        # response must equal the whole expected response for its version.
        start = threading.Barrier(5)

        def reader():
            start.wait(timeout=10)
            for _ in range(25):
                actual = self.get(limit=2)
                self.assertIn(actual["snapshot_id"], self.expected)
                self.assertEqual(actual, self.expected[actual["snapshot_id"]])
            return 25

        def writer():
            start.wait(timeout=10)
            for _ in range(8):
                index.build(self.revised, self.db, "revised")
                index.build(FIXTURE, self.db, "original")

        with ThreadPoolExecutor(max_workers=5) as pool:
            readers = [pool.submit(reader) for _ in range(4)]
            publication = pool.submit(writer)
            publication.result(timeout=45)
            self.assertEqual(sum(f.result(timeout=45) for f in readers), 100)
        self.assertEqual(self.get(limit=2), self.original)
