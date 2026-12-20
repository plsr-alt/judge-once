# judge-once

Fix the pass bar and the date first. Then judge the experiment exactly once.

`judge-once` is for small experiments that run unattended: a new retry policy, a prompt change, a scraper tweak, a thumbnail style. Your job appends rows to a CSV or JSONL file. `judge-once` holds the criteria and gives one verdict when the date arrives.

It is one Python file with no dependencies, no account and no network access.

## Install

Python 3.9 or newer.

```bash
pip install git+https://github.com/plsr-alt/judge-once
```

Or copy `judge_once.py` into your project and run `python judge_once.py`.

## Use

This is a real run. The job wrote one row per request to `runs.csv`, with the columns `time,ok,seconds`.

```console
$ judge-once register pypi-index \
    --claim "The PyPI index answers fast enough to poll" \
    --data runs.csv \
    --pass "mean(ok) >= 0.95" --pass "median(seconds) <= 0.2" \
    --min-n 15 --until 2026-12-20T11:10:54Z
pypi-index registered. Rows count from now until 2026-12-20 11:10 UTC; it can be judged once, after that.
Commit .judge-once/ledger.jsonl to keep the date honest. Fingerprint: 780619c0d3ae6842

$ judge-once status
pypi-index  until 2026-12-20 11:10 UTC  rows 20/15  The PyPI index answers fast enough to poll

$ judge-once judge pypi-index
too early: pypi-index can be judged from 2026-12-20 11:10 UTC. No number is shown before that.
```

After the date:

```console
$ judge-once judge pypi-index
pypi-index  FAIL  n=20/15  mean(ok) >= 0.95 (got 1); median(seconds) <= 0.2 (got 0.359)
```

Loosening the bar in the ledger afterwards:

```console
$ judge-once history
.judge-once/ledger.jsonl was altered at entry 1. Restore it from version control. Nothing was judged.
```

## Rules it enforces

- **Only new rows count.** A row counts if its time is at or after registration and before `--until`. Data you had already seen cannot support the claim.
- **No number before the date.** `status` shows how many rows have arrived, never how they look. `judge` refuses until the date.
- **One verdict.** Judging again repeats the stored verdict, even if the data file has changed. A new attempt needs a new id.
- **Too few rows is HOLD.** It is neither PASS nor FAIL, however good the number looks.
- **Bad data stops the judgement.** An empty or non-numeric value is reported with its line number and never skipped.
- **Failures stay listed.** `history` prints every registered experiment and the tally.

## From cron or an agent loop

`judge-once judge` without an id judges everything that is due. Run it from the directory that holds `.judge-once/`.

```cron
5 0 * * *  cd /srv/fetcher && judge-once judge >> verdicts.log 2>&1
```

| Exit code | Meaning |
|---|---|
| 0 | PASS (without an id: everything due was judged) |
| 1 | FAIL |
| 2 | Usage or data error; nothing was recorded |
| 3 | Too early |
| 4 | HOLD: not enough rows |
| 5 | The ledger was altered |

## Rule syntax

`mean`, `median`, `sum`, `min` or `max` of one column, then `>=`, `<=`, `>` or `<`, then a number. Repeat `--pass` to require several. In JSONL, `true` and `false` count as 1 and 0.

Times are ISO 8601. A time without a zone is read as UTC, and a bare date means 00:00 UTC. If your rows carry only dates, rows from the day of registration do not count.

## What it does not do

- It cannot stop someone who wants to cheat. You can still open the CSV yourself, edit the data before the verdict, delete the last ledger entries or delete the whole ledger. Commit the ledger when you register, and the history will show it.
- It does not do statistics. A bar on a mean of 15 rows can be passed by luck. Choosing a sensible bar and row count is up to you.
- Two other tools cover nearby ground. [falsify](https://github.com/falsify-dev/falsify) locks a threshold by hash, checks a minimum sample size, and has a CI action and a public registry. [prereg](https://github.com/elliottower/reproducible-science) freezes a written study plan with an outside timestamp. Use those if you need to prove something to other people. `judge-once` is for keeping yourself, or your cron job, from looking early and judging twice.

## Tests

```bash
pip install pytest && pytest
```

## License

MIT
