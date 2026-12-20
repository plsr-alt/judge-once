"""judge-once: fix the pass bar and the date first, then judge the experiment exactly once.

One file, standard library only. State lives in .judge-once/ledger.jsonl, a hash-chained log.

Exit codes: 0 PASS, 1 FAIL, 2 usage or data error, 3 too early, 4 HOLD (not enough rows), 5 ledger was altered.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import operator
import re
import statistics
import sys
from contextlib import contextmanager
from pathlib import Path

__version__ = "0.1.0"

PASS, FAIL, ERROR, EARLY, HOLD, ALTERED = 0, 1, 2, 3, 4, 5
CODE = {"PASS": PASS, "FAIL": FAIL, "HOLD": HOLD}
LEDGER = Path(".judge-once") / "ledger.jsonl"
GENESIS = "0" * 64
UTC = dt.timezone.utc

STATS = {"mean": statistics.fmean, "median": statistics.median, "sum": math.fsum, "min": min, "max": max}
OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}
RULE = re.compile(r"\s*(%s)\(\s*([^()]+?)\s*\)\s*(>=|<=|>|<)\s*([-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*" % "|".join(STATS))


class Stop(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


# ---- small parsers ----

def parse_rule(text):
    m = RULE.fullmatch(text)
    try:
        return m[1], m[2], m[3], float(m[4])
    except (TypeError, ValueError):
        raise Stop(ERROR, f"cannot read the rule {text!r}. Use e.g. \"mean(ok) >= 0.98\" "
                          f"with {', '.join(STATS)} and >= <= > <.") from None


def parse_time(text):
    """ISO 8601 date or datetime. A time without a zone is UTC; a bare date is its first moment."""
    s = str(text).strip()
    t = dt.datetime.fromisoformat(s[:-1] + "+00:00" if s[-1:] in "zZ" and s else s)
    return (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(UTC)


def iso(t):
    return t.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def show(t):
    return parse_time(t).strftime("%Y-%m-%d %H:%M UTC")


# ---- ledger ----

def digest(entry):
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load():
    if not LEDGER.exists():
        return []
    entries, prev = [], GENESIS
    for i, line in enumerate(LEDGER.read_text(encoding="utf-8").splitlines(), 1):
        try:
            e = json.loads(line)
            ok = e["prev"] == prev and e["hash"] == digest(e)
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise Stop(ALTERED, f"{LEDGER} was altered at entry {i}. Restore it from version control. Nothing was judged.")
        entries.append(e)
        prev = e["hash"]
    return entries


def append(entries, entry):
    entry["prev"] = entries[-1]["hash"] if entries else GENESIS
    entry["hash"] = digest(entry)
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    entries.append(entry)


@contextmanager
def locked():
    """Keep two cron jobs from judging the same experiment at once."""
    LEDGER.parent.mkdir(exist_ok=True)
    with open(LEDGER.parent / "lock", "w") as f:
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:  # Windows: no lock; the hash chain still exposes a collision
            pass
        yield


def split(entries):
    regs = {e["id"]: e for e in entries if e["type"] == "register"}
    verdicts = {e["id"]: e for e in entries if e["type"] == "verdict"}
    return regs, verdicts


# ---- data ----

def read_rows(reg):
    """Return (rows inside [registered, until), sha256 of the file). Bad rows stop the run; they are never skipped."""
    path = Path(reg["data"])
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise Stop(ERROR, f"cannot read {path}: {e}") from None
    if path.suffix in (".jsonl", ".ndjson"):
        rows = []
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                if not isinstance(row, dict):
                    raise Stop(ERROR, f"{path} line {n}: not a JSON object")
                rows.append((n, row))
    else:
        reader = csv.DictReader(io.StringIO(text))
        rows = [(reader.line_num, r) for r in reader]
    start, end = parse_time(reg["registered"]), parse_time(reg["until"])
    inside = []
    for n, row in rows:
        if reg["time"] not in row:
            raise Stop(ERROR, f"{path} line {n}: no column {reg['time']!r} (set it with --time)")
        try:
            t = parse_time(row[reg["time"]])
        except ValueError:
            raise Stop(ERROR, f"{path} line {n}: cannot read the time {row[reg['time']]!r}") from None
        if start <= t < end:
            inside.append((n, row))
    return inside, hashlib.sha256(raw).hexdigest()


def column(reg, rows, name):
    out = []
    for n, row in rows:
        if name not in row:
            raise Stop(ERROR, f"{reg['data']} line {n}: no column {name!r}")
        try:
            v = float(row[name])
        except (TypeError, ValueError):
            v = math.nan
        if not math.isfinite(v):
            raise Stop(ERROR, f"{reg['data']} line {n}: {name} is {row[name]!r}, not a number. Nothing was judged.")
        out.append(v)
    return out


# ---- commands ----

def register(a, now):
    until = None
    try:
        until = parse_time(a.until)
    except ValueError:
        raise Stop(ERROR, f"cannot read --until {a.until!r}. Use 2030-01-31 or 2030-01-31T09:00+09:00.") from None
    for r in a.rules:
        parse_rule(r)
    if until <= now:
        raise Stop(ERROR, f"--until must be in the future (now {iso(now)})")
    if a.min_n < 1:
        raise Stop(ERROR, "--min-n must be at least 1")
    with locked():
        entries = load()
        if a.id in split(entries)[0]:
            raise Stop(ERROR, f"{a.id} is already registered. A new attempt needs a new id.")
        append(entries, {"type": "register", "id": a.id, "claim": a.claim, "data": a.data, "time": a.time,
                         "pass": a.rules, "min_n": a.min_n, "registered": iso(now), "until": iso(until)})
    print(f"{a.id} registered. Rows count from now until {show(iso(until))}; it can be judged once, after that.\n"
          f"Commit {LEDGER} to keep the date honest. Fingerprint: {entries[-1]['hash'][:16]}")
    return PASS


def describe(v):
    nums = "; ".join(f"{c['rule']} (got {c['got']:.6g})" for c in v["checks"])
    return f"{v['id']}  {v['verdict']}  n={v['n']}/{v['min_n']}" + (f"  {nums}" if nums else "")


def judge_one(reg, entries, now):
    rows, sha = read_rows(reg)
    n, checks = len(rows), []
    if n >= reg["min_n"]:
        for text in reg["pass"]:
            stat, col, op, bar = parse_rule(text)
            got = STATS[stat](column(reg, rows, col))
            checks.append({"rule": text, "got": got, "ok": OPS[op](got, bar)})
    verdict = "HOLD" if not checks else "PASS" if all(c["ok"] for c in checks) else "FAIL"
    v = {"type": "verdict", "id": reg["id"], "verdict": verdict, "n": n, "min_n": reg["min_n"],
         "checks": checks, "judged": iso(now), "data_sha256": sha}
    append(entries, v)
    return v


def judge(a, now):
    with locked():
        entries = load()
        regs, verdicts = split(entries)
        if a.id is None:
            due = [r for r in regs.values() if r["id"] not in verdicts and parse_time(r["until"]) <= now]
            if not due:
                print("Nothing is due.")
            code = PASS
            for r in due:  # one broken data file must not hide the others
                try:
                    print(describe(judge_one(r, entries, now)))
                except Stop as e:
                    print(f"{r['id']}  ERROR  {e}", file=sys.stderr)
                    code = ERROR
            return code
        if a.id not in regs:
            raise Stop(ERROR, f"{a.id} is not registered")
        if a.id in verdicts:
            v = verdicts[a.id]
            print(f"{describe(v)}\n(already judged on {show(v['judged'])}; the verdict stands)")
            return CODE[v["verdict"]]
        if now < parse_time(regs[a.id]["until"]):
            raise Stop(EARLY, f"too early: {a.id} can be judged from {show(regs[a.id]['until'])}. No number is shown before that.")
        v = judge_one(regs[a.id], entries, now)
        print(describe(v))
        return CODE[v["verdict"]]


def status(a, now):
    regs, verdicts = split(load())
    waiting = [r for r in regs.values() if r["id"] not in verdicts]
    for r in waiting:
        try:
            n = str(len(read_rows(r)[0]))
        except Stop as e:
            n = f"? ({e})"
        due = "due now" if parse_time(r["until"]) <= now else f"until {show(r['until'])}"
        print(f"{r['id']}  {due}  rows {n}/{r['min_n']}  {r['claim']}")
    if not waiting:
        print("Nothing is waiting.")
    return PASS


def history(a, now):
    entries = load()
    regs, verdicts = split(entries)
    for r in regs.values():
        v = verdicts.get(r["id"])
        print((describe(v) if v else f"{r['id']}  WAITING until {show(r['until'])}") + f"  | {r['claim']}")
    tally = [v["verdict"] for v in verdicts.values()]
    print(f"{len(regs)} registered: " + ", ".join(f"{tally.count(k)} {k}" for k in CODE)
          + f", {len(regs) - len(tally)} waiting. Fingerprint: {entries[-1]['hash'][:16] if entries else '-'}")
    return PASS


def build():
    p = argparse.ArgumentParser(prog="judge-once", description="Fix the pass bar and the date first, then judge exactly once.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register", help="fix the claim, the bar, the row count and the date")
    r.add_argument("id")
    r.add_argument("--claim", required=True, help="what you expect, in one sentence")
    r.add_argument("--data", required=True, help="CSV or JSONL file that your job appends to")
    r.add_argument("--pass", dest="rules", action="append", required=True, metavar="RULE",
                   help='e.g. "mean(ok) >= 0.98"; repeat to require several')
    r.add_argument("--min-n", type=int, required=True, help="fewer rows than this is HOLD, whatever the number says")
    r.add_argument("--until", required=True, help="rows before this moment count; judging opens at it")
    r.add_argument("--time", default="time", help="name of the timestamp column (default: time)")
    r.set_defaults(fn=register)
    j = sub.add_parser("judge", help="judge one experiment, or everything that is due")
    j.add_argument("id", nargs="?")
    j.set_defaults(fn=judge)
    sub.add_parser("status", help="what is waiting, and how many rows it has").set_defaults(fn=status)
    sub.add_parser("history", help="every experiment, failures included").set_defaults(fn=history)
    return p


def main(argv=None, now=None):
    a = build().parse_args(argv)
    try:
        return a.fn(a, now or dt.datetime.now(UTC))
    except Stop as e:
        print(e, file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
