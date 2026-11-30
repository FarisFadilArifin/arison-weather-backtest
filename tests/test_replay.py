from dataclasses import replace
from datetime import date, timedelta
from heapq import heappush

import pytest

from arison_backtest.capacity import (
    WEATHER_FEE_CHANGE,
    Adaptive,
    Leg,
    Scenario,
    encoded_buy,
    measured,
    paired_changes,
    parameter_scenarios,
)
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
from arison_backtest.slicing import slice_summary


class FixtureTape:
    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda b: b.received)

    def events(self, assets, start, stop, depth_only=False, *, venue_clock=False):
        if venue_clock:
            return (
                replace(b, received=b.venue)
                for b in sorted(self.rows, key=lambda b: (b.venue, b.received))
                if b.asset in assets and start <= b.venue < stop and b.depth
            )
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


def test_corrected_screen_handles_uncapped_yes_and_lowest_probability_no(market):
    forecast, market_data = market
    at = forecast.received
    result = run_matrix(
        [(forecast, market_data)],
        FixtureTape([event("1", at, ".80"), event("24", at, ".995")]),
        [],
        at + timedelta(days=2),
        capacity_scenarios={
            "uncapped": Scenario(5, 5, assignment=("yes1-uncapped",)),
            "lowest": Scenario(5, 5, assignment=("no-lowest-10",)),
            "edge": Scenario(5, 5, assignment=("no-edge-10",)),
        },
    )
    assert result["uncapped"][0].fills[0]["asset"] == "1"
    # The lowest-probability policy retains the original choice without an edge gate.
    assert result["lowest"][1][0].selected[0].asset == "24"
    assert not result["edge"][0].fills


def test_corrected_liquidity_modes_lock_the_same_thin_reference(market):
    forecast, market_data = market
    at = forecast.received
    packets = [
        replace(event("1", at, ".45"), asks=((D(".45"), D(9)),)),
        replace(event("1", at + timedelta(seconds=5), ".45"), asks=((D(".45"), D(20)),)),
    ]
    arm = Scenario(5, 5, assignment=("yes1-60",))
    result = run_matrix(
        [(forecast, market_data)],
        FixtureTape(packets),
        [],
        at + timedelta(days=2),
        capacity_scenarios={"sliced": arm, "one": replace(arm, one_shot=True)},
    )
    sliced, (split_package,), _ = result["sliced"]
    one, (one_package,), _ = result["one"]
    assert not one.fills and len(sliced.fills) == 2
    assert split_package.adaptive.initial_depth == one_package.adaptive.initial_depth
    assert split_package.adaptive.initial_depth < 1
    assert sum(fill["shares"] for fill in sliced.fills) <= 25


def move_market(market, station, day, opening):
    def move(token):
        return replace(
            token,
            terms=replace(token.terms, opened=opening - timedelta(days=1)),
            settled=opening + timedelta(days=1),
        )

    return replace(
        market,
        station=station,
        day=day,
        brackets={
            bounds: replace(bracket, yes=move(bracket.yes), no=move(bracket.no))
            for bounds, bracket in market.brackets.items()
        },
    )


@pytest.mark.parametrize("move_before_arrival", (True, False))
def test_adaptive_matches_venue_book_without_exposing_it_to_decision(market, move_before_arrival):
    f, m = market
    day = date(2026, 11, 23)
    opening = local("KAUS", day, 8) + timedelta(minutes=15)
    f = replace(f, station="KAUS", day=day, received=opening)
    m = move_market(m, f.station, day, opening)
    arrived = opening + timedelta(seconds=2)
    first = replace(event("1", opening, ".59"), asks=((D(".59"), D(5)),))
    move = replace(
        event("1", arrived + timedelta(microseconds=2181), ".62"),
        venue=arrived + timedelta(milliseconds=-12 if move_before_arrival else 1),
    )
    cases = run_matrix(
        [(f, m)],
        FixtureTape([first, move]),
        [],
        opening + timedelta(days=2),
        delay=15,
        capacity_scenarios={"test": Scenario(30, 120, assignment=("yes1-60",))},
    )
    state, (package,), _ = cases["test"]
    assert package.adaptive.legs["1"].reference < D(".60")
    if move_before_arrival:
        assert state.fills == []
        assert package.reasons["fok_unfilled"] == 1
    else:
        assert len(state.fills) == 1
        assert state.fills[0]["shares"] == D(5)
        assert state.fills[0]["filled_at"] == arrived


