import html.parser
import pathlib
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import results_index as index

ROOT = pathlib.Path(__file__).parents[1]


class TableParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr": self.row = []
        elif tag in ("td", "th") and self.row is not None: self.cell = []

    def handle_data(self, data):
        if self.cell is not None: self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell));self.cell=None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row);self.row=None


class WebDemoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = pathlib.Path(tmp.name)/"demo.sqlite"
        index.build(ROOT/"fixtures/demo.csv",self.db,"demo",
                    index.read_manifest(ROOT/"fixtures/demo-manifest.json"))
        self.server = ThreadingHTTPServer(("127.0.0.1",0),index.handler(self.db))
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.url=f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown();self.thread.join(timeout=5);self.server.server_close()

    def test_form_and_comparison_table(self):
        with urlopen(self.url,timeout=5) as response:
            page=response.read().decode()
            self.assertTrue(response.headers["Content-Type"].startswith("text/html"))
            self.assertIn("form-action 'self'",response.headers["Content-Security-Policy"])
            self.assertEqual(response.headers["Cache-Control"],"no-store")
            self.assertIn('<form method="get" action="/">',page)
        qs=urlencode({"players":"demo-a, demo-b, absent","minimum":2000,"format":"all"})
        with urlopen(self.url+"/?"+qs,timeout=5) as response:
            page=response.read().decode()
            self.assertIn("Partial export (declared)",page)
            self.assertIn("Career coverage is not verified",page)
            self.assertIn("Swipe or scroll sideways",page)
            self.assertIn("2026-01-01 to 2026-04-30",page)
            parser=TableParser();parser.feed(page)
            self.assertIn(["demo-a","2","1","1","4","2100","Present"],parser.rows)
            self.assertIn(["demo-b","0","0","0","0","—","Present"],parser.rows)
            self.assertIn(["absent","—","—","—","—","—","Not in export"],parser.rows)
            self.assertNotIn("<script",page)

    def test_long_player_ids_remain_visible_and_wrappable(self):
        # Use the maximum valid ID length. The full ID stays accessible
        # without allowing a sticky header to obscure the rest of the table.
        long_id = "x" * 80
        query = urlencode({"players": long_id + ",demo-a", "minimum": 2000})
        with urlopen(self.url + "/?" + query, timeout=5) as response:
            page = response.read().decode()
        parser = TableParser()
        parser.feed(page)
        self.assertIn([long_id, "—", "—", "—", "—", "—", "Not in export"], parser.rows)
        self.assertIn(["demo-a", "1", "1", "1", "3", "2000", "Present"], parser.rows)
        self.assertIn('<th scope="col"><span class="player-id">Player ID</span></th>', page)
        self.assertIn(f'<th scope="row"><span class="player-id">{long_id}</span></th>', page)
        self.assertIn('<th scope="row"><span class="player-id">demo-a</span></th>', page)
        self.assertRegex(
            page,
            r"@media\(max-width:600px\)\{[^}]*\}\s*th:first-child\{[^}]*\}\s*"
            r"\.player-id\{display:block;width:min\(7\.5rem,32vw\);white-space:normal;overflow-wrap:anywhere",
        )

    def test_bad_input_and_host(self):
        malicious="<script>alert(1)</script>"
        with self.assertRaises(HTTPError) as err:
            urlopen(self.url+"/?"+urlencode({"players": malicious}),timeout=5)
        self.assertEqual(err.exception.code,400)
        self.assertNotIn(malicious,err.exception.read().decode())
        with self.assertRaises(HTTPError) as err:
            urlopen(Request(self.url,headers={"Host":"attacker.example"}),timeout=5)
        self.assertEqual(err.exception.code,403)
        with self.assertRaises(HTTPError) as err:
            urlopen(Request(self.url+"/v1/compare?players=demo-a",headers={"Host":"attacker.example"}),timeout=5)
        self.assertEqual(err.exception.code,403)

    def test_unavailable_snapshot(self):
        self.db.unlink()
        with self.assertRaises(HTTPError) as err:
            urlopen(self.url+"/?players=demo-a",timeout=5)
        self.assertEqual(err.exception.code,503)
        self.assertIn("Snapshot unavailable",err.exception.read().decode())

    def test_retryable_form_errors_retain_valid_submitted_values(self):
        query=urlencode({"players":"demo-a,demo-b,","minimum":"1750","format":"quick"})
        with self.assertRaises(HTTPError) as err:
            urlopen(self.url+"/?"+query,timeout=5)
        self.assertEqual(err.exception.code,400)
        content=err.exception.read().decode()
        self.assertIn('value="demo-a,demo-b,"',content)
        self.assertIn('value="1750"',content)
        self.assertIn('<option value="quick" selected>',content)
        self.db.unlink()
        query=urlencode({"players":"demo-a,demo-b","minimum":"1750","format":"quick"})
        with self.assertRaises(HTTPError) as err:
            urlopen(self.url+"/?"+query,timeout=5)
        self.assertEqual(err.exception.code,503)
        content=err.exception.read().decode()
        self.assertIn('value="demo-a,demo-b"',content)
        self.assertIn('value="1750"',content)
        self.assertIn('<option value="quick" selected>',content)
