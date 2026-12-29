"""An isolated read-only chess-results snapshot. No network fetching."""
import argparse, csv, datetime as dt, hashlib, io, json, os, pathlib, re, sqlite3, tempfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit, unquote

FIELDS = ("game_id","event_id","section","round","date","format","white_id","black_id","white_pre","black_pre","result")
FORMATS = {"regular": ("R","D"), "quick": ("Q",), "blitz": ("B",), "all": ("R","D","Q","B")}
ID = re.compile(r"[A-Za-z0-9_.-]{1,80}\Z")
SNAPSHOT_ID = re.compile(r"[A-Za-z0-9_.-]{1,80}:[0-9a-f]{64}\Z")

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

def build(source, output, version):
    """Publish only a new, complete snapshot; a rejected import leaves prior bytes intact."""
    identifier(version)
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
                    db.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?,?,?,?,?)",(g,e,s,r,d,f,w,b,wr,br,score))
                    wo,bo={"1-0":("W","L"),"0-1":("L","W"),"1/2-1/2":("D","D")}[score]
                    db.executemany("INSERT INTO perspective VALUES(?,?,?,?,?,?,?,?)",[(w,g,b,br,f,wo,"W",d),(b,g,w,wr,f,bo,"B",d)])
                    count+=1
                if not count: raise ValueError("empty snapshot")
                db.executemany("INSERT INTO meta VALUES(?,?)",[("version",version),("source_sha256",digest.hexdigest()),("game_count",str(count)),("schema_version","1")])
            if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("integrity check failed")
            if db.execute("SELECT count(*) FROM perspective").fetchone()[0]!=count*2: raise ValueError("perspective count mismatch")
        os.replace(temp,output)
        return {"version":version,"game_count":count,"source_sha256":digest.hexdigest()}
    finally:
        if os.path.exists(temp): os.unlink(temp)

def query(database, player, minimum=2000, category="all", limit=100, offset=0, snapshot_id=None):
    identifier(player)
    minimum=integer(minimum,1,4000); limit=integer(limit,1,1000);offset=integer(offset,0,1000000)
    if category not in FORMATS: raise ValueError("unknown format")
    if snapshot_id is not None and not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise ValueError("malformed snapshot id")
    if offset and snapshot_id is None:
        raise ValueError("snapshot id required for subsequent pages")
    fmts=FORMATS[category]
    uri=pathlib.Path(database).resolve().as_uri()+"?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.row_factory=sqlite3.Row
        meta=dict(db.execute("SELECT key,value FROM meta"))
        if meta.get("schema_version")!="1": raise ValueError("unsupported snapshot")
        current=meta["version"]+":"+meta["source_sha256"]
        if snapshot_id is not None and snapshot_id!=current:
            raise SnapshotChanged(current)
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
        return {"snapshot":meta,"snapshot_id":current,"next_offset":next_offset if rows and next_offset<total and next_offset<=1000000 else None,"player_id":player,"minimum_opponent_pre_rating":minimum,"format":category,
                "totals":{"wins":totals["W"],"draws":totals["D"],"losses":totals["L"],"games":sum(totals.values())},
                "limit":limit,"offset":offset,"rows":rows}

def handler(database):
    class Handler(BaseHTTPRequestHandler):
        def send_json(self,status,value):
            body=json.dumps(value,separators=(",",":")).encode()
            self.send_response(status);self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)));self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(body)
        def do_GET(self):
            try:
                u=urlsplit(self.path)
                m=re.fullmatch(r"/v1/players/([^/]+)/results",u.path)
                if not m: return self.send_json(404,{"error":"unknown route"})
                params=parse_qs(u.query,strict_parsing=True,keep_blank_values=True,max_num_fields=5)
                if set(params)-{"minimum","format","limit","offset","snapshot"} or any(len(v)!=1 for v in params.values()): raise ValueError("invalid query parameters")
                get=lambda k,default:params.get(k,[default])[0]
                self.send_json(200,query(database,unquote(m.group(1)),get("minimum","2000"),get("format","all"),get("limit","100"),get("offset","0"),get("snapshot",None)))
            except SnapshotChanged as e: self.send_json(409,{"error":"snapshot_changed","snapshot_id":e.current,"restart_offset":0})
            except (ValueError,UnicodeError): self.send_json(400,{"error":"invalid request"})
            except sqlite3.Error: self.send_json(503,{"error":"snapshot unavailable"})
        def log_message(self,*args): pass
    return Handler

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest="mode",required=True)
    b=sub.add_parser("build");b.add_argument("source");b.add_argument("output");b.add_argument("--version",required=True)
    q=sub.add_parser("query");q.add_argument("database");q.add_argument("player");q.add_argument("--minimum",type=int,default=2000);q.add_argument("--format",choices=FORMATS,default="all");q.add_argument("--limit",type=int,default=100);q.add_argument("--offset",type=int,default=0);q.add_argument("--snapshot")
    s=sub.add_parser("serve");s.add_argument("database");s.add_argument("--port",type=int,default=8080)
    a=p.parse_args()
    try:
        if a.mode=="build": print(json.dumps(build(a.source,a.output,a.version),indent=2))
        elif a.mode=="query": print(json.dumps(query(a.database,a.player,a.minimum,a.format,a.limit,a.offset,a.snapshot),indent=2))
        else:
            with ThreadingHTTPServer(("127.0.0.1",a.port),handler(a.database)) as server:
                print(f"Local demo: http://127.0.0.1:{server.server_port}",flush=True);server.serve_forever()
    except SnapshotChanged as e: p.exit(3,f"{e}; current snapshot: {e.current}\n")
    except (ValueError,sqlite3.Error,OSError) as e: p.exit(2,f"Error: {e}\n")
if __name__=="__main__": main()
