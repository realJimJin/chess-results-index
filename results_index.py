"""An isolated read-only chess-results snapshot. No network fetching."""
import argparse, csv, datetime as dt, hashlib, io, json, os, pathlib, re, sqlite3, tempfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit, unquote
import web_demo

FIELDS = ("game_id","event_id","section","round","date","format","white_id","black_id","white_pre","black_pre","result")
FORMATS = {"regular": ("R","D"), "quick": ("Q",), "blitz": ("B",), "all": ("R","D","Q","B")}
ID = re.compile(r"[A-Za-z0-9_.-]{1,80}\Z")
SNAPSHOT_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}:[0-9a-f]{64}\Z")
MANIFEST_FIELDS = {"source_id","coverage_status","start_date","end_date","expected_game_count"}
MANIFEST_MAX_BYTES = 8192
MAX_COMPARE_PLAYERS = 16
MAX_PAGE_OFFSET = 1000000

class SnapshotChanged(Exception):
    def __init__(self,current):
        super().__init__("snapshot changed; restart at offset 0")
        self.current=current
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE games(game_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, section INTEGER NOT NULL,
 round INTEGER NOT NULL, date TEXT NOT NULL, format TEXT NOT NULL, white_id TEXT NOT NULL,
 black_id TEXT NOT NULL, white_pre INTEGER, black_pre INTEGER, result TEXT NOT NULL,
 UNIQUE(event_id,section,round,white_id,black_id));
CREATE TABLE perspective(player_id TEXT NOT NULL, game_id TEXT NOT NULL REFERENCES games,
 opponent_id TEXT NOT NULL, opponent_pre INTEGER, format TEXT NOT NULL, result TEXT NOT NULL,
 color TEXT NOT NULL, date TEXT NOT NULL, PRIMARY KEY(player_id,game_id));
