"""Reproducible synthetic benchmark; no US Chess data or requests."""
import argparse, collections, csv, datetime as dt, json, pathlib, random, statistics, tempfile, time
import results_index as index

def main():
    p=argparse.ArgumentParser();p.add_argument("--games",type=int,default=100000);p.add_argument("--queries",type=int,default=1000);a=p.parse_args()
    if not 1<=a.games<=1000000 or not 1<=a.queries<=10000: p.error("choose 1–1,000,000 games and 1–10,000 queries")
    rng=random.Random(20261229);players=[f"fictional-{i:03}" for i in range(512)]
    expected=collections.defaultdict(collections.Counter)
    top_win={}
    present=set()
    with tempfile.TemporaryDirectory() as directory:
        src=pathlib.Path(directory)/"synthetic.csv";db=pathlib.Path(directory)/"synthetic.sqlite"
        with src.open("w",newline="") as out:
            w=csv.writer(out);w.writerow(index.FIELDS)
            for i in range(a.games):
                white,black=rng.sample(players,2);wr=rng.randint(1000,2600);br=rng.randint(1000,2600)
                fmt=rng.choice(("R","D","Q","B"));score=rng.choice(("1-0","0-1","1/2-1/2"))
                date=(dt.date(2020,1,1)+dt.timedelta(days=i%2500)).isoformat()
                w.writerow((f"g-{i}",f"e-{i}",1,1,date,fmt,white,black,wr,br,score))
                present.update((white,black))
                # Independent direct aggregation of generator truth, not SQL.
                for player,op,won,lost in ((white,br,score=="1-0",score=="0-1"),(black,wr,score=="0-1",score=="1-0")):
                    if op>=2000:
                        result="wins" if won else "losses" if lost else "draws"
                        expected[(player,"all")][result]+=1
                        if fmt in ("R","D"): expected[(player,"regular")][result]+=1
                        if won:
                            for category in ("all","regular") if fmt in ("R","D") else ("all",):
                                key=(player,category)
                                top_win[key]=max(top_win.get(key,0),op)
        t=time.perf_counter();index.build(src,db,"synthetic-v1");build_seconds=time.perf_counter()-t
        elapsed=[]
        for i in range(a.queries):
            player=players[i%len(players)];category="all" if i%2 else "regular"
            t=time.perf_counter_ns();actual=index.query(db,player,2000,category,20)["totals"];elapsed.append((time.perf_counter_ns()-t)/1e6)
            ref=expected[(player,category)]
            assert actual=={k:ref[k] for k in ("wins","draws","losses")}|{"games":sum(ref.values())},(player,category)
        compare_elapsed=[]
        compared=0
        for category in ("regular","all"):
            for start in range(0,len(players),index.MAX_COMPARE_PLAYERS):
                group=players[start:start+index.MAX_COMPARE_PLAYERS]
                t=time.perf_counter_ns();batch=index.compare(db,group,2000,category);compare_elapsed.append((time.perf_counter_ns()-t)/1e6)
                assert [p["player_id"] for p in batch["players"]]==group
                for p in batch["players"]:
                    player=p["player_id"];ref=expected[(player,category)]
                    assert p["totals"]=={k:ref[k] for k in ("wins","draws","losses")}|{"games":sum(ref.values())}
                    assert p["highest_qualifying_win_rating"]==top_win.get((player,category))
                    assert p["present_in_snapshot"]==(player in present)
                    compared+=1
        elapsed.sort();compare_elapsed.sort()
        print(json.dumps({"synthetic_games":a.games,"queries":a.queries,"exact_comparisons_passed":a.queries,"snapshot_bytes":db.stat().st_size,"build_seconds":round(build_seconds,3),"query_median_ms":round(statistics.median(elapsed),3),"query_p95_ms":round(elapsed[max(0,(95*len(elapsed)+99)//100-1)],3),"comparison_batches":len(compare_elapsed),"comparison_player_rows_passed":compared,"comparison_p95_ms":round(compare_elapsed[max(0,(95*len(compare_elapsed)+99)//100-1)],3),"network_calls":0},indent=2))
if __name__=="__main__":main()
