"""Small dependency-free, server-rendered local comparison demo."""
from html import escape


def e(value):
    return escape(str(value), quote=True)


STYLE = """
:root{color-scheme:light dark;font:16px system-ui,sans-serif;line-height:1.5}
body{max-width:980px;margin:0 auto;padding:clamp(16px,4vw,44px)}
h1{font-size:clamp(1.6rem,5vw,2.5rem);line-height:1.2;margin:.25em 0}
h2{font-size:1.1rem;margin-top:1.7rem}p{margin:.55em 0}
.intro{max-width:68ch} .eyebrow{font-size:.78rem;letter-spacing:.09em;text-transform:uppercase}
.notice{border-left:3px solid #ad842e;padding:.6em .85em;margin:1em 0;background:rgba(173,132,46,.08)}
form{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin:1.5rem 0}
label{display:flex;flex-direction:column;gap:4px;font-size:.9rem;font-weight:600}
.players{flex:1 1 100%}input,select,button{font:inherit;border:1px solid #8a8a8a;padding:.6em;border-radius:4px}
input[type=number]{width:8rem}button{cursor:pointer;font-weight:650}input:focus,select:focus,button:focus{outline:2px solid #5276aa;outline-offset:2px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;text-align:right}
caption{text-align:left;font-weight:600;padding:.5em 0}th,td{border-bottom:1px solid #8886;padding:.65em .45em;white-space:nowrap}
th:first-child{text-align:left}td:first-child{text-align:left}thead th{font-size:.85rem}
footer{border-top:1px solid #8886;margin-top:2rem;padding-top:1rem;font-size:.86rem}
code{overflow-wrap:anywhere}dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 12px}dt{font-weight:600}dd{margin:0;overflow-wrap:anywhere}
.error{border-left-color:#c74444}small{font-weight:400}
.scroll-hint{display:none}
@media(max-width:600px){
.scroll-hint{display:block;font-size:.85rem;margin:.2em 0 .5em}
th:first-child{position:sticky;left:0;background:Canvas;z-index:1;box-shadow:1px 0 #8886}
.player-id{display:block;width:min(7.5rem,32vw);white-space:normal;overflow-wrap:anywhere}
}
"""


def render(players="", minimum="2000", category="regular", result=None, error=None):
    choices = "".join(
        f'<option value="{part}"{" selected" if category == part else ""}>{label}</option>'
        for part, label in (
            ("regular", "Regular (including dual)"), ("all", "All rated OTB"),
            ("quick", "Quick only"), ("blitz", "Blitz only"),
        )
    )
    outcome = ""
    if error:
        outcome = f'<p class="notice error" role="alert">{e(error)}</p>'
    if result is not None:
        coverage = result["coverage"]
        details = ""
        if coverage["coverage_status"] != "unknown":
            details = (f'<dt>Source ID</dt><dd>{e(coverage["source_id"])}</dd>'
                       f'<dt>Window</dt><dd>{e(coverage["start_date"])} to {e(coverage["end_date"])} (inclusive)</dd>'
                       f'<dt>Declared rows</dt><dd>{e(coverage["expected_game_count"])}</dd>')
        statuses = {
            "unknown": "Unknown coverage (no manifest)",
            "partial": "Partial export (declared)",
            "declared_complete_for_window": "Complete within window (exporter declaration only)",
        }
        rows = []
        for p in result["players"]:
            totals = p["totals"]
            # Absent is not a confirmed zero. The API includes zero matching
            # rows, but the UI avoids suggesting an absent person's career is empty.
            if p["present_in_snapshot"]:
                cells = "".join(f'<td>{e(totals[key])}</td>' for key in ("wins","draws","losses","games"))
                highest = e(p["highest_qualifying_win_rating"]) if p["highest_qualifying_win_rating"] is not None else "—"
                cells += f'<td>{highest}</td><td>Present</td>'
            else:
                cells = '<td>—</td>' * 5 + '<td>Not in export</td>'
            rows.append(f'<tr><th scope="row"><span class="player-id">{e(p["player_id"])}</span></th>{cells}</tr>')
        outcome = f'''
        <section aria-labelledby="results-title">
        <h2 id="results-title">Results in imported snapshot</h2>
        <p class="notice"><strong>{e(statuses[coverage["coverage_status"]])}.</strong>
        Career coverage is not verified. Zero counts indicate no qualifying rows in this export, not a complete career record.</p>
        <p class="scroll-hint" id="scroll-hint">Swipe or scroll sideways to see highest win and record status.</p>
        <div class="scroll" tabindex="0" aria-label="Scrollable comparison table" aria-describedby="scroll-hint">
        <table><caption>Opponents rated at least {e(result["minimum_opponent_pre_rating"])} · {e(result["format"])}</caption>
        <thead><tr><th scope="col"><span class="player-id">Player ID</span></th><th scope="col">Wins</th><th scope="col">Draws</th>
        <th scope="col">Losses</th><th scope="col">Games</th><th scope="col">Highest win</th><th scope="col">Record</th></tr></thead>
        <tbody>{''.join(rows)}</tbody></table></div>
        <h2>Snapshot provenance</h2><dl>
        <dt>Snapshot version</dt><dd>{e(result["snapshot"]["version"])}</dd>
        <dt>Imported games</dt><dd>{e(result["snapshot"]["game_count"])}</dd>
        {details}<dt>Snapshot ID</dt><dd><code>{e(result["snapshot_id"])}</code></dd>
        </dl></section>'''
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Chess Results Index · Local demo</title><style>{STYLE}</style></head>
    <body><header><p class="eyebrow">Independent open-source prototype · read-only</p>
    <h1>Chess Results Index</h1><p class="intro">Compare historical results using one imported snapshot, without contacting a live rating service.</p></header>
    <main><form method="get" action="/">
    <label class="players">Player IDs <small>Comma separated, maximum 16</small>
    <input name="players" value="{e(players)}" placeholder="demo-a,demo-b,demo-c" maxlength="1295" required></label>
    <label>Minimum opponent rating<input name="minimum" type="number" min="1" max="4000" value="{e(minimum)}" required></label>
    <label>Format<select name="format">{choices}</select></label>
    <button type="submit">Compare</button></form>
    {outcome}
    </main><footer>Local demonstration only. The bundled fixtures are fictional. Use only authorized exports.
    No affiliation with US Chess. No external assets or tracking.</footer></body></html>'''