CREATE INDEX lookup ON perspective(player_id,format,opponent_pre,result);
CREATE INDEX ordering ON perspective(player_id,date DESC,game_id);
"""
def identifier(x):
    if not isinstance(x,str) or not ID.fullmatch(x): raise ValueError("invalid identifier")
    return x
def integer(x, low, high):
    try: v=int(x)
    except (ValueError,TypeError): raise ValueError("invalid integer") from None
    if not low<=v<=high: raise ValueError("integer out of range")
    return v
def rating(x): return None if x=="" else integer(x,1,4000)
def validate(row):
    if set(row) != set(FIELDS) or None in row.values(): raise ValueError("invalid row fields")
    g,e,w,b=(identifier(row[k]) for k in ("game_id","event_id","white_id","black_id"))
    if w==b: raise ValueError("same player on both sides")
    date=dt.date.fromisoformat(row["date"]).isoformat()
    if row["date"]!=date: raise ValueError("noncanonical date")
    fmt,res=row["format"],row["result"]
    if fmt not in FORMATS["all"] or res not in ("1-0","0-1","1/2-1/2"): raise ValueError("unsupported format or game result")
    return (g,e,integer(row["section"],1,100000),integer(row["round"],1,10000),date,fmt,w,b,rating(row["white_pre"]),rating(row["black_pre"]),res)

def canonical_date(value):
    if not isinstance(value,str): raise ValueError("invalid coverage date")
    date=dt.date.fromisoformat(value).isoformat()
    if value!=date: raise ValueError("noncanonical coverage date")
    return date

def validate_manifest(value):
    if not isinstance(value,dict) or set(value)!=MANIFEST_FIELDS:
        raise ValueError("unexpected manifest fields")
    identifier(value["source_id"])
    if value["coverage_status"] not in ("partial","declared_complete_for_window"):
        raise ValueError("invalid coverage status")
    start=canonical_date(value["start_date"]); end=canonical_date(value["end_date"])
    if start>end: raise ValueError("reversed coverage dates")
    count=value["expected_game_count"]
    if type(count) is not int or not 1<=count<=2**63-1:
        raise ValueError("invalid manifest game count")
    return dict(value)

def read_manifest(path):
    with pathlib.Path(path).open("rb") as f:
        data=f.read(MANIFEST_MAX_BYTES+1)
    if len(data)>MANIFEST_MAX_BYTES: raise ValueError("manifest too large")
    def unique_pairs(pairs):
        value={}
        for key,item in pairs:
            if key in value: raise ValueError("duplicate manifest key")
            value[key]=item
        return value
    try:
        value=json.loads(data.decode("utf-8"),object_pairs_hook=unique_pairs)
    except RecursionError as exc:
        raise ValueError("manifest nesting too deep") from exc
    return validate_manifest(value)

def manifest_json(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True)

def snapshot_digest(source_sha, manifest):
    if manifest is None: return source_sha
    material=("chess-results-index-manifest-v1\n"+source_sha+"\n"+manifest_json(manifest)).encode("ascii")
    return hashlib.sha256(material).hexdigest()

def public_coverage(manifest):
    if manifest is None:
        return {"coverage_status":"unknown","career_coverage_verified":False}
    return {**manifest,"career_coverage_verified":False}

def build(source, output, version, manifest=None):
    """Publish only a new, complete snapshot; a rejected import leaves prior bytes intact."""
    identifier(version)
    if manifest is not None: manifest=validate_manifest(manifest)
    output=pathlib.Path(output).resolve()
    source=pathlib.Path(source).resolve()
    if source==output: raise ValueError("input and output must differ")
    if not output.parent.is_dir(): raise ValueError("output directory must exist")
    fd,temp=tempfile.mkstemp(prefix=".snapshot-",suffix=".sqlite",dir=output.parent);os.close(fd)
    try:
        digest=hashlib.sha256()
        count=0
        with closing(sqlite3.connect(temp)) as db, source.open("rb") as raw:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            # Hash exactly the bytes parsed; never load the whole export into memory.
            def lines():
                for line in raw:
                    digest.update(line)
                    yield line.decode("utf-8")
            reader=csv.DictReader(lines())
            if tuple(reader.fieldnames or ())!=FIELDS: raise ValueError("unexpected CSV schema")
            with db:
                for line in reader:
                    g,e,s,r,d,f,w,b,wr,br,score=validate(line)
                    if manifest is not None and not manifest["start_date"]<=d<=manifest["end_date"]:
                        raise ValueError("game outside declared coverage window")
                    db.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?,?,?,?,?)",(g,e,s,r,d,f,w,b,wr,br,score))
                    wo,bo={"1-0":("W","L"),"0-1":("L","W"),"1/2-1/2":("D","D")}[score]
                    db.executemany("INSERT INTO perspective VALUES(?,?,?,?,?,?,?,?)",[(w,g,b,br,f,wo,"W",d),(b,g,w,wr,f,bo,"B",d)])
                    count+=1
                if not count: raise ValueError("empty snapshot")
                if manifest is not None and count!=manifest["expected_game_count"]:
                    raise ValueError("game count does not match manifest")
                metadata=[("version",version),("source_sha256",digest.hexdigest()),("game_count",str(count)),("schema_version","1")]
                if manifest is not None: metadata.append(("coverage_manifest",manifest_json(manifest)))
                db.executemany("INSERT INTO meta VALUES(?,?)",metadata)
            if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("integrity check failed")
            if db.execute("SELECT count(*) FROM perspective").fetchone()[0]!=count*2: raise ValueError("perspective count mismatch")
        os.replace(temp,output)
        return {"version":version,"game_count":count,"source_sha256":digest.hexdigest(),"coverage":public_coverage(manifest)}
    finally:
        if os.path.exists(temp): os.unlink(temp)

def read_snapshot(db, snapshot_id=None):
    if snapshot_id is not None and not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise ValueError("malformed snapshot id")
    meta=dict(db.execute("SELECT key,value FROM meta"))
    if meta.get("schema_version")!="1": raise ValueError("unsupported snapshot")
    manifest=validate_manifest(json.loads(meta["coverage_manifest"])) if "coverage_manifest" in meta else None
    current=meta["version"]+":"+snapshot_digest(meta["source_sha256"],manifest)
    if snapshot_id is not None and snapshot_id!=current: raise SnapshotChanged(current)
    return {"snapshot":meta,"coverage":public_coverage(manifest),"snapshot_id":current}

def readonly_uri(database):
    return pathlib.Path(database).resolve().as_uri()+"?mode=ro&immutable=1"

def query(database, player, minimum=2000, category="all", limit=100, offset=0, snapshot_id=None):
    identifier(player)
    minimum=integer(minimum,1,4000); limit=integer(limit,1,1000);offset=integer(offset,0,MAX_PAGE_OFFSET)
    if category not in FORMATS: raise ValueError("unknown format")
    if snapshot_id is not None and not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise ValueError("malformed snapshot id")
    if offset and snapshot_id is None:
        raise ValueError("snapshot id required for subsequent pages")
    fmts=FORMATS[category]
    with closing(sqlite3.connect(readonly_uri(database),uri=True)) as db:
        db.row_factory=sqlite3.Row
        snapshot=read_snapshot(db,snapshot_id)
        present_in_snapshot=db.execute("SELECT 1 FROM perspective WHERE player_id=? LIMIT 1",(player,)).fetchone() is not None
        where=f"p.player_id=? AND p.format IN ({','.join('?' for _ in fmts)}) AND p.opponent_pre>=?"
        args=(player,*fmts,minimum)
        totals={k:0 for k in "WDL"}
        totals.update(dict(db.execute(f"SELECT p.result,count(*) FROM perspective p WHERE {where} GROUP BY p.result",args)))
        rows=db.execute(f"""SELECT p.game_id,g.event_id,g.section,g.round,p.date,p.format,
                        p.opponent_id,p.opponent_pre,p.result,p.color
                        FROM perspective p JOIN games g USING(game_id) WHERE {where}
                        ORDER BY p.date DESC,p.game_id LIMIT ? OFFSET ?""",(*args,limit,offset))
        rows=[dict(row) for row in rows]
        total=sum(totals.values())
        next_offset=offset+len(rows)
        more_matches=bool(rows) and next_offset<total
        continuation=next_offset if more_matches and next_offset<=MAX_PAGE_OFFSET else None
        return {**snapshot,"next_offset":continuation,"pagination_truncated":more_matches and continuation is None,"player_id":player,"present_in_snapshot":present_in_snapshot,"minimum_opponent_pre_rating":minimum,"format":category,
                "totals":{"wins":totals["W"],"draws":totals["D"],"losses":totals["L"],"games":sum(totals.values())},
                "limit":limit,"offset":offset,"rows":rows}

def compare(database, players, minimum=2000, category="all", snapshot_id=None):
    """One bounded, common-snapshot summary; never claim whole-career coverage."""
    if not isinstance(players,(list,tuple)) or not 1<=len(players)<=MAX_COMPARE_PLAYERS:
        raise ValueError("choose 1 to 16 player IDs")
    for player in players: identifier(player)
    if len(set(players))!=len(players): raise ValueError("duplicate player ID")
    minimum=integer(minimum,1,4000)
    if category not in FORMATS: raise ValueError("unknown format")
    fmts=FORMATS[category]
    player_placeholders=",".join("?" for _ in players)
    format_placeholders=",".join("?" for _ in fmts)
    with closing(sqlite3.connect(readonly_uri(database),uri=True)) as db:
        snapshot=read_snapshot(db,snapshot_id)
        known={row[0] for row in db.execute(
            f"SELECT DISTINCT player_id FROM perspective WHERE player_id IN ({player_placeholders})",players)}
        totals={p:{"wins":0,"draws":0,"losses":0,"games":0} for p in players}
        highest={p:None for p in players}
        sql=f"""SELECT player_id,result,count(*),max(opponent_pre) FROM perspective
                 WHERE player_id IN ({player_placeholders}) AND format IN ({format_placeholders})
                   AND opponent_pre>=? GROUP BY player_id,result"""
        for player,result,count,max_rating in db.execute(sql,(*players,*fmts,minimum)):
            totals[player][{"W":"wins","D":"draws","L":"losses"}[result]]=count
            totals[player]["games"]+=count
            if result=="W": highest[player]=max_rating
        return {**snapshot,"minimum_opponent_pre_rating":minimum,"format":category,
                "players":[{"player_id":p,"present_in_snapshot":p in known,
                            "totals":totals[p],"highest_qualifying_win_rating":highest[p]} for p in players]}

def handler(database):
    class Handler(BaseHTTPRequestHandler):
        def send_json(self,status,value):
            body=json.dumps(value,separators=(",",":")).encode()
            self.send_response(status);self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)));self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff");self.end_headers();self.wfile.write(body)
        def send_html(self,status,value):
            body=value.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers();self.wfile.write(body)
        def demo(self,query_string):
            players,minimum,category="","2000","regular"
            try:
                if not query_string:
                    return self.send_html(200,web_demo.render())
                params=parse_qs(query_string,strict_parsing=True,keep_blank_values=True,max_num_fields=3)
                # Preserve only unambiguous single submitted values; renderer escapes them.
                def supplied(key,default):
                    values=params.get(key,[])
                    return values[0] if len(values)==1 else default
                players=supplied("players",players)
                minimum=supplied("minimum",minimum)
                category=supplied("format",category)
                if set(params)-{"players","minimum","format"} or any(len(v)!=1 for v in params.values()):
                    raise ValueError("invalid demo params")
                # The HTML form is convenience; the same API validation is authoritative.
                ids=[p.strip() for p in players.split(",")]
                result=compare(database,ids,minimum,category)
                self.send_html(200,web_demo.render(players,minimum,category,result))
            except ValueError:
                self.send_html(400,web_demo.render(players,minimum,category,error="Enter 1–16 unique IDs, a rating from 1–4000 and a supported format."))
            except sqlite3.Error:
                self.send_html(503,web_demo.render(players,minimum,category,error="Snapshot unavailable. Build an authorized local snapshot first."))
        def do_GET(self):
            # Limit the loopback demo to a literal local authority. A hostile
            # DNS name resolving to loopback must not gain access.
            host=self.headers.get_all("Host",[])
            allowed={"127.0.0.1", "localhost",f"127.0.0.1:{self.server.server_port}",f"localhost:{self.server.server_port}"}
            if len(host)!=1 or host[0].lower() not in allowed:
                return self.send_json(403,{"error":"local host required"})
            try:
                u=urlsplit(self.path)
                if u.path=="/": return self.demo(u.query)
                m=re.fullmatch(r"/v1/players/([^/]+)/results",u.path)
                if not m and u.path!="/v1/compare": return self.send_json(404,{"error":"unknown route"})
                params=parse_qs(u.query,strict_parsing=True,keep_blank_values=True,max_num_fields=5)
                if any(len(v)!=1 for v in params.values()): raise ValueError("repeated query parameter")
                get=lambda k,default:params.get(k,[default])[0]
                if u.path=="/v1/compare":
                    if set(params)-{"players","minimum","format","snapshot"}: raise ValueError("invalid comparison params")
                    return self.send_json(200,compare(database,get("players","").split(","),get("minimum","2000"),get("format","all"),get("snapshot",None)))
                if set(params)-{"minimum","format","limit","offset","snapshot"}: raise ValueError("invalid query parameters")
                self.send_json(200,query(database,unquote(m.group(1)),get("minimum","2000"),get("format","all"),get("limit","100"),get("offset","0"),get("snapshot",None)))
            except SnapshotChanged as e: self.send_json(409,{"error":"snapshot_changed","snapshot_id":e.current,"restart_offset":0})
            except (ValueError,UnicodeError): self.send_json(400,{"error":"invalid request"})
            except sqlite3.Error: self.send_json(503,{"error":"snapshot unavailable"})
        def log_message(self,*args): pass
    return Handler

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="mode",required=True)
    b=sub.add_parser("build");b.add_argument("source");b.add_argument("output");b.add_argument("--version",required=True);b.add_argument("--manifest")
    q=sub.add_parser("query");q.add_argument("database");q.add_argument("player");q.add_argument("--minimum",type=int,default=2000);q.add_argument("--format",choices=FORMATS,default="all");q.add_argument("--limit",type=int,default=100);q.add_argument("--offset",type=int,default=0);q.add_argument("--snapshot")
    c=sub.add_parser("compare");c.add_argument("database");c.add_argument("players",nargs="+");c.add_argument("--minimum",type=int,default=2000);c.add_argument("--format",choices=FORMATS,default="all");c.add_argument("--snapshot")
    s=sub.add_parser("serve");s.add_argument("database");s.add_argument("--port",type=int,default=8080)
    a=p.parse_args()
    try:
        if a.mode=="build":
            manifest=None
            if a.manifest is not None:
                if not a.manifest: raise ValueError("empty manifest path")
                if pathlib.Path(a.manifest).resolve()==pathlib.Path(a.output).resolve():
                    raise ValueError("manifest and output must differ")
                manifest=read_manifest(a.manifest)
            print(json.dumps(build(a.source,a.output,a.version,manifest),indent=2))
        elif a.mode=="query": print(json.dumps(query(a.database,a.player,a.minimum,a.format,a.limit,a.offset,a.snapshot),indent=2))
        elif a.mode=="compare": print(json.dumps(compare(a.database,a.players,a.minimum,a.format,a.snapshot),indent=2))
        else:
            with ThreadingHTTPServer(("127.0.0.1",a.port),handler(a.database)) as server:
                print(f"Local demo: http://127.0.0.1:{server.server_port}",flush=True);server.serve_forever()
    except SnapshotChanged as e: p.exit(3,f"{e}; current snapshot: {e.current}\n")
    except (ValueError,sqlite3.Error,OSError) as e: p.exit(2,f"Error: {e}\n")
if __name__=="__main__": main()
