# SQL Master 🗄️

**A free, browser-based course that takes you from `SELECT *` to recursive CTEs and window functions — 322 hands-on problems, instant feedback, no signup, no install.**

### ▶️ [Play it now → alisubayti.github.io/SQL-Master](https://alisubayti.github.io/SQL-Master/)

Write real SQL, run it against a real SQLite database in your browser, and get graded instantly. Everything runs client-side — your queries never leave your machine.

---

## What it is

322 problems organized into 10 progressive levels, each building on the last. You write a query, it executes against an actual SQLite engine running in your browser (compiled to WebAssembly), and your result is compared against the expected output. Right or wrong, you know immediately.

It's built to be *learned from*: hints when you're stuck, full solutions when you want them, and deliberately-placed "gotcha" problems that teach the traps real SQL throws at you (NULL handling, case sensitivity, the difference between `LIKE` and `=`).

## The 10 levels

| Level | Topic | Problems |
|------:|-------|:--------:|
| 1 | SELECT, WHERE, ORDER BY, LIKE, BETWEEN | 32 |
| 2 | Sorting, NULLs & set operations | 28 |
| 3 | Aggregation & grouping | 30 |
| 4 | JOINs — inner, left, self, multi-table, right & full | 33 |
| 5 | Subqueries | 30 |
| 6 | String functions | 30 |
| 7 | Date/time & CASE | 30 |
| 8 | CTEs, including recursive | 23 |
| 9 | Window functions | 26 |
| 10 | Capstone — conditional aggregation, pivots & mixed concepts | 24 |
| 11 | Modify data — INSERT, UPDATE, DELETE (graded on final table state) | 12 |
| 12 | Library domain — books, members & loans | 12 |
| 13 | Banking domain — customers, accounts & transactions | 12 |

Each level ramps from a gentle introduction of the concept to problems that combine everything you've learned so far.

## Features

- **Runs entirely in your browser** — real SQLite via WebAssembly, no backend, nothing to install
- **Instant grading** — your query's output is compared against the expected result
- **Hints & solutions** — toggle them when you want them, ignore them when you don't
- **Jump to any problem** — grid view shows every problem in a level at a glance, colour-coded by solved state
- **Progress saved locally** — your solved problems, in-progress drafts, and last position persist between sessions (shareable links like `#/level/7/problem/12` work too), with a one-click reset. A **Continue** button jumps to your first unsolved problem; problems solved without hints show solid green, hint-assisted ones outlined. The **Review** queue resurfaces hint-assisted solves (until you clear them cleanly in review) and clean solves older than a week, in sessions of up to 10.
- **Learn the pattern first** — each level opens with a short teaching card (syntax pattern + worked example, with the Postgres equivalent where dialects differ). Every problem lists its concepts; tap one to browse all problems that use it, with your solve counts. The home page's **Concept mastery** section tracks progress per skill tag (77 canonical tags), least complete first.
- **Quality-of-life touches** — schema-aware autocomplete (keywords, tables, columns and functions; contextual after `FROM`/`JOIN` and `alias.`), auto-paired quotes, Tab-to-indent, `Ctrl`/`Cmd`+`Enter` to run, collapsible schema viewer

## How the grading works

The interesting part. A correct query isn't just "returns the right rows" — the comparison engine handles the things that trip up naive checkers:

- **Order sensitivity** — problems that test `ORDER BY` verify row *sequence*; problems that don't are order-independent, so any correct ordering passes.
- **Floating-point tolerance** — computed values (averages, running totals) compare within tolerance, so `61.24` and `61.2400001` aren't falsely marked wrong.
- **NULL-safe comparison** — result sets containing NULLs compare correctly instead of crashing.
- **Values over labels** — results are compared positionally, so your column aliases don't need to match the solution's (except three pure-aliasing lessons, which check labels). Column *count* always matters, so duplicated or missing columns can't slip through. Queries run read-only on their own throwaway database — a single `SELECT`/`WITH…SELECT` at a time, nothing can mutate the expected answer.
- **Specific feedback** — a wrong answer doesn't just say "no": it classifies the mistake (wrong column count, wrong labels, right rows in the wrong order, wrong row count, or wrong values) and highlights the differing cells/rows against the expected output.

The grading engine is verified by [`verify_parity.py`](verify_parity.py): it loads `problems.json`, runs all 322 solutions and generated wrong queries through Python's sqlite3 *and* through the shipped JS engine under Node + sql.js, plus synthetic edge cases (alias policy, duplicate columns, empty results, ordering, mutation guards). The same check runs in GitHub Actions on every push (`npm run verify` locally; the JS half needs Node).

## Tech

| | |
|---|---|
| SQL engine | [sql.js](https://github.com/sql-js/sql.js) v1.14.1 (SQLite compiled to WebAssembly) |
| Frontend | Single-file HTML/JS, no framework |
| Hosting | Static — GitHub Pages |
| Persistence | Browser `localStorage` |
| Total size | ~1.1 MB |

No server, no database to provision, no runtime dependencies. The whole app is static files.

## Run it locally

```bash
git clone https://github.com/alisubayti/SQL-Master.git
cd SQL-Master/docs
python3 -m http.server 8000
```

Then open `http://localhost:8000`.

## License

[MIT](LICENSE) — free to use, fork, and learn from.
