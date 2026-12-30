import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import results_index as index

ROOT = pathlib.Path(__file__).parents[1]
FIXTURE = ROOT / "fixtures/demo.csv"
PLAYERS = ["demo-a", "demo-b", "demo-c", "absent"]


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = pathlib.Path(self.tmp.name) / "index.sqlite"
        index.build(FIXTURE, self.db, "demo",
                    index.read_manifest(ROOT / "fixtures/demo-manifest.json"))

    def test_matches_single_queries_and_distinguishes_absent_players(self):
        for category in index.FORMATS:
            for minimum in (1, 1999, 2000, 2200):
                result = index.compare(self.db, PLAYERS, minimum, category)
                self.assertEqual([p["player_id"] for p in result["players"]], PLAYERS)
                for player in result["players"]:
                    q = index.query(self.db, player["player_id"], minimum, category)
                    self.assertEqual(result["snapshot_id"], q["snapshot_id"])
                    self.assertEqual(result["coverage"], q["coverage"])
                    self.assertEqual(player["totals"], q["totals"])
                    wins = [g["opponent_pre"] for g in q["rows"] if g["result"] == "W"]
                    self.assertEqual(player["highest_qualifying_win_rating"], max(wins, default=None))
        q = index.compare(self.db, PLAYERS)
        self.assertEqual(q["players"][0]["highest_qualifying_win_rating"], 2100)
        self.assertTrue(q["players"][1]["present_in_snapshot"])
        self.assertEqual(q["players"][1]["totals"]["games"], 0)
        self.assertFalse(q["players"][3]["present_in_snapshot"])
        self.assertFalse(q["coverage"]["career_coverage_verified"])

    def test_bounded_and_validated(self):
        for players in ([], ["x"] * 2, ["bad player"], ["p"+str(i) for i in range(17)], "demo-a"):
            with self.subTest(players=players):
                with self.assertRaises(ValueError):
                    index.compare(self.db, players)
        for minimum, category in ((0, "all"), (2000, "online")):
            with self.assertRaises(ValueError):
                index.compare(self.db, PLAYERS, minimum, category)
        self.assertEqual(len(index.compare(self.db, ["p"+str(i) for i in range(16)])["players"]), 16)

    def test_cli_and_http(self):
        result = subprocess.run(
            [sys.executable, str(ROOT/"results_index.py"), "compare", str(self.db), *PLAYERS],
            capture_output=True, text=True, check=True)
        expected = index.compare(self.db, PLAYERS)
        self.assertEqual(json.loads(result.stdout), expected)
        with ThreadingHTTPServer(("127.0.0.1", 0), index.handler(self.db)) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            url = f"http://127.0.0.1:{server.server_port}/v1/compare?"
            try:
                with urlopen(url+urlencode({"players":",".join(PLAYERS)}),timeout=5) as res:
                    self.assertEqual(json.load(res), expected)
                for query in ("players=demo-a,demo-a","players=demo-a&players=demo-b","players=","players=demo-a&offset=1"):
                    with self.assertRaises(HTTPError) as err:
                        urlopen(url+query,timeout=5)
                    self.assertEqual(err.exception.code,400)
                index.build(FIXTURE,self.db,"new")
                with self.assertRaises(HTTPError) as err:
                    urlopen(url+urlencode({"players":"demo-a,demo-b","snapshot":expected["snapshot_id"]}),timeout=5)
                self.assertEqual(err.exception.code,409)
                self.assertNotIn("players",json.load(err.exception))
            finally:
                server.shutdown()
                t.join()

    def test_comparison_cannot_mix_versions_even_if_source_replaced_midrequest(self):
        before = index.compare(self.db, PLAYERS, minimum=1750)
        revised = pathlib.Path(self.tmp.name)/"revised.csv"
        revised.write_text(FIXTURE.read_text().replace("1750,2000,1-0","1750,1700,0-1"))
        manifest = index.read_manifest(ROOT/"fixtures/demo-manifest.json")
        read_snapshot = index.read_snapshot
        def replace_after_metadata(db, snapshot_id=None):
            old = read_snapshot(db, snapshot_id)
            index.build(revised,self.db,"revised",manifest)
            return old
        # Real DB replacement between metadata and grouped queries, same connection.
        with patch.object(index,"read_snapshot",side_effect=replace_after_metadata):
            during = index.compare(self.db, PLAYERS, minimum=1750)
        self.assertEqual(during,before)
        after = index.compare(self.db, PLAYERS, minimum=1750)
        self.assertNotEqual(after["snapshot_id"], before["snapshot_id"])
        self.assertNotEqual(after["players"],before["players"])