def test_adaptive_validates_signed_fok_minimum(market):
    f, m = market
    token = next(iter(m.brackets.values())).yes
    prices = ((D(".40"), D(4)), (D(".41"), D("1.01")))
    assert encoded_buy(token, D("2.014100"), D(".41")) is None
    replay = Adaptive(30, D(1), D(".60"))
    assert replay.quote(Leg(token, D(5), D(".40"), D(150)), prices, D("5.01")) is None
    assert encoded_buy(token, D("2.051001"), D(".41")) == D("2.05")


def test_fee_cases_do_not_share_reference_costs(market):
    f, m = market
    day = date(2026, 11, 18)
    at = local("ZGSZ", day, 8)
    f = replace(f, day=day, received=at)
    m = move_market(m, f.station, day, at)
    cases = run_matrix(
        [(f, m)],
        FixtureTape([event("1", at, ".35"), event("2", at, ".40")]),
        [],
        at + timedelta(days=7),
        capacity_scenarios={
            "captured": Scenario(30, 120, assignment=("yes2-80",)),
            "dated": Scenario(30, 120, assignment=("yes2-80",), fee_policy="dated"),
        },
    )
    assert cases["dated"][0].fills[0]["fee_rate"] == D(".05")
    assert cases["captured"][0].fills[0]["fee_rate"] == D(".01")
    a = cases["captured"][1][0].adaptive.legs["1"]
    b = cases["dated"][1][0].adaptive.legs["1"]
    assert b.reference > a.reference


def test_dated_fee_switches_at_arrival_for_a_window_that_spans_cutover(market):
    f, m = market
    day = date(2026, 11, 21)
    opening = local("RJTT", day, 8)
    f = replace(f, station="RJTT", day=day, received=opening)
    m = move_market(m, f.station, day, opening)
    before = WEATHER_FEE_CHANGE - timedelta(seconds=7)
    at_cutover = WEATHER_FEE_CHANGE - timedelta(seconds=2)
    first = replace(event("1", before, ".35"), asks=((D(".35"), D(10)),))
    next_book = event("1", at_cutover, ".35")
    state, _, _ = run_matrix(
        [(f, m)],
        FixtureTape([first, next_book]),
        [],
        opening + timedelta(days=2),
        delay=15,
        capacity_scenarios={"case": Scenario(30, 120, assignment=("yes1-60",), fee_policy="dated")},
    )["case"]
    assert [(row["filled_at"], row["fee_rate"]) for row in state.fills] == [
        (before + timedelta(seconds=2), D(".05")),
        (WEATHER_FEE_CHANGE, D(".01")),
    ]


def test_parameter_study_changes_only_assigned_strategy_and_tracks_no_switch(market):
    f, m = market
    f = replace(
        f,
        ranked=tuple(
            replace(bracket, probability=D(p))
            for bracket, p in zip(f.ranked, (".39", ".29", ".14", ".11", ".07"), strict=True)
        ),
    )
    at = f.received
    tape = FixtureTape(
        [
            event(asset, at, price)
            for asset, price in (
                ("1", ".35"),
                ("2", ".40"),
                ("22", ".55"),
                ("23", ".90"),
                ("24", ".75"),
            )
        ]
    )
    arms = parameter_scenarios()
    assert [v.name for v in arms["yes1-50"].variants_for("KAUS")] == ["yes1-50", "no-edge-10"]
    assert [v.name for v in arms["yes1-50"].variants_for(f.station)] == ["yes2-80", "no-edge-10"]
    states = run_matrix([(f, m)], tape, [], at + timedelta(days=2), capacity_scenarios=arms)
    changes = paired_changes(states["reference"], states["no-edge-15"], "no-edge-15")
    switched = changes["groups"]["switched_no_bracket"]
    assert changes["different_no_reference"] == switched["station_days"] == 1
    assert switched["alternative_pnl"] > switched["baseline_pnl"]
    added = paired_changes(states["reference"], states["yes2-70"], "yes2-70")
    assert added["groups"]["dropped_fill"]["station_days"] == 1
    assert [row for row in states["reference"][0].fills if row["strategy"] == "yes2-80"] == [
        row for row in states["no-edge-15"][0].fills if row["strategy"] == "yes2-80"
    ]


def test_capacity_uses_deep_pair_in_one_attempt_and_shares_cash(market):
    f, m = market
    at = f.received
    rows = [event(asset, at, price) for asset, price in (("1", ".35"), ("2", ".40"), ("22", ".75"))]
    result = run_matrix(
        [(f, m)],
        FixtureTape(rows),
        [],
        at + timedelta(days=2),
        capacity_scenarios={
            "room": Scenario(30, 30),
            "limited": Scenario(30, 30, cash=D(120)),
            "depth": Scenario(30, 30, depth=D(".5")),
        },
    )
    roomy, packages, _ = result["room"]
    assert [(row["asset"], row["shares"]) for row in roomy.fills] == [
        ("1", D(150)),
        ("2", D(150)),
        ("22", D(150)),
    ]
    assert roomy.fills[0]["filled_at"] == at + timedelta(seconds=2)
    assert measured(roomy, packages)["unmatched_shares"] == 0
    limited = result["limited"][0]
    assert limited.peak_funding <= 120
    assert limited.peak_reservations <= 120
    assert sum(row["shares"] for row in limited.fills if row["asset"] == "22") < 10
    assert result["depth"][0].fills[0]["shares"] == 100


