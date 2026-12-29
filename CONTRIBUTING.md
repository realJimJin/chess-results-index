# Contributing

Small, tested changes are welcome. Use synthetic fixtures or data explicitly licensed for publication. Do not scrape US Chess, include real player records, submit access keys, or probe a live ratings service. Keep the importer separate from the read-only query layer. Document what the source can prove.

Run:

```sh
python -m unittest discover -s tests -v
python benchmark.py --games 10000 --queries 100
```

For proposed behavior, include a failing test, a reproducer, and a clear source contract. Real integration requires agreement with the data owner. Privacy, correctness and source-system load come before feature count.
