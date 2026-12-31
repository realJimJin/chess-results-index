"""Opt-in rendered mobile check; only the pinned fictional snapshot is used."""
import hashlib
import os
import pathlib
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

import results_index as index

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = {
    "demo.csv": "e1d991eaa47a414a937f40778c59019d6946a21225830905672daaf0c7309d61",
    "demo-manifest.json": "c86aa8276c9555982854ad5a7f046ef119be0a919304e9be220e4c7d0e518ef0",
}
LONG_ID = "x" * 80
ARTIFACTS = pathlib.Path(os.environ.get("CRI_VISUAL_ARTIFACTS", "artifacts/mobile-visual"))

# Measure rendered geometry and hit-test each cell's visible center.
# The row header MUST NOT cover the adjacent cell at the tested position.
GEOMETRY = """() => {
  const scroller = document.querySelector(".scroll");
  const first = scroller.querySelector("tbody tr");
  const second = scroller.querySelector("tbody tr:nth-child(2)");
  const header = first.querySelector("th[scope=row]");
  const span = header.querySelector(".player-id");
  const box = el => {
    const r = el.getBoundingClientRect();
    return {x:r.x, y:r.y, left:r.left, right:r.right, top:r.top,
            bottom:r.bottom, width:r.width, height:r.height};
  };
  const hit = el => {
    const r = box(el);
    const x = (r.left+r.right)/2;
    const y = (r.top+r.bottom)/2;
    return el.contains(document.elementFromPoint(x, y));
  };
  return {
    viewport: window.innerWidth,
    documentWidth: document.documentElement.scrollWidth,
    scrollWidth: scroller.scrollWidth,
    clientWidth: scroller.clientWidth,
    scrollLeft: scroller.scrollLeft,
    scroller: box(scroller),
    header: box(header),
    span: box(span),
    lineHeight: parseFloat(getComputedStyle(span).lineHeight),
    sticky: getComputedStyle(header).position,
    longText: span.textContent,
    firstValue: box(second.querySelector("td")),
    lastValue: box(first.querySelector("td:last-child")),
    firstHit: hit(second.querySelector("td")),
    lastHit: hit(first.querySelector("td:last-child")),
  };
}"""


class MobileVisualTests(unittest.TestCase):
    def test_fictional_comparison_at_mobile_widths(self):
        # Fail closed if either fixture changes. Review any planned fixture
        # update and its new checksum before uploading screenshots.
        for name, digest in FIXTURES.items():
            self.assertEqual(hashlib.sha256((ROOT / "fixtures" / name).read_bytes()).hexdigest(), digest,
                             "Expected the pinned fictional demo fixture")
        ARTIFACTS.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp:
            db = pathlib.Path(tmp) / "demo.sqlite"
            index.build(ROOT / "fixtures/demo.csv", db, "visual-fictional",
                        index.read_manifest(ROOT / "fixtures/demo-manifest.json"))
            server = ThreadingHTTPServer(("127.0.0.1", 0), index.handler(db))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    try:
                        for width in (320, 390):
                            with self.subTest(width=width):
                                self.check_width(browser, base, width)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    def check_width(self, browser, base, width):
        context = browser.new_context(viewport={"width": width, "height": 900},
                                      device_scale_factor=1, service_workers="block")
        network_violations = []
        page_errors = []

        def allow_loopback_only(route):
            url = urlsplit(route.request.url)
            if (f"{url.scheme}://{url.netloc}" == base
                    and url.path in ("/", "/favicon.ico")):
                route.continue_()
            else:
                network_violations.append(route.request.url)
                route.abort()

        context.route("**/*", allow_loopback_only)
        try:
            page = context.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            response = page.goto(base, wait_until="load")
            self.assertEqual(response.status, 200)
            page.locator('input[name="players"]').fill(f"{LONG_ID},demo-a")
            page.locator('input[name="minimum"]').fill("2000")
            page.locator('select[name="format"]').select_option("regular")
            with page.expect_navigation(wait_until="load") as navigation:
                page.get_by_role("button", name="Compare").click()
            self.assertEqual(navigation.value.status, 200)
            self.assertTrue(page.get_by_text("Partial export (declared).").is_visible())
            self.assertEqual(
                page.locator("tbody tr").evaluate_all(
                    "(rows) => rows.map(row => Array.from(row.cells, c => c.textContent))"),
                [[LONG_ID, "—", "—", "—", "—", "—", "Not in export"],
                 ["demo-a", "1", "1", "1", "3", "2000", "Present"]],
            )
            scroll = page.locator(".scroll")
            scroll.scroll_into_view_if_needed()
            initial = page.evaluate(GEOMETRY)
            self.assertEqual(initial["viewport"], width)
            self.assertLessEqual(initial["documentWidth"], width)
            self.assertGreater(initial["scrollWidth"], initial["clientWidth"])
            self.assertAlmostEqual(initial["scrollLeft"], 0, delta=1)
            self.assertEqual(initial["sticky"], "sticky")
            self.assertEqual(initial["longText"], LONG_ID)
            self.assertGreater(initial["span"]["height"], initial["lineHeight"] * 2)
            self.assertLessEqual(initial["span"]["width"], width * 0.32 + 1)
            self.assertLessEqual(initial["header"]["right"], initial["firstValue"]["left"] + 1)
            self.assertLessEqual(initial["firstValue"]["right"], initial["scroller"]["right"] + 1)
            self.assertTrue(initial["firstHit"], "Wins cell is obscured at start")
            page.screenshot(path=str(ARTIFACTS / f"mobile-{width}-start.png"), full_page=True)

            scroll.evaluate("(el) => { el.scrollLeft = el.scrollWidth; }")
            page.wait_for_function(
                """() => {
                    const el = document.querySelector(".scroll");
                    return el.scrollLeft >= el.scrollWidth - el.clientWidth - 1;
                }"""
            )
            final = page.evaluate(GEOMETRY)
            self.assertGreater(final["scrollLeft"], 0)
            self.assertAlmostEqual(final["header"]["x"], initial["header"]["x"], delta=1.5)
            self.assertLessEqual(final["header"]["right"], final["lastValue"]["left"] + 1)
            self.assertLessEqual(final["lastValue"]["right"], final["scroller"]["right"] + 1)
            self.assertTrue(final["lastHit"], "Record cell is obscured when scrolled")
            self.assertLessEqual(final["documentWidth"], width)
            page.screenshot(path=str(ARTIFACTS / f"mobile-{width}-scrolled.png"), full_page=True)
            self.assertEqual(network_violations, [], "A non-demo page request was blocked")
            self.assertEqual(page_errors, [])
        finally:
            context.close()
