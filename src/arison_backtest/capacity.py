"""Adaptive settlement-only execution for the research portfolio."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import ROUND_FLOOR

from .model import (
    FEE_QUANTUM,
    FILL_QUANTUM,
    LATENCY,
    LOT,
    ONE,
    VARIANTS,
    ZERO,
    D,
    Intent,
    costs,
    walk,
)
from .replay import entry_closed, prepare, quote_entry, summarize
from .slicing import SlicedEntry

TOP_TWO = frozenset(("ZBAA", "KDAL", "KHOU", "WMKK", "ZGSZ", "RJTT"))
TOP_ONE = frozenset(("RKSI", "EGLC", "KLAX", "KAUS", "EHAM"))
NO_OVERLAY = frozenset(("ZGSZ", "RJTT", "KLAX", "KAUS"))
ROSTER = TOP_TWO | TOP_ONE
STRATEGIES = {v.name: v for v in VARIANTS if v.name in ("yes1-60", "yes2-80", "no-edge-10")}
VARIANT_BY_NAME = {v.name: v for v in VARIANTS}
SLIPPAGE = D(".01")
AMOUNT_QUANTA = dict(
    zip(
        map(D, (".1", ".01", ".005", ".0025", ".001", ".0001")),
        map(D, (".001", ".0001", ".00001", ".000001", ".00001", ".000001")),
        strict=True,
    )
)
WEATHER_FEE_CHANGE = datetime(2026, 11, 20, 23, 59, tzinfo=UTC)


def encoded_buy(token, notional, limit):
    terms = token.terms
    precision = AMOUNT_QUANTA.get(terms.tick)
    if precision is None or limit <= ZERO or limit % terms.tick:
        return None
    budget = notional.quantize(LOT, rounding=ROUND_FLOOR)
    if budget < ONE:
        return None
    signed_shares = (budget / limit).quantize(precision, rounding=ROUND_FLOOR)
    if signed_shares < terms.minimum or budget / signed_shares >= limit + D(".0001"):
        return None
    return budget


@dataclass(frozen=True)
class Scenario:
    yes: int
    no: int
    depth: D = ONE
    cash: D | None = None
    mode: str = "adaptive"
    assignment: tuple[str, ...] = ()
    override: str | None = None
    fee_policy: str = "captured"
    one_shot: bool = False

    def variants_for(self, station):
        names = self.assignment or station_strategies(station)
        if self.override:
            kind = VARIANT_BY_NAME[self.override].kind
            names = tuple(
                self.override if VARIANT_BY_NAME[name].kind == kind else name for name in names
            )
        return tuple(VARIANT_BY_NAME[name] for name in names)

    def packages(self, forecast, market, delay):
        station = forecast.station
        if not self.assignment and station not in ROSTER:
            return
        for variant in self.variants_for(station):
            variant = replace(variant, sliced=self.mode == "legacy-sliced")
            multiple = self.no if variant.kind.startswith("no-") else self.yes
            package = prepare(forecast, market, variant, multiple, delay)
            if self.fee_policy == "dated" and package.deadline <= WEATHER_FEE_CHANGE:
                package.selected = tuple(earlier_weather_fee(t) for t in package.selected)
                package.choices = tuple(
                    (earlier_weather_fee(t), probability, ordinal)
                    for t, probability, ordinal in package.choices
                )
            if self.mode == "adaptive":
                package.adaptive = Adaptive(
                    multiple,
                    self.depth,
                    variant.cap,
                    crosses_fee_change=self.fee_policy == "dated"
                    and package.opening < WEATHER_FEE_CHANGE < package.deadline,
                    one_shot=self.one_shot,
                )
            yield package


def earlier_weather_fee(token):
    if token.terms.fee_rate == D(".01"):
        return replace(token, terms=replace(token.terms, fee_rate=D(".05")))
    return token


def station_strategies(station):
    if station not in ROSTER:
        return tuple(STRATEGIES)
    yes = "yes2-80" if station in TOP_TWO else "yes1-60"
    return (yes, "no-edge-10") if station in NO_OVERLAY else (yes,)


def scenarios():
    result = {
        "legacy-5x-one-shot": Scenario(5, 5, mode="legacy-one-shot"),
        "legacy-5x-sliced": Scenario(5, 5, mode="legacy-sliced"),
    }
    for yes, no in ((5, 5), (10, 40), (20, 80), (30, 120), (30, 30)):
        key = f"adaptive-{yes}-{no}"
        result[key] = Scenario(yes, no)
        result[f"{key}-half-depth"] = Scenario(yes, no, D(".5"))
    for depth, suffix in ((ONE, ""), (D(".5"), "-half-depth")):
        for cash in (1000, 5000, 10000):
            result[f"adaptive-30-120{suffix}-cash-{cash}"] = Scenario(30, 120, depth, D(cash))
    return result


def parameter_scenarios():
    return {
        "reference": Scenario(30, 120),
        **{
            name: Scenario(30, 120, override=name)
            for name in ("yes2-70", "yes2-90", "no-edge-15", "no-edge-20", "yes1-50")
        },
    }


def paired_positions(state, strategy):
    positions = defaultdict(dict)
    for row in state.fills:
        if row["strategy"] != strategy:
            continue
        day = positions[row["station"], row["day"]]
        position = day.setdefault(row["asset"], [ZERO, ZERO, ZERO])
        position[0] += row["shares"]
        position[1] += row["notional"] + row["fee"]
        position[2] += row["net"] if row["net"] is not None else ZERO
    return positions


def paired_changes(reference, alternative, strategy):
    """Account for changes to the affected strategy on the same station-days."""
    kind = VARIANT_BY_NAME[strategy].kind
    baseline = next(v.name for v in STRATEGIES.values() if v.kind == kind)
    ref, ref_packages, _ = reference
    alt, alt_packages, _ = alternative
    old, new = paired_positions(ref, baseline), paired_positions(alt, strategy)
    groups = defaultdict(Counter)
    for key in old.keys() | new.keys():
        before, after = old.get(key, {}), new.get(key, {})
        if not before:
            name = "added_fill"
        elif not after:
            name = "dropped_fill"
        elif before.keys() != after.keys():
            name = "switched_no_bracket" if kind == "no-edge" else "different_yes_legs_filled"
        else:
            name = "same_tokens_changed_position" if before != after else "unchanged_position"
        group = groups[name]
        group["station_days"] += 1
        group["baseline_pnl"] += sum((p[2] for p in before.values()), ZERO)
        group["alternative_pnl"] += sum((p[2] for p in after.values()), ZERO)
        group["baseline_spend"] += sum((p[1] for p in before.values()), ZERO)
        group["alternative_spend"] += sum((p[1] for p in after.values()), ZERO)
    result = {"baseline": baseline, "groups": dict(groups)}
    if kind == "no-edge":
        old_locks, new_locks = (
            {
                (p.forecast.station, p.forecast.day): next(iter(p.adaptive.legs))
                for p in packages
                if p.variant.name == name and p.adaptive.legs
            }
            for name, packages in ((baseline, ref_packages), (strategy, alt_packages))
        )
        result["different_no_reference"] = sum(
            old_locks[key] != new_locks[key] for key in old_locks.keys() & new_locks.keys()
        )
    return result


def unit_cost(price, rate):
    return price + price * (ONE - price) * rate


def budget_fill(levels, budget, token):
    found = walk(levels, budget=budget)
    if not found:
        return None
    price, quantity = found[-1]
    found[-1] = price, quantity.quantize(FILL_QUANTUM, rounding=ROUND_FLOOR)
    if not found[-1][1]:
        found.pop()
    shares = sum((qty for _, qty in found), ZERO)
    if shares < token.terms.minimum or shares <= ZERO:
        return None
    return shares, found, costs(found, token.terms.fee_rate)


@dataclass
class Leg:
    token: object
    base_shares: D
    reference: D
    target: D
    probability: D | None = None
    filled: D = ZERO
    worst: D = ZERO
    paid: D = ZERO

    @property
    def fraction(self):
        return self.filled / self.target

    @property
    def remaining(self):
        return max(ZERO, self.target - self.filled)


@dataclass
class Adaptive:
    multiple: int
    haircut: D
    cap: D | None
    crosses_fee_change: bool = False
    one_shot: bool = False
    initial_depth: D | None = None
    legs: dict = field(default_factory=dict)
    taken: SlicedEntry = field(default_factory=SlicedEntry)
    matched: SlicedEntry = field(default_factory=SlicedEntry)
    last_fill: dict = field(default_factory=dict)

    def usable_book(self, book):
        if self.haircut == ONE or not book.asks:
            return book
        return replace(book, asks=tuple((p, q * self.haircut) for p, q in book.asks))

    def observe(self, book, *, exchange=False):
        taken = self.matched if exchange else self.taken
        last_fill = self.last_fill.get(book.asset)
        if book.asset in taken.consumed and (
            exchange or last_fill is None or book.venue > last_fill
        ):
            taken.observe(self.usable_book(book))

    def remaining_tokens(self):
        return tuple(
            leg.token
            for leg in self.legs.values()
            if leg.remaining >= max(LOT, leg.token.terms.minimum)
        )

    def reference(self, token, probability, books, at):
        quoted = self.fee_token(token, at)
        if books.reference_time != at:
            books.reference_time = at
            books.references.clear()
        if quoted not in books.references:
            status, intent = quote_entry(quoted, books, at, 1)
            if intent is None:
                books.references[quoted] = None, status
            else:
                book = books.ask_book(token.asset, at)
                budget = encoded_buy(quoted, intent.budget, intent.price)
                fill = (
                    budget_fill(((p, q) for p, q in book.asks if p <= intent.price), budget, quoted)
                    if budget is not None
                    else None
                )
                if fill:
                    shares, _, paid = fill
                    books.references[quoted] = (shares, sum(paid) / shares), intent.price
                else:
                    books.references[quoted] = None, "depth_or_venue_minimum"
        cached, price = books.references[quoted]
        if cached is None:
            return None, price
        shares, reference = cached
        if probability is not None and probability <= reference:
            return None, "no_positive_edge"
        return Leg(token, shares, reference, shares * self.multiple, probability), price

    def fee_token(self, token, at):
        if self.crosses_fee_change and at is not None and at < WEATHER_FEE_CHANGE:
            return earlier_weather_fee(token)
        return token

    def lock(self, package, books, at):
        if package.variant.kind.startswith("yes"):
            found = [self.reference(t, None, books, at) for t in package.selected]
            if not found:
                return "no_candidate"
            for leg, status in found:
                if leg is None:
                    return status
            if self.cap is not None and sum(price for _, price in found) > self.cap:
                return "price_cap"
            selected = [leg for leg, _ in found]
        elif package.variant.kind == "no-lowest":
            if not package.selected:
                return "no_candidate"
            leg, status = self.reference(package.selected[0], None, books, at)
            if leg is None:
                return status
            selected = [leg]
        else:
            candidates = []
            reasons = Counter()
            for token, probability, ordinal in package.choices:
                leg, status = self.reference(token, probability, books, at)
                if leg is None:
                    reasons[status] += 1
                else:
                    candidates.append(
                        (probability / leg.reference - ONE, -ordinal, token.asset, leg)
                    )
            if not candidates:
                return reasons.most_common(1)[0][0] if reasons else "no_candidate"
            selected = [max(candidates, key=lambda row: row[:3])[3]]
        self.legs = {leg.token.asset: leg for leg in selected}
        package.selected = tuple(leg.token for leg in selected)
        return "ready"

    def depth(self, leg, books, at, raw_cap):
        token = self.fee_token(leg.token, at + LATENCY)
        if entry_closed(token, at) or books.bid(token.asset, at) != "ready":
            return (), "entry_quote_unavailable"
        book = books.ask_book(token.asset, at)
        if book is None or not book.asks:
            return (), "ask_depth_unknown"
        levels = []
        blocked_by_price = False
        for price, quantity in self.taken.available(self.usable_book(book), ONE):
            all_in = unit_cost(price, token.terms.fee_rate)
            if price > raw_cap or all_in > leg.reference + SLIPPAGE:
                blocked_by_price = True
                break
            if leg.probability is not None and all_in >= leg.probability:
                blocked_by_price = True
                break
            if not price % token.terms.tick:
                levels.append((price, quantity))
        return tuple(levels), "price_cap" if blocked_by_price else "depth_or_venue_minimum"

    def quote(self, leg, levels, quantity, arrival=None):
        token = self.fee_token(leg.token, arrival)
        quantity = quantity.quantize(LOT, rounding=ROUND_FLOOR)
        if quantity < max(token.terms.minimum, LOT):
            return None
        selected = walk(levels, shares=quantity)
        if selected is None:
            return None
        notional = sum(p * q for p, q in selected)
        worst = selected[-1][0]
        budget = encoded_buy(token, notional, worst)
        if budget is None:
            return None
        quoted = budget_fill(selected, budget, token)
        if quoted is None:
            return None
        # Fee on each dollar is at most the rate. Allow for rounding at every tick.
        ticks = int(worst / token.terms.tick) + 1
        reserve = budget * (ONE + token.terms.fee_rate) + ticks * FEE_QUANTUM
        return Intent(token, quantity, worst, budget, reserve, sum(quoted[2]))

    def clip(self, legs, books, at, available, *, recovery=False):
        arrival = at + LATENCY if self.crosses_fee_change else None
        visible = []
        for leg in legs:
            partner_worst = max(
                (other.worst for other in self.legs.values() if other is not leg), default=ZERO
            )
            limit = ONE if self.cap is None else self.cap - partner_worst
            levels, reason = self.depth(leg, books, at, limit)
            if not levels:
                return (), reason
            visible.append(levels)
        ladders = [(tuple(visible), min(leg.remaining / leg.target for leg in legs))]
        if recovery:
            leg = legs[0]
            leader = max(other.fraction for other in self.legs.values())
            ladders = [(tuple(visible), min(ONE, leader) - leg.fraction)]
        elif len(legs) == 2:
            first, second = legs
            first_levels, second_levels = visible
            ladders = [
                (
                    (
                        first_levels[:index],
                        tuple(
                            (p, q)
                            for p, q in second_levels
                            if max(p, second.worst) <= self.cap - max(price, first.worst)
                        ),
                    ),
                    min(leg.remaining / leg.target for leg in legs),
                )
                for index, (price, _) in enumerate(first_levels, 1)
            ]
        best = ()
        best_fraction = ZERO
        reason = "depth_or_venue_minimum"
        for books_by_leg, goal in ladders:
            fraction = min(
                goal,
                *(
                    sum((q for _, q in levels), ZERO) / leg.target
                    for leg, levels in zip(legs, books_by_leg, strict=True)
                ),
            )
            if fraction <= best_fraction:
                continue
            if self.one_shot and fraction < goal:
                continue
            quotes = tuple(
                self.quote(leg, levels, min(leg.remaining, fraction * leg.target), arrival)
                for leg, levels in zip(legs, books_by_leg, strict=True)
            )
            if any(quote is None for quote in quotes):
                continue
            reserve = sum(quote.reserve for quote in quotes)
            if available is not None and reserve > available:
                reason = "cash_insufficient"
                if self.one_shot:
                    continue
                # A proportional decrease is conservative because the cheaper levels fill first.
                fraction *= max(ZERO, available) / reserve
                quotes = tuple(
                    self.quote(leg, levels, min(leg.remaining, fraction * leg.target), arrival)
                    for leg, levels in zip(legs, books_by_leg, strict=True)
                )
                if (
                    any(quote is None for quote in quotes)
                    or sum(q.reserve for q in quotes) > available
                ):
                    continue
            if fraction > best_fraction:
                best, best_fraction = quotes, fraction
        return best, "ready" if best else reason

    def plan(self, package, books, at, available):
        if not self.legs:
            status = self.lock(package, books, at)
            if status != "ready":
                return (), status
            initial = []
            for leg in self.legs.values():
                levels, _ = self.depth(leg, books, at, self.cap if self.cap is not None else ONE)
                initial.append(sum((qty for _, qty in levels), ZERO) / leg.target)
            self.initial_depth = min(initial)
        if self.one_shot and any(leg.filled for leg in self.legs.values()):
            return (), "one_shot_completed"
        legs = sorted(self.legs.values(), key=lambda leg: leg.fraction)
        if len(legs) == 2 and legs[0].fraction < legs[1].fraction:
            recovery, reason = self.clip(legs[:1], books, at, available, recovery=True)
            if recovery:
                return recovery, reason
            gap = (min(ONE, legs[1].fraction) - legs[0].fraction) * legs[0].target
            # Permit paired growth through a residual difference too small for a buy.
            if (
                gap >= max(LOT, legs[0].token.terms.minimum)
                and gap * (legs[0].reference + SLIPPAGE) >= ONE
            ):
                return (), reason
        return self.clip(legs, books, at, available)

    def execute(self, intent, books, at):
        token = intent.token
        book = books.ask_book(token.asset, at)
        if book is None or not book.asks or entry_closed(token, at):
            return None
        leg = self.legs[token.asset]
        levels = (
            (price, quantity)
            for price, quantity in self.matched.available(self.usable_book(book), intent.price)
            if not price % token.terms.tick
        )
        fill = budget_fill(levels, intent.budget, token)
        if fill is None:
            return None
        shares, selected, paid = fill
        all_in = sum(paid) / shares
        if (
            sum(paid) > intent.reserve
            or all_in > leg.reference + SLIPPAGE
            or (leg.probability is not None and all_in >= leg.probability)
        ):
            return None
        leg.filled += shares
        leg.worst = max(leg.worst, selected[-1][0])
        leg.paid += sum(paid)
        self.last_fill[token.asset] = at
        for ledger in (self.taken, self.matched):
            taken = ledger.consumed.setdefault(token.asset, {})
            for price, size in selected:
                taken[price] = taken.get(price, ZERO) + size
        return fill


def measured(state, packages):
    totals = summarize(state.fills)
    monthly, by_station, by_strategy = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in state.fills:
        monthly[row["day"].strftime("%Y-%m")].append(row)
        by_station[row["station"]].append(row)
        by_strategy[row["strategy"]].append(row)
    reason_map = defaultdict(Counter)
    target = executed = slippage = unmatched_cost = unmatched_net = unmatched_shares = ZERO
    locked = unmatched_pairs = 0
    package_month = defaultdict(Counter)
    package_strategy = defaultdict(Counter)
    outcomes = defaultdict(Counter)
    for package in packages:
        name, month = package.variant.name, package.forecast.day.strftime("%Y-%m")
        reason_map[name].update(package.reasons)
        if not (
            package.adaptive is not None
            and any(leg.filled for leg in package.adaptive.legs.values())
            or package.filled
        ):
            outcomes[name][package.last_reason or "window_unavailable"] += 1
        package_month[month]["opportunities"] += 1
        package_strategy[name]["opportunities"] += 1
        if package.adaptive is None or not package.adaptive.legs:
            continue
        legs = list(package.adaptive.legs.values())
        locked += 1
        package_month[month]["references"] += 1
        package_strategy[name]["references"] += 1
        for leg in legs:
            target += leg.target
            executed += leg.filled
            slippage += leg.paid - leg.filled * leg.reference
            package_month[month]["target_shares"] += leg.target
            package_month[month]["filled_shares"] += leg.filled
            package_strategy[name]["target_shares"] += leg.target
            package_strategy[name]["filled_shares"] += leg.filled
            package_strategy[name]["shares_over_target"] += max(ZERO, leg.filled - leg.target)
        if len(legs) == 2:
            low, high = sorted(legs, key=lambda leg: leg.fraction)
            excess = (high.fraction - low.fraction) * high.target
            if excess >= LOT:
                unmatched_pairs += 1
                price = high.paid / high.filled
                unmatched_cost += excess * price
                unmatched_shares += excess
                if high.token.payout is not None:
                    unmatched_net += excess * (high.token.payout - price)
    for month, fields in package_month.items():
        totals_month = summarize(monthly[month])
        totals_month.update(fields)
        monthly[month] = totals_month
    strategy_totals = {}
    for name, fields in sorted(package_strategy.items()):
        strategy_totals[name] = summarize(by_strategy[name]) | dict(fields)
    totals.update(
        {
            "opportunities": len(packages),
            "references": locked,
            "target_shares": target,
            "filled_shares": executed,
            "slippage_per_share": slippage / executed if executed else None,
            "unmatched_pairs": unmatched_pairs,
            "unmatched_shares": unmatched_shares,
            "unmatched_cost": unmatched_cost,
            "unmatched_net": unmatched_net,
            "peak_funding": state.peak_funding,
            "peak_reservations": state.peak_reservations,
            "peak_open_cost": state.peak_open_cost,
            "drawdown": state.drawdown,
            "checks_by_strategy": dict(reason_map),
            "no_fill_by_last_reason": dict(outcomes),
            "months": dict(sorted(monthly.items())),
            "stations": {key: summarize(rows) for key, rows in sorted(by_station.items())},
            "strategies": strategy_totals,
        }
    )
    return totals
