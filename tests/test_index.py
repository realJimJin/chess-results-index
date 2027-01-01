import csv, hashlib, json, pathlib, sqlite3, tempfile, threading, unittest, subprocess, sys
from urllib.request import urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
import results_index as r
FIXTURE=pathlib.Path(__file__).parents[1]/"fixtures/demo.csv"
class IndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=pathlib.Path(self.tmp.name)/"index.sqlite"
        self.meta=r.build(FIXTURE,self.db,"demo-v1")
    def tearDown(self): self.tmp.cleanup()
    def test_regular_dual_once_exact_threshold(self):
        q=r.query(self.db,"demo-a",2000,"regular")
        self.assertEqual(q["totals"],{"wins":1,"draws":1,"losses":1,"games":3})
        self.assertEqual({x["game_id"] for x in q["rows"]},{"fictional-1","fictional-2","fictional-6"})
    def test_all_modes_and_unrated_excluded(self):
        self.assertEqual(r.query(self.db,"demo-a")["totals"],{"wins":2,"draws":1,"losses":1,"games":4})
        self.assertEqual(r.query(self.db,"demo-a",1999,"quick")["totals"]["wins"],1)
        self.assertEqual(r.query(self.db,"demo-a",1,"quick")["totals"]["wins"],1)
    def test_opponent_pre_rating_is_perspective_specific(self):
        self.assertEqual(r.query(self.db,"demo-b",2000)["totals"]["games"],0)
        self.assertEqual(r.query(self.db,"demo-b",1750)["totals"]["losses"],1)
    def test_presence_distinguishes_present_zero_from_absent(self):
        for player in ("demo-a","demo-b","missing-fictional"):
            for minimum in (1,1999,2000,2200):
                for category in ("all","regular","quick","blitz"):
                    with self.subTest(player=player,minimum=minimum,category=category):
                        q=r.query(self.db,player,minimum,category)
                        c=r.compare(self.db,[player],minimum,category,snapshot_id=q["snapshot_id"])["players"][0]
                        self.assertIs(q["present_in_snapshot"],player!="missing-fictional")
                        self.assertEqual(q["present_in_snapshot"],c["present_in_snapshot"])
                        self.assertEqual(q["totals"],c["totals"])
        for player,expected in (("demo-b",True),("missing-fictional",False)):
            q=r.query(self.db,player)
            self.assertIs(q["present_in_snapshot"],expected)
            self.assertEqual(q["totals"]["games"],0)
            self.assertEqual(q["rows"],[])
            cli=subprocess.run([sys.executable,"-B",str(FIXTURE.parents[1]/"results_index.py"),"query",str(self.db),player],
                               capture_output=True,check=True,timeout=5)
            self.assertEqual(json.loads(cli.stdout),q)
    def test_pagination_and_hash(self):
        full=r.query(self.db,"demo-a")
        first=r.query(self.db,"demo-a",limit=2);second=r.query(self.db,"demo-a",limit=2,offset=2,snapshot_id=first["snapshot_id"])
        self.assertEqual(first["rows"]+second["rows"],full["rows"])
        self.assertEqual(first["totals"],second["totals"])
        self.assertIs(first["present_in_snapshot"],True)
        self.assertIs(second["present_in_snapshot"],True)
        self.assertEqual(first["next_offset"],2)
        self.assertIsNone(second["next_offset"])
        self.assertEqual(full["snapshot"]["source_sha256"],hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
    def test_invalid_import_preserves_previous_snapshot(self):
        b=self.db.read_bytes()
        source=pathlib.Path(self.tmp.name)/"bad.csv"
        source.write_text(FIXTURE.read_text()+FIXTURE.read_text().splitlines()[1]+"\n")
        with self.assertRaises(sqlite3.IntegrityError): r.build(source,self.db,"bad")
        self.assertEqual(b,self.db.read_bytes())
        source.write_text(FIXTURE.read_text().replace("1-0","forfeit",1))
        with self.assertRaises(ValueError): r.build(source,self.db,"bad")
        self.assertEqual(b,self.db.read_bytes())
    def test_validation(self):
        for args in [("demo-a",0,"all"),("demo-a",2000,"online"),("x' OR 1=1",2000,"all")]:
            with self.assertRaises(ValueError): r.query(self.db,*args)
        self.assertEqual(r.query(self.db,"nonexistent")["totals"]["games"],0)
    def test_rebuild_new_version(self):
        r.build(FIXTURE,self.db,"demo-v2")
        self.assertEqual(r.query(self.db,"demo-a")["snapshot"]["version"],"demo-v2")
    def test_revised_export_requires_restart_not_mixed_pages(self):
        old=r.query(self.db,"demo-a",limit=2)
        replacement=pathlib.Path(self.tmp.name)/"rerated.csv"
        # Fictional rerate changes an opponent below the threshold.
        replacement.write_text(FIXTURE.read_text().replace("1750,2000,1-0","1750,1999,1-0"))
        # Even reuse of the human version label cannot hide the changed hash.
        r.build(replacement,self.db,"demo-v1")
        new=r.query(self.db,"demo-a",limit=2)
        self.assertNotEqual(old["snapshot_id"],new["snapshot_id"])
        self.assertEqual(new["totals"]["wins"],1)
        with self.assertRaises(r.SnapshotChanged) as err:
            r.query(self.db,"demo-a",limit=2,offset=2,snapshot_id=old["snapshot_id"])
        self.assertEqual(err.exception.current,new["snapshot_id"])
        with self.assertRaises(ValueError):
            r.query(self.db,"demo-a",offset=2)
        with self.assertRaises(ValueError):
            r.query(self.db,"demo-a",snapshot_id="malformed")
        tail=r.query(self.db,"demo-a",limit=2,offset=new["next_offset"],snapshot_id=new["snapshot_id"])
        self.assertEqual(new["rows"]+tail["rows"],r.query(self.db,"demo-a")["rows"])

    def test_http_stale_snapshot_conflict(self):
        old=r.query(self.db,"demo-a",limit=1)
        r.build(FIXTURE,self.db,"demo-v2")
        with ThreadingHTTPServer(("127.0.0.1",0),r.handler(self.db)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                base=f"http://127.0.0.1:{server.server_port}/v1/players/demo-a/results?"
                with self.assertRaises(HTTPError) as err:
                    urlopen(base+urlencode({"offset":1,"snapshot":old["snapshot_id"]}),timeout=5)
                self.assertEqual(err.exception.code,409)
                payload=json.load(err.exception)
                self.assertEqual(payload["restart_offset"],0)
                self.assertNotIn("rows",payload)
                with urlopen(base+urlencode({"snapshot":payload["snapshot_id"],"limit":1}),timeout=5) as res:
                    self.assertEqual(json.load(res)["next_offset"],1)
            finally: server.shutdown();t.join()
    def test_http_roundtrip(self):
        with ThreadingHTTPServer(("127.0.0.1",0),r.handler(self.db)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                base=f"http://127.0.0.1:{server.server_port}"
                with urlopen(base+"/v1/players/demo-a/results?format=regular&minimum=2000",timeout=5) as res:
                    payload=json.load(res)
                    self.assertEqual(payload["totals"]["wins"],1)
                    self.assertIs(payload["present_in_snapshot"],True)
                for player,expected in (("demo-b",True),("missing-fictional",False)):
                    with urlopen(base+"/v1/players/"+player+"/results",timeout=5) as res:
                        payload=json.load(res)
                        self.assertEqual(payload,r.query(self.db,player))
                        self.assertIs(payload["present_in_snapshot"],expected)
                        self.assertEqual(payload["totals"]["games"],0)
                for path,code in [("/bad",404),("/v1/players/demo-a/results?limit=99999",400),("/v1/players/demo-a/results?minimum=2000&minimum=1000",400)]:
                    with self.assertRaises(HTTPError) as err:urlopen(base+path,timeout=5)
                    self.assertEqual(err.exception.code,code)
            finally: server.shutdown();t.join()
if __name__=="__main__": unittest.main()
