"""Receive-clock entry replay, conservative maker exits and portfolio accounting."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache, partial
from heapq import heappop, heappush
from itertools import count, groupby

from .model import (
    AGE,
    FILL_QUANTUM,
    LATENCY,
    LOT,
    ONE,
    RETRY,
    ZERO,
    D,
    costs,
    order,
    walk,
)


@dataclass
class Package:
    forecast: object
    market: object
    variant: object
    scale: int
    opening: object
    deadline: object
    selected: tuple = ()
    choices: tuple = ()
    next_check: object = None
    pending: bool = False
    filled: set = field(default_factory=set)
    used: D = ZERO
    reasons: Counter = field(default_factory=Counter)
    last_reason: str = ""


def prepare(forecast, market, variant, scale, delay=0):
    opening, deadline = forecast.window(delay)
    package = Package(forecast, market, variant, scale, opening, deadline, next_check=opening)
    ranked = forecast.ranked
    if variant.kind.startswith("yes"):
        matching = [market.brackets.get(b.bounds) for b in ranked[: int(variant.kind[-1])]]
        if all(matching):
            package.selected = tuple(row.yes for row in matching)
    elif variant.threshold is not None:
        candidates = [b for b in ranked[2:] if b.probability < variant.threshold]
        if variant.kind == "no-lowest":
            candidates = sorted(candidates, key=lambda b: (b.probability, b.ordinal))[:1]
        package.choices = tuple(
            (market.brackets[b.bounds].no, ONE - b.probability, b.ordinal)
            for b in candidates
            if b.bounds in market.brackets and market.brackets[b.bounds].no
        )
        if variant.kind == "no-lowest":
            package.selected = tuple(row[0] for row in package.choices)
    return package


class Books:
    def __init__(self):
        self.quotes = {}
        self.depth = {}

    def update(self, book):
        previous = self.quotes.get(book.asset)
        if (
            book.received - book.venue > AGE
            or book.venue > book.received
            or (previous and book.venue < previous.venue)
        ):
            return False
        previous_depth = self.depth.get(book.asset)
        if book.depth and (not previous_depth or book.venue >= previous_depth.venue):
            self.depth[book.asset] = book
        if previous is None or (book.venue, not book.depth) >= (previous.venue, not previous.depth):
            self.quotes[book.asset] = book
        return True

    def bid(self, asset, at):
        book = self.quotes.get(asset)
        if not book or not book.fresh(at) or book.bids is None:
            return "bid_unknown"
        return "ready" if book.bids else "no_bid"

    def ask_book(self, asset, at):
        book = self.depth.get(asset)
        quote = self.quotes.get(asset)
        if not book or not book.fresh(at):
            return None
        if quote and quote.fresh(at) and quote.venue >= book.venue and quote.asks is not None:
            # A later BBO change can disprove old depth but cannot add depth.
            if (quote.asks or ())[:1] != (book.asks or ())[:1]:
                return None
        return book


def plan(package, books, at):
    selected = package.selected
    if not selected and package.variant.kind == "no-edge":
        found = []
        reasons = Counter()
        for token, probability, ordinal in package.choices:
            status, intent = quote_entry(token, books, at, package.scale)
            if not intent:
                reasons[status] += 1
                continue
            expected = (
                sum(
                    q
                    for _, q in walk(
                        books.ask_book(token.asset, at).asks,
                        budget=intent.budget,
                        limit=intent.price,
                    )
                )
                * probability
            )
            edge = expected / intent.quoted_cost - ONE
            if edge > ZERO:
                found.append((edge, -ordinal, token.asset, intent))
        if found:
            return (max(found, key=lambda row: row[:3])[3],), "ready"
        if not package.choices:
            return (), "no_candidate"
        return (), reasons.most_common(1)[0][0] if reasons else "no_positive_edge"
    if not selected:
        return (), "no_candidate"
    candidates = [t for t in selected if t.asset not in package.filled and t.terms.opened <= at]
    if not candidates:
        return (), "no_open_leg"
    if not package.filled and len(candidates) != len(selected):
        return (), "market_not_open"
    quoted = [quote_entry(t, books, at, package.scale) for t in candidates]
    statuses = {status for status, _ in quoted}
    if "bid_unknown" in statuses:
        return (), "bid_unknown"
    for status, intent in quoted:
        if not intent and status != "no_bid":
            return (), status
    intents = tuple(intent for _, intent in quoted if intent)
    if not intents:
        return (), "no_bid"
    if package.variant.cap is not None and (
        package.used + sum(i.price for i in intents) > package.variant.cap
    ):
        return (), "price_cap"
    return intents, "ready"


def quote_entry(token, books, at, scale):
    if token.terms.fee_rate is None:
        return "fee_unknown", None
    if at < token.terms.opened or (token.closed and at >= token.closed):
        return "market_not_open", None
    status = books.bid(token.asset, at)
    if status != "ready":
        return status, None
    book = books.ask_book(token.asset, at)
    if not book:
        return "ask_depth_unknown", None
    intent = order(token, book, scale)
    return ("ready", intent) if intent else ("depth_or_venue_minimum", None)


def execute(intent, books, at):
    if intent.token.closed and at >= intent.token.closed:
        return None
    book = books.ask_book(intent.token.asset, at)
    if not book or not book.asks:
        return None
    found = walk(book.asks, budget=intent.budget, limit=intent.price)
    if found is None:
        return None
    levels = tuple(
        (p, q.quantize(FILL_QUANTUM, rounding="ROUND_FLOOR") if idx == len(found) - 1 else q)
        for idx, (p, q) in enumerate(found)
    )
    levels = tuple((p, q) for p, q in levels if q)
    shares = sum((q for _, q in levels), ZERO)
    if shares < intent.token.terms.minimum:
        return None
    return shares, levels, costs(levels, intent.token.terms.fee_rate)


def maker_sale(tape, token, started, cutoff, shares, vwap, multiple):
    terms = token.terms
    target = (vwap * multiple / terms.tick).to_integral_value(rounding="ROUND_CEILING") * terms.tick
    qty = (shares / 2).quantize(LOT, rounding="ROUND_FLOOR")
    stop = min(filter(None, (cutoff, token.closed, token.settled)))
    if target >= ONE or qty < terms.minimum or started + LATENCY >= stop:
        return None, "ineligible"
    books = Books()
    due = started + LATENCY
    resting = None
    saw_depth = False
    for book in tape.events((token.asset,), started - AGE, stop, depth_only=True):
        if not books.update(book) or book.bids is None:
            continue
        if book.received < due:
            continue
        saw_depth = True
        if resting is None:
            if not book.bids or book.bids[0][0] < target:
                resting = book.received
            continue
        if book.venue > resting and sum(size for price, size in book.bids if price > target) >= qty:
            return (book.received, qty, target), "sold"
    if not saw_depth:
        return None, "exit_depth_unknown"
    if not tape.covers((token.asset,), started - AGE, stop, exit=True):
        return None, "exit_depth_incomplete"
    return None, "unfilled"


@dataclass
class Portfolio:
    exit_multiple: int
    starting_cash: D | None
    cash: D | None = None
    reserved: D = ZERO
    realized: D = ZERO
    peak_realized: D = ZERO
    drawdown: D = ZERO
    fills: list = field(default_factory=list)
    pending_cash: list = field(default_factory=list)

    def __post_init__(self):
        self.cash = self.starting_cash

    def advance(self, at):
        while self.pending_cash and self.pending_cash[0][0] <= at:
            _, _, proceeds, realized = heappop(self.pending_cash)
            if self.cash is not None:
                self.cash += proceeds
            self.realized += realized
            self.peak_realized = max(self.realized, self.peak_realized)
            self.drawdown = max(self.drawdown, self.peak_realized - self.realized)


def timeline(packages, tape):
    opening = min(p.opening for p in packages)
    closing = packages[0].deadline
    assets = {t.asset for p in packages for t in (*p.selected, *(row[0] for row in p.choices))}
    yield opening, 0, None
    if assets:
        # Read one market at a time via bounded, receipt-ordered batches.
        for at, rows in groupby(
            tape.events(assets, opening - AGE, closing), key=lambda b: b.received
        ):
            if at < opening:
                yield opening, -1, tuple(rows)
            else:
                yield at, 0, tuple(rows)


def arm_key(variant, scale, multiple):
    return variant.name, scale, multiple


def run(
    rows,
    tape,
    variant,
    scale,
    exit_multiple,
    cutoff,
    *,
    delay=0,
    starting_cash=D(1000),
    fixed_entries=None,
):
    if fixed_entries is None:
        return run_matrix(
            rows,
            tape,
            [(variant, scale, exit_multiple)],
            cutoff,
            delay=delay,
            starting_cash=starting_cash,
        )[arm_key(variant, scale, exit_multiple)]
    state = Portfolio(exit_multiple, starting_cash)
    sequence = count()
    for entry in fixed_entries:
        at, package, intent, fill = entry
        state.advance(at)
        record(state, tape, at, package, intent, fill, cutoff, sequence)
    state.advance(cutoff)
    return state, [], fixed_entries


def run_matrix(rows, tape, arms, cutoff, *, delay=0, starting_cash=D(1000)):
    """Share archive decoding across arms with independently funded portfolios."""
    results = {
        arm_key(variant, scale, multiple): (Portfolio(multiple, starting_cash), [], [])
        for variant, scale, multiple in arms
    }
    choose_sale = lru_cache(maxsize=4096)(partial(maker_sale, tape))
    sequence = count()
    queue = []
    openings = iter(sorted(rows, key=lambda row: (row[0].window(delay)[0], row[0].station)))
    upcoming = next(openings, None)

    def push(at, priority, tag, payload):
        heappush(queue, (at, priority, next(sequence), tag, payload))

    def stream(watchers, cohort, books, iterator):
        event = next(iterator, None)
        if event:
            at, priority, data = event
            push(at, priority, "market", (watchers, cohort, books, iterator, data))

    while queue or upcoming:
        if upcoming and (not queue or upcoming[0].window(delay)[0] <= queue[0][0]):
            forecast, market = upcoming
            upcoming = next(openings, None)
            opening, closing = forecast.window(delay)
            if opening >= closing or opening > cutoff:
                continue
            cohort, watchers = [], defaultdict(set)
            for variant, scale, multiple in arms:
                key = arm_key(variant, scale, multiple)
                package = prepare(forecast, market, variant, scale, delay)
                results[key][1].append(package)
                watched = {t.asset for t in package.selected} | {
                    row[0].asset for row in package.choices
                }
                if not watched:
                    package.last_reason = "no_candidate"
                    package.reasons["no_candidate"] += 1
                    continue
                for asset in watched:
                    watchers[asset].add(len(cohort))
                cohort.append((key, package))
            if cohort:
                iterator = iter(timeline([p for _, p in cohort], tape))
                stream(watchers, cohort, Books(), iterator)
            continue

        at, priority, _, tag, payload = heappop(queue)
        if at > cutoff:
            break
        if tag == "arrival":
            key, package, books, intents = payload
            state, _, entries = results[key]
            state.advance(at)
            package.pending = False
            for intent in intents:
                state.reserved -= intent.reserve
                fill = execute(intent, books, at)
                if not fill:
                    package.reasons["fok_unfilled"] += 1
                    package.last_reason = "fok_unfilled"
                    continue
                if starting_cash is not None:
                    assert state.cash >= sum(fill[2])
                    state.cash -= sum(fill[2])
                package.filled.add(intent.token.asset)
                package.used += fill[1][-1][0]
                entries.append((at, package, intent, fill))
                record(
                    state,
                    tape,
                    at,
                    package,
                    intent,
                    fill,
                    cutoff,
                    sequence,
                    choose_sale=choose_sale,
                )
            continue

        watchers, cohort, books, iterator, data = payload
        if all(completed(package) for _, package in cohort):
            iterator.close()
            continue
        stream(watchers, cohort, books, iterator)
        changed = set()
        for book in data or ():
            if books.update(book):
                changed.update(watchers[book.asset])
        if priority < 0:
            continue
        event_packages = sorted(changed) if data is not None else range(len(cohort))
        for index in event_packages:
            key, package = cohort[index]
            if (
                completed(package)
                or package.pending
                or at < package.next_check
                or at + LATENCY > cutoff
                or at + LATENCY >= package.deadline
            ):
                continue
            state = results[key][0]
            state.advance(at)
            package.next_check = at + RETRY
            intents, reason = plan(package, books, at)
            if intents:
                reserve = sum(i.reserve for i in intents)
                if state.cash is not None and state.cash - state.reserved < reserve:
                    reason = "cash_insufficient"
                else:
                    if package.variant.kind == "no-edge" and not package.selected:
                        package.selected = (intents[0].token,)
                    state.reserved += reserve
                    package.pending = True
                    push(at + LATENCY, 1, "arrival", (key, package, books, intents))
            package.reasons[reason] += 1
            package.last_reason = reason

    for state, _, entries in results.values():
        state.advance(cutoff)
    return results


def completed(package):
    return package.selected and len(package.filled) == len(package.selected)


def record(state, tape, at, package, intent, fill, cutoff, sequence, *, choose_sale=None):
    token = intent.token
    shares, levels, (notional, fee) = fill
    cost = notional + fee
    vwap = notional / shares
    if choose_sale is None:
        choose_sale = partial(maker_sale, tape)
    sale, exit_status = (
        choose_sale(token, at, cutoff, shares, vwap, state.exit_multiple)
        if state.exit_multiple
        else (None, "hold")
    )
    remaining = shares
    proceeds = ZERO
    weighted_days = ZERO
    if sale:
        when, qty, price = sale
        remaining -= qty
        proceeds = qty * price
        heappush(
            state.pending_cash, (when, next(sequence), proceeds, proceeds - cost * qty / shares)
        )
        weighted_days += cost * qty / shares * D(str((when - at).total_seconds())) / 86400
    settled = token.settled if token.payout is not None else None
    payout = remaining * token.payout if settled and at <= settled <= cutoff else None
    if payout is not None:
        heappush(
            state.pending_cash,
            (settled, next(sequence), payout, payout - cost * remaining / shares),
        )
    weighted_days += (
        cost
        * remaining
        / shares
        * D(str((settled - at if payout is not None else cutoff - at).total_seconds()))
        / 86400
    )
    state.fills.append(
        {
            "station": package.forecast.station,
            "day": package.forecast.day,
            "evidence": package.forecast.evidence,
            "asset": token.asset,
            "planned_shares": intent.shares,
            "shares": shares,
            "filled_at": at,
            "limit": intent.price,
            "worst": levels[-1][0],
            "levels": levels,
            "notional": notional,
            "fee": fee,
            "fee_rate": token.terms.fee_rate,
            "sale": sale,
            "exit_status": exit_status,
            "sale_proceeds": proceeds,
            "payout": payout,
            "payout_per_share": token.payout,
            "settled_at": settled,
            "cash_days": weighted_days,
            "open_cost": cost * remaining / shares if payout is None else ZERO,
            "net": proceeds + payout - cost if payout is not None else None,
        }
    )


def summarize(fills):
    costs_paid = sum((r["notional"] + r["fee"] for r in fills), ZERO)
    closed = [r["net"] for r in fills if r["net"] is not None]
    wins = [p for p in closed if p > ZERO]
    losses = [p for p in closed if p < ZERO]
    return {
        "buys": len(fills),
        "traded_days": len({(r["station"], r["day"]) for r in fills}),
        "resolved": len(closed),
        "unresolved": len(fills) - len(closed),
        "maker_sales": sum(r["sale"] is not None for r in fills),
        "exit_evidence": dict(Counter(r["exit_status"] for r in fills)),
        "buy_cost": costs_paid,
        "fees": sum((r["fee"] for r in fills), ZERO),
        "cash_days": sum((r["cash_days"] for r in fills), ZERO),
        "open_cost": sum((r["open_cost"] for r in fills), ZERO),
        "closed_pnl": sum(closed, ZERO),
        "pnl_per_resolved_buy_cost": (
            sum(closed, ZERO) / sum(r["notional"] + r["fee"] for r in fills if r["net"] is not None)
            if closed
            else None
        ),
        "win_rate": D(len(wins)) / len(closed) if closed else None,
        "mean_gain": sum(wins, ZERO) / len(wins) if wins else None,
        "mean_loss": sum(losses, ZERO) / len(losses) if losses else None,
        "worst_loss": min(losses) if losses else None,
    }


def breakdown(fills):
    groups = defaultdict(list)
    for row in fills:
        for key in (row["station"], row["day"].strftime("%Y-%m"), row["evidence"]):
            groups[key].append(row)
    return {key: summarize(group) for key, group in sorted(groups.items())}
