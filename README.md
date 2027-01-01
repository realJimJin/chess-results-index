# Chess Results Index

An independent, free proof of concept for separating historical chess analytics from the live tournament-rating system.

US Chess [temporarily lowered API limits in November 2026](https://new.uschess.org/news/us-chess-api-limits-lowered) because automated third-party traffic was interfering with tournament operations. Its [developer discussion](https://forum.uschess.org/t/rest-api-access-crosstables/62077) identifies tournament crosstables as an area for future API work. This project proposes a read-only query layer that can be built from an **authorized** versioned export without querying the live ratings service.

This is not affiliated with or endorsed by US Chess. No US Chess records, credentials, personal data, API calls or scraped data are included. The dataset is deliberately fictional.

## What it demonstrates

- One source record per actual played game; dual-rated games counted once in regular and all OTB views.
- Opponent's actual pre-event rating in that game's rating category, rather than today's rating.
- Direct player-level win/draw/loss totals and paginated game rows; no per-section API fan-out.
- A version and SHA-256 for each retained source export; a validated new SQLite snapshot replaces the old one atomically.
- Read-only, indexed queries; completed snapshot imports and reads are isolated from the tournament-rating source. No network calls to the source.

## Run locally

Python 3.10+ and SQLite from the standard library; no dependencies or accounts.

```sh
python -m unittest discover -s tests -v
python results_index.py build fixtures/demo.csv demo.sqlite --version demo-v1
python results_index.py query demo.sqlite demo-a --minimum 2000 --format regular
python results_index.py serve demo.sqlite --port 8080
curl 'http://127.0.0.1:8080/v1/players/demo-a/results?minimum=2000&format=all'
python benchmark.py
```

The fictional demo player has 1 regular win, 1 regular draw and 1 regular loss against opponents rated 2000 or above; across all rated OTB formats, 2 wins, 1 draw, 1 loss. Unrated opponents and an opponent rated 1999 are excluded.

The REST demonstration listens only on localhost; it is not a production-ready public server. A query response includes source version/hash, game count for the imported snapshot, requested filter, result totals and stable per-snapshot pagination. The additive boolean `present_in_snapshot` is true when the player appears in any imported game, independent of rating threshold, format or pagination. A present player can have zero qualifying games; an absent player also returns zero matching rows but has `present_in_snapshot: false`. It does not assert that the export covers a player's complete career. The response includes a content-bound `snapshot_id` (version + digest binding source bytes and any coverage manifest) and `next_offset`. All subsequent pages must include that ID. If the 1,000,000 offset cap prevents access to additional matching rows, `next_offset` is null and `pagination_truncated` is true; null with false means ordinary exhaustion. If a rerate/replacement has changed the snapshot, the API returns HTTP 409 (`snapshot_changed`) with the new ID and no rows; restart at offset 0. Missing or malformed IDs on later pages return 400. The CLI uses `--snapshot` and exits 3 on a stale snapshot. This prevents a client from combining pages and totals across revisions. A reused human version label cannot hide changed source bytes or coverage metadata. Clients must also retain their original player/format/threshold filters. Queries use one immutable read-only connection per request. Snapshots are atomically replaced by a single writer on the same filesystem. The publication integration tests verify two cases on a local Linux filesystem: an in-flight HTTP reader paused between metadata and totals while a new snapshot is published, and 100 HTTP reads from four readers racing 16 snapshot replacements. Each response must exactly match one complete version; a stale subsequent page returns 409. This is a correctness check, not a performance or cross-platform filesystem guarantee. Multi-writer coordination, crash durability and historical-version retention remain production work.

## Browser demo

Build the fictional snapshot, launch the local service, and open the comparison page:

```sh
python results_index.py build fixtures/demo.csv demo.sqlite --version demo-v1 --manifest fixtures/demo-manifest.json
python results_index.py serve demo.sqlite --port 8080
```

Visit [localhost:8080](http://127.0.0.1:8080/) or [run the fictional comparison](http://127.0.0.1:8080/?players=demo-a%2Cdemo-b%2Cdemo-c&minimum=2000&format=all). The server-rendered form uses the same bounded compare function; no JavaScript, external assets, accounts or tracking. An absent player is displayed with dashes, not misleading zeros, and coverage/provenance is shown alongside results. Loopback-only server access additionally rejects non-local Host headers; the demo is not authentication, authorization or a production public service. Use only approved local data.

### Preview (fictional data)

![Desktop screenshot of the local chess comparison dashboard using fictional demo-a, demo-e, and absent records.](docs/comparison-desktop.png)

The real local browser form was exercised in headless Chromium on 1280px and 390px viewports. The example shows a 1999-rated opponent excluded at a 2000 threshold, plus a missing player represented with dashes. On mobile the table scrolls horizontally while player IDs remain visible ([mobile](docs/comparison-mobile.png), [scrolled](docs/comparison-mobile-scrolled.png)). No requests left the local service. This is a rendered demonstration of the fictional fixture, not live US Chess records.

## Side-by-side results

Compare up to 16 distinct player IDs with one common threshold and rating category, in requested order:

```sh
python results_index.py compare demo.sqlite demo-a demo-b demo-c --minimum 2000 --format regular
curl 'http://127.0.0.1:8080/v1/compare?players=demo-a,demo-b,demo-c&minimum=2000&format=regular'
```

Each row includes wins, draws, losses, total games, highest qualifying opponent rating in a victory (or null), and whether the player is present in the imported data. An absent player is distinguished from a present player with no matches, but neither tells us a player's complete career history. All rows and provenance come from one immutable read connection, with grouped aggregate queries instead of per-player HTTP fan-out. The optional snapshot token (CLI `--snapshot`, HTTP `snapshot`) lets clients tie a comparison to another request; a stale token returns 409 in HTTP. A shared threshold avoids contradictory comparisons based on different cutoffs. Duplicate IDs, more than 16 IDs, malformed IDs and comparison pagination parameters are rejected. The synthetic benchmark additionally checks 1,024 player-category comparison rows across 64 batches against an independent in-memory reference, including highest wins and presence.

## Coverage manifest

Without a manifest, every query and build response reports `coverage_status: unknown` and `career_coverage_verified: false`. A zero-game result only means zero matching rows in the imported snapshot, not zero games in a person's career.

An optional exporter-supplied JSON manifest records a non-sensitive public source ID, declared date window (inclusive), exact expected count of played-game records, and coverage status. Try the fictional example:

```sh
python results_index.py build fixtures/demo.csv demo.sqlite --version demo-v1 --manifest fixtures/demo-manifest.json
python results_index.py query demo.sqlite demo-a
```

Allowed statuses are `partial` and `declared_complete_for_window`. The latter is the exporter's declaration about its own scope, **not independent verification that every event/player is included**. The API never certifies complete career coverage. The manifest schema rejects extra fields, duplicate keys, invalid boundaries, invalid counts and out-of-window games. An inconsistent import leaves the last valid snapshot untouched. The CLI rejects an explicitly empty manifest path or a manifest path identical to the output, preserving the source metadata. The source SHA-256 remains a hash of exact CSV bytes; when a manifest is present the versioned pagination identity additionally binds its canonical JSON representation using a domain-separated SHA-256. Changing only the coverage manifest invalidates old page tokens. Legacy snapshots without a manifest remain readable with unknown coverage and their original snapshot IDs. No external manifest registry, signature or authorization service is implemented.

## Local benchmark

A deterministic synthetic run (seed 20261229) generated 100,000 fictional games and 1,000 queries, compared against an independently accumulated in-memory reference. On the development machine:

| Measurement | Result |
| --- | ---: |
| Exact comparisons | 1,000 / 1,000 |
| Snapshot build | 8.001 s |
| Snapshot size | 49,659,904 bytes |
| Median local query | 0.636 ms |
| p95 local query | 1.945 ms |
| Live US Chess requests | 0 |

These are illustrative single-machine timings, not a load test, SLA, or claim about the full US Chess corpus. The benchmark checks query totals; unit tests exercise row identities, dual rating, threshold, version-guarded pagination, validated replacement, and the local HTTP route.

## Proposed production flow

```
Authorized, policy-filtered export
  -> validate source identity and snapshot version
  -> build independent indexed snapshot
  -> test and promote version
  -> serve read-only historical queries (cacheable/versioned)
```

The source of truth stays with US Chess. A production implementation should agree on data scope and access policy, stable source game identities, revisions/rerates, provenance, coverage, redaction/deletion, identity handling, quota controls, authentication, metrics, load testing, and deployment/rollback. Import only completed actually played OTB games; upstream normalization must exclude online games, byes, forfeits and duplicates before producing the CSV. The import rejects duplicate IDs and duplicate event/section/round/white/black keys; it cannot establish whether distinct source keys in different events represent the same game. It does not recreate the rating algorithm or attempt to query any US Chess internal system.

The included CSV schema is an illustrative contract, not an official export format. Fields: game_id, event_id, section, round, date, format (R/D/Q/B), white_id, black_id, white_pre, black_pre, result. Missing ratings are empty, and outcomes are 1-0, 0-1 or 1/2-1/2 for games actually played. Authoritative source export integration is intentionally not implemented.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). MIT license, no obligation for US Chess to adopt the project. The goal is to give the ratings team a small testable starting point, not to bypass their limits.
