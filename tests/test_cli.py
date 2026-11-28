import json
from collections import defaultdict
from contextlib import nullcontext
from datetime import date, timedelta
from threading import Event
from types import SimpleNamespace

from arison_backtest import cli
from arison_backtest.model import (
    Book,
    Bracket,
    D,
    Forecast,
    Market,
    MarketBracket,
    Terms,
    Token,
    local,
)
from arison_backtest.replay import run_matrix


def test_downloader_refills_idle_workers_within_the_new_partition_limit(
    tmp_path, monkeypatch, capsys
):
    day = date(2026, 7, 15)
    third_started = Event()
    requested = []

    def fetch(_web, _cache, asset, *_):
        requested.append(asset)
        if asset == "1":
            assert third_started.wait(timeout=3)
        if asset == "3":
            third_started.set()
        return {"status": "available", "bytes": 10}, asset != "2"

    monkeypatch.setattr(cli, "key_from_env", lambda: "synthetic")
    monkeypatch.setattr(cli, "client", nullcontext)
    monkeypatch.setattr(cli, "fetch", fetch)
    args = SimpleNamespace(cache=tmp_path, min_free_gib=0, workers=2, limit=2)
    jobs = {(asset, day, "book_snapshot_full"): [] for asset in ("1", "2", "3", "4")}
    cli.download(args, jobs)
    assert sorted(requested) == ["1", "2", "3"]
    assert json.loads(capsys.readouterr().out) == {
        "planned": 4,
        "processed": 3,
        "new_partitions": 2,
        "available": 3,
        "bytes": 20,
    }


def test_shared_delays_replay_the_intersection_with_independent_cash(tmp_path, monkeypatch):
    day = date(2026, 7, 15)
    rows = []
    books = []
    bounds = (None, 22)
    for station, asset in (("EGLC", "101"), ("KLGA", "102")):
        opens = local(station, day, 8)
        forecast = Forecast(
            station,
            day,
            opens,
            "contract",
            "awc",
            "C",
            "issued",
            (Bracket(bounds, D(".9"), 0), Bracket((23, None), D(".1"), 1)),
        )
        token = Token(asset, Terms(D(".01"), D(5), D(0), opens), D(1), opens + timedelta(days=1))
        rows.append(
            (
                forecast,
                Market(station, day, "contract", {bounds: MarketBracket(bounds, token, None)}),
            )
        )
        for delay in (0, 60):
            for second in (6, 8):
                at = opens + timedelta(minutes=delay, seconds=second)
                books.append(
                    Book(asset, at, at, ((D(".24"), D(100)),), ((D(".25"), D(100)),), True)
                )
    books.sort(key=lambda book: book.received)

    class Tape:
        depth_channel = "book_snapshot_full"

        def evidence(self):
            return {}

        def events(self, assets, start, stop):
            return (
                book for book in books if book.asset in assets and start <= book.received < stop
            )

    target = tmp_path / "study.json"
    args = SimpleNamespace(
        start=day,
        end=day,
        cutoff=None,
        delay=[0, 60],
        variant=["yes1-60"],
        entry_only=True,
        output=target,
        ledger=None,
    )
    coverage = [
        {k: "test" for k in ("forecast", "market", "fees", "payouts", "entry_depth")} | {"day": day}
    ]
    eligible = defaultdict(set, {0: {("EGLC", day), ("KLGA", day)}, 60: {("KLGA", day)}})

    def with_small_bankroll(*args, **kwargs):
        return run_matrix(*args, **kwargs, starting_cash=D(2))

    monkeypatch.setattr(cli, "run_matrix", with_small_bankroll)
    monkeypatch.setattr(cli, "input_evidence", lambda args, tape: {})
    cli.study(args, Tape(), coverage, rows, eligible, {}, {})
    result = json.loads(target.read_bytes())
    assert result["common_station_days"] == 1
    assert result["covered_station_days_by_delay"] == {"0": 2, "60": 1}
    for delay in args.delay:
        regime = result["variants"][f"yes1-60/{delay}m/1x/settle/portfolio"]
        assert regime["all_available"]["breakdown"]["EGLC"]["buys"] == 1
        assert regime["shared_partitions"]["breakdown"]["KLGA"]["buys"] == 1
        assert "EGLC" not in regime["shared_partitions"]["breakdown"]
        checkpoint = json.loads((tmp_path / "study.windows" / f"{delay}.json").read_bytes())
        assert checkpoint["entry_delay_minutes"] == delay
        assert checkpoint["common_station_days"] == 1
        assert checkpoint["variants"][f"yes1-60/{delay}m/1x/settle/portfolio"] == regime
