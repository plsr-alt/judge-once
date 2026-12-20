"""What judge-once must do. Written before the implementation."""
import datetime as dt
import json

import pytest

import judge_once as jo

UTC = dt.timezone.utc
T0 = dt.datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
END = dt.datetime(2030, 1, 8, 0, 0, tzinfo=UTC)
AFTER = END + dt.timedelta(hours=1)


@pytest.fixture
def box(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    class Box:
        path = tmp_path
        ledger = tmp_path / ".judge-once" / "ledger.jsonl"

        def run(self, *argv, now=T0):
            code = jo.main([str(a) for a in argv], now=now)
            got = capsys.readouterr()
            return code, got.out + got.err

        def register(self, exp="E1", rule="mean(ok) >= 0.9", min_n=3, until="2030-01-08", now=T0, extra=()):
            return self.run("register", exp, "--claim", "the fetcher is reliable", "--data", "runs.csv",
                            "--pass", rule, "--min-n", min_n, "--until", until, *extra, now=now)

        def rows(self, values, start=T0 + dt.timedelta(days=1), step=dt.timedelta(days=1), col="ok"):
            lines = [f"time,{col}"] + [f"{(start + i * step).isoformat()},{v}" for i, v in enumerate(values)]
            (tmp_path / "runs.csv").write_text("\n".join(lines) + "\n")

    return Box()


# ---- the verdict ----

def test_pass_and_fail(box):
    box.register()
    box.rows([1, 1, 1, 1])
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 0 and "PASS" in out

    box.register("E2", rule="mean(ok) >= 0.9")
    box.rows([1, 0, 1, 1])
    code, out = box.run("judge", "E2", now=AFTER)
    assert code == 1 and "FAIL" in out


def test_too_few_rows_is_hold_even_if_the_number_looks_good(box):
    box.register(min_n=5)
    box.rows([1, 1, 1])
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 4 and "HOLD" in out and "3" in out and "5" in out


def test_missing_data_file_records_nothing(box):
    box.register()
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 2 and "runs.csv" in out
    assert len(box.ledger.read_text().splitlines()) == 1


def test_every_pass_condition_must_hold(box):
    box.register(extra=("--pass", "max(ms) < 100"))
    (box.path / "runs.csv").write_text(
        "time,ok,ms\n2030-01-02,1,10\n2030-01-03,1,20\n2030-01-04,1,500\n")
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 1 and "500" in out


@pytest.mark.parametrize("rule,expected", [
    ("mean(x) == 2", 2), ("median(x) >= 2", 0), ("sum(x) > 6", 1), ("min(x) <= 1", 0), ("max(x) < 3", 1),
    ("stdev(x) > 0", 2), ("mean(x)", 2), ("__import__('os') > 1", 2)])
def test_rules_are_a_small_fixed_language(box, rule, expected):
    code, _ = box.register(rule=rule)
    if expected == 2:
        assert code == 2 and not box.ledger.exists()
        return
    box.rows([1, 2, 3], col="x")
    assert box.run("judge", "E1", now=AFTER)[0] == expected


# ---- no peeking ----

def test_judging_early_is_refused_and_does_not_leak_the_number(box):
    box.register()
    box.rows([0.123, 0.123, 0.123, 0.123])
    code, out = box.run("judge", "E1", now=END - dt.timedelta(seconds=1))
    assert code == 3 and "0.123" not in out and "PASS" not in out and "FAIL" not in out
    assert len(box.ledger.read_text().splitlines()) == 1


def test_status_counts_rows_but_never_shows_the_number(box):
    box.register()
    box.rows([0.123, 0.123])
    code, out = box.run("status", now=T0 + dt.timedelta(days=3))
    assert code == 0 and "2/3" in out and "0.123" not in out


# ---- only forward data ----

def test_rows_from_before_registration_do_not_count(box):
    box.rows([1] * 10, start=T0 - dt.timedelta(days=10))
    box.register()
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 4 and "0" in out


def test_rows_after_the_deadline_do_not_count_so_judging_late_changes_nothing(box):
    box.register()
    box.rows([1, 1, 1, 0, 0, 0], start=END - dt.timedelta(days=3))
    code, _ = box.run("judge", "E1", now=END + dt.timedelta(days=30))
    assert code == 0


def test_time_zones_are_respected_and_naive_times_are_utc(box):
    box.register(min_n=1)
    # 20:30+09:00 is 11:30 UTC: before registration at 12:00 UTC.
    (box.path / "runs.csv").write_text("time,ok\n2030-01-01T20:30:00+09:00,1\n")
    assert box.run("judge", "E1", now=AFTER)[0] == 4
    box.register("E2", min_n=1)
    (box.path / "runs.csv").write_text("time,ok\n2030-01-01T12:30:00Z,1\n")
    assert box.run("judge", "E2", now=AFTER)[0] == 0


# ---- one verdict ----

def test_the_second_judgement_repeats_the_first_even_if_the_data_changed(box):
    box.register()
    box.rows([0, 0, 0])
    assert box.run("judge", "E1", now=AFTER)[0] == 1
    box.rows([1, 1, 1])
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 1 and "already" in out
    assert len(box.ledger.read_text().splitlines()) == 2


def test_an_id_cannot_be_registered_twice(box):
    box.register()
    code, out = box.register(rule="mean(ok) >= 0.1")
    assert code == 2 and "E1" in out


def test_deadline_must_be_in_the_future(box):
    assert box.register(until="2029-12-31")[0] == 2


# ---- the ledger ----

def test_editing_the_bar_afterwards_is_detected(box):
    box.register()
    box.rows([0.5, 0.5, 0.5])
    box.ledger.write_text(box.ledger.read_text().replace(">= 0.9", ">= 0.1"))
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 5 and "PASS" not in out


def test_removing_a_failed_experiment_from_the_middle_is_detected(box):
    for e in ("E1", "E2", "E3"):
        box.register(e)
    lines = box.ledger.read_text().splitlines()
    box.ledger.write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert box.run("history")[0] == 5


def test_history_lists_failures_too(box):
    box.register("E1")
    box.register("E2", rule="mean(ok) >= 0.1")
    box.rows([0.5, 0.5, 0.5])
    box.run("judge", now=AFTER)
    code, out = box.run("history", now=AFTER)
    assert code == 0 and "FAIL" in out and "PASS" in out and "E1" in out and "E2" in out


def test_verdict_keeps_the_fingerprint_of_the_data(box):
    box.register()
    box.rows([1, 1, 1])
    box.run("judge", "E1", now=AFTER)
    v = json.loads(box.ledger.read_text().splitlines()[1])
    assert len(v["data_sha256"]) == 64 and v["n"] == 3


# ---- running from cron ----

def test_judge_without_an_id_judges_only_what_is_due(box):
    box.register("E1")
    box.register("E2", until="2030-02-01")
    box.rows([1, 1, 1])
    code, out = box.run("judge", now=AFTER)
    assert code == 0 and "E1" in out and "E2" not in out
    code, out = box.run("judge", now=AFTER)
    assert code == 0 and "nothing" in out.lower()


# ---- bad data stops, it is not skipped ----

@pytest.mark.parametrize("bad", ["", "n/a", "nan", "inf"])
def test_a_bad_value_stops_the_judgement(box, bad):
    box.register()
    box.rows([1, 1, bad, 1])
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 2 and "line 4" in out
    assert len(box.ledger.read_text().splitlines()) == 1


def test_missing_column_and_bad_time_are_explained(box):
    box.register()
    box.rows([1, 1, 1], col="other")
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 2 and "ok" in out
    (box.path / "runs.csv").write_text("time,ok\nyesterday,1\n")
    code, out = box.run("judge", "E1", now=AFTER)
    assert code == 2 and "line 2" in out


def test_jsonl_works_and_true_false_count_as_one_zero(box):
    box.run("register", "J", "--claim", "c", "--data", "runs.jsonl", "--pass", "mean(ok) >= 0.6",
            "--min-n", 3, "--until", "2030-01-08")
    (box.path / "runs.jsonl").write_text("\n".join(
        json.dumps({"time": f"2030-01-0{d}", "ok": ok}) for d, ok in ((2, True), (3, False), (4, True))) + "\n")
    assert box.run("judge", "J", now=AFTER)[0] == 0


def test_time_column_can_be_named(box):
    box.register(extra=("--time", "ts"), min_n=1)
    (box.path / "runs.csv").write_text("ts,ok\n2030-01-02,1\n")
    assert box.run("judge", "E1", now=AFTER)[0] == 0