def test_capacity_pairs_recover_after_arrival_reprice_and_do_not_reuse_depth(market):
    f, m = market
    at = f.received
    at_two = at + timedelta(seconds=2)
    at_five = at + timedelta(seconds=5)
    at_ten = at + timedelta(seconds=10)
    rows = [
        replace(event("1", at, ".35"), asks=((D(".35"), D(50)),)),
        replace(event("2", at, ".40"), asks=((D(".40"), D(50)),)),
        event("2", at_two, ".43"),
        replace(event("1", at_five, ".35"), asks=((D(".35"), D(50)),)),
        replace(event("2", at_five, ".40"), asks=((D(".40"), D(50)),)),
        replace(event("1", at_ten, ".35"), asks=((D(".35"), D(50)),)),
        replace(event("2", at_ten, ".40"), asks=((D(".40"), D(50)),)),
    ]
    state, packages, _ = run_matrix(
        [(f, m)],
        FixtureTape(rows),
        [],
        at + timedelta(days=2),
        capacity_scenarios={"case": Scenario(30, 120)},
    )["case"]
    assert [(r["asset"], r["filled_at"], r["shares"]) for r in state.fills] == [
        ("1", at_two, D(50)),
        ("2", at_five + timedelta(seconds=2), D(50)),
    ]
    assert sum(p.reasons["fok_unfilled"] for p in packages) == 1
    assert not measured(state, packages)["unmatched_pairs"]


def test_capacity_pair_cap_survives_changing_price_limits(market):
    f, m = market
    at = f.received
    at_five = at + timedelta(seconds=5)
    rows = [
        replace(event("1", at, ".39"), asks=((D(".39"), D(10)),)),
        replace(event("2", at, ".41"), asks=((D(".41"), D(10)),)),
        event("1", at_five, ".40"),
        event("2", at_five, ".41"),
    ]
    state, packages, _ = run_matrix(
        [(f, m)],
        FixtureTape(rows),
        [],
        at + timedelta(days=2),
        capacity_scenarios={"case": Scenario(30, 120)},
    )["case"]
    assert [(r["asset"], r["worst"], r["shares"]) for r in state.fills] == [
        ("1", D(".39"), D(10)),
        ("2", D(".41"), D(10)),
    ]
    assert measured(state, packages)["target_shares"] == 300


SLICED_TOP_TWO = replace(arm("yes2-80"), name="yes2-80-sliced", sliced=True)


def test_scope():
    assert len(STATIONS) * len(list(days(START, END))) == 9512
    assert len(VARIANTS) == 13


def test_five_x_minimum_is_shares(market):
    f, m = market
    token = next(iter(m.brackets.values())).yes
    intent = order(token, event(token.asset, f.received, ".60"), 5)
    assert (intent.shares, intent.budget) == (D(25), D(15))


def test_sliced_entries_require_replenishment_and_limit_the_leading_leg(market):
    forecast, _ = market

    def book(asset, second, price, size):
        at = forecast.received + timedelta(seconds=second)
        return replace(event(asset, at), asks=((D(price), D(size)),) if size else ())

    rows = [
        book(asset, second, price, 5)
        for asset, price in (("1", ".20"), ("2", ".35"))
        for second in (0, 5, 7)
    ]
    rows += [book("1", 10, ".20", 0), book("1", 15, ".20", 50), book("1", 17, ".20", 50)]
    rows += [book("1", 20, ".20", 50), book("1", 22, ".20", 50)]
    rows += [book("2", 25, ".35", 10), book("2", 27, ".35", 10)]
    cutoff = forecast.received + timedelta(days=2)
    state, packages, _ = run([market], FixtureTape(rows), SLICED_TOP_TWO, 5, 0, cutoff)
    check_ledger(state, cutoff)
    assert [
        (row["asset"], row["shares"], row["entry_stage"], row["filled_at"].second)
        for row in state.fills
    ] == [
        ("1", D(5), "base", 2),
        ("2", D(5), "base", 2),
        ("1", D(5), "add_on", 17),
        ("2", D(5), "add_on", 27),
    ]
    summary = slice_summary(packages, state.fills)
    assert summary["mean_leg_size_multiple"] == 2
    assert summary["pairs_with_only_one_leg_scaled"] == 0
    assert summary["mean_fraction_of_add_on_share_target"] == D(".25")


