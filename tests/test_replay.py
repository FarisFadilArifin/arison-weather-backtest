from dataclasses import replace
from datetime import date, timedelta
from heapq import heappush

import pytest

from arison_backtest.cli import check_ledger
from arison_backtest.model import (
    END,
    START,
    STATIONS,
    VARIANTS,
    Book,
    Bracket,
    D,
    Forecast,
    Market,
    MarketBracket,
    Terms,
    Token,
    days,
    local,
    order,
)
from arison_backtest.replay import (
    Books,
    Portfolio,
    maker_lookup,
    maker_sale,
    plan,
    prepare,
    run,
    run_matrix,
)


class FixtureTape:
    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda b: b.received)

    def events(self, assets, start, stop, depth_only=False):
        return (
            b
            for b in self.rows
            if b.asset in assets and start <= b.received < stop and (not depth_only or b.depth)
        )

    def covers(self, assets, start, stop, *, exit=False):
        return True


@pytest.fixture
def market():
    day = date(2026, 11, 22)
    at = local("ZGSZ", day, 8)
    probs = (".52", ".33", ".09", ".05", ".01")
    bounds = ((None, 21), (22, 22), (23, 23), (24, 24), (25, None))
    brackets = tuple(Bracket(r, D(p), i) for i, (r, p) in enumerate(zip(bounds, probs)))
    f = Forecast("ZGSZ", day, at, "test-contract", "awc", "C", "issued", brackets)
    terms = Terms(D(".01"), D(5), D(".01"), at - timedelta(days=1))
    settlement = at + timedelta(days=1)
    m = Market(
        "ZGSZ",
        day,
        f.contract,
        {
            r: MarketBracket(
                r,
                Token(str(i + 1), terms, D(i == 0), settlement),
                Token(str(i + 20), terms, D(i != 0), settlement),
            )
            for i, r in enumerate(bounds)
        },
    )
    return f, m


def event(asset, at, ask=".35", bid=".20", *, depth=True, age=0):
    bids = () if bid is None else ((D(bid), D(200)),)
    return Book(asset, at, at - timedelta(seconds=age), bids, ((D(ask), D(200)),), depth)


def arm(name):
    return next(v for v in VARIANTS if v.name == name)


def test_scope():
    assert len(STATIONS) * len(list(days(START, END))) == 9512
    assert len(VARIANTS) == 13


def test_five_x_minimum_is_shares(market):
    f, m = market
    token = next(iter(m.brackets.values())).yes
    intent = order(token, event(token.asset, f.received, ".60"), 5)
    assert (intent.shares, intent.budget) == (D(25), D(15))


def test_receive_order_between_poll_slots_and_budget(market):
    f, m = market
    at = f.received + timedelta(seconds=7)
    arrival = at + timedelta(seconds=2)
    tape = FixtureTape(
        [event(asset, at, ask=ask) for asset, ask in (("1", ".35"), ("2", ".40"))]
        + [event("1", arrival, ask=".34"), event("2", arrival, ask=".39")]
    )
    cutoff = f.received + timedelta(days=2)
    state, packages, entries = run([(f, m)], tape, arm("yes2-80"), 5, 0, cutoff)
    assert len(entries) == 2
    assert all(fill["filled_at"] == arrival for fill in state.fills)
    assert not packages[0].pending
    check_ledger(state, cutoff)


@pytest.mark.parametrize("seed_second", [-1, 0, 1])
def test_opening_uses_received_quotes_without_a_blind_cooldown(market, seed_second):
    forecast, contract = market
    opened = forecast.received
    submitted = opened + timedelta(seconds=max(0, seed_second))
    arrival = submitted + timedelta(seconds=2)
    tape = FixtureTape(
        [
            event("1", opened + timedelta(seconds=seed_second)),
            event("1", arrival),
            event("1", arrival + timedelta(seconds=1), ask=".80", bid=None),
        ]
    )
    cutoff = opened + timedelta(days=2)
    state, _, entries = run([(forecast, contract)], tape, arm("yes1-50"), 5, 0, cutoff)
    assert len(entries) == 1
    assert state.fills[0]["filled_at"] == arrival
    check_ledger(state, cutoff)