def test_sliced_entries_check_arrival_cost_and_wait_for_both_baseline_fills(market):
    forecast, _ = market

    def book(asset, second, levels, **kwargs):
        at = forecast.received + timedelta(seconds=second)
        return replace(event(asset, at, **kwargs), asks=tuple((D(p), D(q)) for p, q in levels))

    rows = [
        book("1", 0, [(".10", 5), (".20", 100)]),
        book("2", 0, [(".35", 100)], bid=None),
        book("1", 5, [(".10", 100)]),
        book("1", 7, [(".10", 100)]),
        book("2", 10, [(".35", 5)]),
        book("1", 15, [(".14", 100)]),  # Below the original limit, above the fee-inclusive VWAP.
        book("1", 17, [(".14", 100)]),
        book("1", 20, [(".13", 100)]),
        book("1", 22, [(".14", 100)]),  # Affordable depth disappeared during latency.
        book("1", 25, [(".13", 100)]),
    ]
    cutoff = forecast.received + timedelta(days=2)
    state, packages, _ = run([market], FixtureTape(rows), SLICED_TOP_TWO, 5, 0, cutoff)
    check_ledger(state, cutoff)
    assert [(r["asset"], r["shares"], r["filled_at"].second) for r in state.fills] == [
        ("1", D("7.5"), 2),
        ("2", D(5), 12),
        ("1", D("7.70"), 27),
    ]
    assert packages[0].reasons["add_on_unfilled"] == 1
    assert slice_summary(packages, state.fills)["pairs_with_only_one_leg_scaled"] == 1


def test_sliced_pairs_release_concurrent_reservations(market):
    forecast, contract = market
    start = forecast.received
    cases, rows = [], []
    for index, station in enumerate(("ZGSZ", "ZBAA", "ZGGG", "ZSPD", "ZUUU"), 1):
        brackets = {
            bounds: replace(bracket, yes=replace(bracket.yes, asset=f"{index}{bracket.yes.asset}"))
            for bounds, bracket in contract.brackets.items()
        }
        station_forecast = replace(forecast, station=station)
        station_contract = replace(contract, station=station, brackets=brackets)
        cases.append((station_forecast, station_contract))
        for suffix, low, high, add_on in (("1", ".10", ".20", ".12"), ("2", ".11", ".19", ".13")):
            asset = f"{index}{suffix}"
            for second in (0, 2, 5, 7):
                book = event(asset, start + timedelta(seconds=second), ask=add_on)
                if second < 5:
                    book = replace(book, asks=((D(low), D(5)), (D(high), D(100))))
                rows.append(book)
    cutoff = start + timedelta(days=2)
    state, _, entries = run(cases, FixtureTape(rows), SLICED_TOP_TWO, 5, 0, cutoff)
    assert len(entries) == 20
    assert state.reserved == 0, state.reserved
    check_ledger(state, cutoff)


@pytest.mark.parametrize(
    ("name", "asset"), [("yes1-50", "1"), ("no-lowest-10", "24"), ("no-edge-10", "24")]
)
def test_single_bracket_strategies_scale_the_original_selection(market, name, asset):
    forecast, _ = market
    now = forecast.received
    variant = replace(arm(name), name=f"{name}-sliced", sliced=True)
    later = now + timedelta(seconds=5)
    tape = FixtureTape(
        [event(asset, at, ask=".20") for at in (now, later)]
        + [event("22", now, ask=".30"), event("22", later, ask=".10")]
    )
    cutoff = now + timedelta(days=2)
    state, packages, _ = run([market], tape, variant, 5, 0, cutoff)
    check_ledger(state, cutoff)
    assert [(row["asset"], row["shares"], row["entry_stage"]) for row in state.fills] == [
        (asset, D(5), "base"),
        (asset, D(5), "add_on"),
    ]
    summary = slice_summary(packages, state.fills)
    assert summary["eligible_positions"] == summary["positions_at_least_2x"] == 1
    assert summary["eligible_pairs"] == 0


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


def test_scaled_screen_uses_no_size_for_both_no_methods(market):
    forecast, contract = market
    scenario = Scenario(30, 120, assignment=("yes1-60", "no-edge-10", "no-lowest-10"))
    packages = list(scenario.packages(forecast, contract, delay=15))
    assert {p.variant.name: p.adaptive.multiple for p in packages} == {
        "yes1-60": 30,
        "no-edge-10": 120,
        "no-lowest-10": 120,
    }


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