def test_rechecks_the_cached_quote_at_cooldown_expiry(market):
    forecast, contract = market
    opened = forecast.received
    tape = FixtureTape(
        [
            event("1", opened, bid=None),
            event("1", opened + timedelta(seconds=4)),
            event("1", opened + timedelta(seconds=7)),
            event("1", opened + timedelta(seconds=8), ask=".80", bid=None),
        ]
    )
    cutoff = opened + timedelta(days=2)
    state, packages, _ = run([(forecast, contract)], tape, arm("yes1-50"), 5, 0, cutoff)
    assert packages[0].reasons == {"no_bid": 1, "ready": 1}
    assert state.fills[0]["filled_at"] == opened + timedelta(seconds=7)


def test_market_open_rechecks_cached_quote_without_a_new_packet(market):
    forecast, contract = market
    token_opened = forecast.received + timedelta(seconds=2)
    bounds = forecast.ranked[0].bounds
    bracket = contract.brackets[bounds]
    token = replace(bracket.yes, terms=replace(bracket.yes.terms, opened=token_opened))
    contract.brackets[bounds] = replace(bracket, yes=token)
    arrival = token_opened + timedelta(seconds=2)
    tape = FixtureTape(
        [
            event(token.asset, token_opened - timedelta(seconds=1)),
            event(token.asset, arrival),
        ]
    )
    cutoff = token_opened + timedelta(days=2)
    state, _, _ = run([(forecast, contract)], tape, arm("yes1-50"), 5, 0, cutoff)
    assert len(state.fills) == 1
    assert state.fills[0]["filled_at"] == arrival


def test_sixty_minute_delay_reopens_after_original_window(market):
    forecast, contract = market
    opening = forecast.received + timedelta(hours=1)
    assert forecast.window(60) == (opening, opening + timedelta(minutes=57))
    late = replace(forecast, received=opening + timedelta(minutes=5))
    assert late.window(60) == (late.received, opening + timedelta(minutes=57))
    tape = FixtureTape(
        [
            event("1", opening - timedelta(seconds=1)),
            event("1", opening + timedelta(seconds=7)),
            event("1", opening + timedelta(seconds=9)),
        ]
    )
    cutoff = forecast.received + timedelta(days=2)
    baseline, _, _ = run([(forecast, contract)], tape, arm("yes1-50"), 5, 0, cutoff)
    shifted, _, _ = run([(forecast, contract)], tape, arm("yes1-50"), 5, 0, cutoff, delay=60)
    assert not baseline.fills
    assert len(shifted.fills) == 1
    assert shifted.fills[0]["filled_at"] == opening + timedelta(seconds=9)


def test_matrix_shares_tape_and_isolates_each_cash_balance(market):
    forecast, contract = market
    opened = forecast.received + timedelta(seconds=6)
    rows = [
        event(asset, at, ask=".35")
        for at in (opened, opened + timedelta(seconds=2))
        for asset in ("1", "2")
    ]
    cutoff = forecast.received + timedelta(days=2)
    arms = [(arm("yes1-50"), 5, 0), (arm("yes2-80"), 5, 0)]
    matrix = run_matrix([(forecast, contract)], FixtureTape(rows), arms, cutoff)
    for variant, scale, multiple in arms:
        actual, _, _ = matrix[variant.name, scale, multiple]
        single, _, _ = run(
            [(forecast, contract)], FixtureTape(rows), variant, scale, multiple, cutoff
        )
        assert actual.fills == single.fills
        assert actual.cash == single.cash
        check_ledger(actual, cutoff)
    assert len(matrix["yes2-80", 5, 0][0].fills) == 2


def test_no_bid_and_missing_are_distinct(market):
    f, m = market
    package = prepare(f, m, arm("yes2-80"), 5)
    books = Books()
    books.update(event("1", f.received))
    assert plan(package, books, f.received)[1] == "bid_unknown"
    books.update(event("2", f.received, bid=None))
    assert [i.token.asset for i in plan(package, books, f.received)[0]] == ["1"]
    stale = f.received + timedelta(seconds=3)
    assert books.bid("2", stale) == "bid_unknown"
    assert not books.update(event("2", stale, age=3))


def test_no_variants_disagree_and_thresholds_are_strict(market):
    f, m = market
    books = Books()
    for asset, price in (("22", ".60"), ("23", ".70"), ("24", ".98")):
        books.update(event(asset, f.received, price))
    lowest = prepare(f, m, arm("no-lowest-10"), 5)
    edge = prepare(f, m, arm("no-edge-10"), 5)
    assert plan(lowest, books, f.received)[0][0].token.asset == "24"
    assert plan(edge, books, f.received)[0][0].token.asset == "22"
    assert all(str(x.token.asset) not in ("20", "21") for x in plan(edge, books, f.received)[0])


def test_no_losses_count_and_maker_needs_strict_improvement(market):
    f, m = market
    at = f.received
    token = next(iter(m.brackets.values())).yes
    tape = FixtureTape(
        [
            event(token.asset, at + timedelta(seconds=n), bid=bid)
            for n, bid in ((2, ".20"), (3, ".30"), (4, ".31"))
        ]
    )
    sale, reason = maker_sale(tape, token, at, at + timedelta(hours=1), D(25), D(".10"), 3)
    assert reason == "sold"
    assert sale == (at + timedelta(seconds=4), D("12.50"), D(".30"))
    _, reason = maker_sale(tape, token, at, at + timedelta(hours=1), D(25), D(".20"), 5)
    assert reason == "ineligible"


def test_maker_posts_at_due_time_using_already_received_depth(market):
    f, m = market
    at = f.received
    token = next(iter(m.brackets.values())).yes
    tape = FixtureTape(
        [
            event(token.asset, at + timedelta(seconds=1), bid=".20"),
            event(token.asset, at + timedelta(seconds=3), bid=".31"),
        ]
    )
    sale, reason = maker_sale(tape, token, at, at + timedelta(hours=1), D(25), D(".10"), 3)
    assert reason == "sold"
    assert sale == (at + timedelta(seconds=3), D("12.50"), D(".30"))


def test_maker_lookup_reuses_identical_rounded_orders_but_respects_order_time(market):
    forecast, contract = market
    at = forecast.received
    token = next(iter(contract.brackets.values())).yes
    cutoff = at + timedelta(hours=1)

    class CountedTape(FixtureTape):
        scans = 0

        def events(self, *args, **kwargs):
            self.scans += 1
            return super().events(*args, **kwargs)

    tape = CountedTape(
        [
            event(token.asset, at + timedelta(seconds=1), bid=".20"),
            event(token.asset, at + timedelta(seconds=3), bid=".31"),
        ]
    )
    lookup = maker_lookup(tape)
    first = lookup(token, at, cutoff, D("25.001"), D(".100"), 3)
    assert first == ((at + timedelta(seconds=3), D("12.50"), D(".30")), "sold")
    assert lookup(token, at, cutoff, D("25.009"), D(".060"), 5) == first
    assert tape.scans == 1
    assert lookup(token, at + timedelta(seconds=2), cutoff, D(25), D(".10"), 3) != first
    assert tape.scans == 2


@pytest.mark.parametrize("pnl", [(-10, 11), (11, -10)])
def test_drawdown_nets_settlements_with_the_same_timestamp(market, pnl):
    forecast, _ = market
    at = forecast.received
    state = Portfolio(0, D(100))
    for sequence, value in enumerate(pnl):
        heappush(state.pending_cash, (at, sequence, D(0), D(value)))
    state.advance(at)
    assert (state.realized, state.peak_realized, state.drawdown) == (D(1), D(1), D(0))
