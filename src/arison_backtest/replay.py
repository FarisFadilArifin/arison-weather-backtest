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
from .slicing import SlicedEntry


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
    watch_index: int | None = None
    next_check: object = None
    queued_check: object = None
    pending: bool = False
    filled: set = field(default_factory=set)
    used: D = ZERO
    reasons: Counter = field(default_factory=Counter)
    last_reason: str = ""
    slices: SlicedEntry | None = None
    adaptive: object = None

    def adding(self):
        return (
            bool(self.selected)
            and self.slices is not None
            and len(self.slices.legs) == len(self.selected)
        )

    def unfilled_tokens(self):
        if self.adaptive is not None and self.adaptive.legs:
            return self.adaptive.remaining_tokens()
        if self.adding():
            return tuple(
                t for t in self.selected if self.slices.legs[t.asset].remaining >= t.terms.minimum
            )
        if self.selected:
            return tuple(token for token in self.selected if token.asset not in self.filled)
        return tuple(token for token, _, _ in self.choices)


def prepare(forecast, market, variant, scale, delay=0):
    opening, deadline = forecast.window(delay)
    package = Package(forecast, market, variant, scale, opening, deadline, next_check=opening)
    if variant.sliced:
        package.scale = 1
        package.slices = SlicedEntry()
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
        self.order_time = None
        self.orders = {}
        self.reference_time = None
        self.references = {}
        self.open_packages = set()
        self.exchange = None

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
        if self.orders:
            self.orders.clear()
        if self.references:
            self.references.clear()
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
        if (
            quote is not book
            and quote
            and quote.fresh(at)
            and quote.venue >= book.venue
            and quote.asks is not None
        ):
            # A later BBO change can disprove old depth but cannot add depth.
            if (quote.asks or ())[:1] != (book.asks or ())[:1]:
                return None
        return book


class ExchangeBooks(Books):
    """Share a venue-clock stream across adaptive arms, advancing only for matches."""

    def __init__(self, source, watchers, cohort, open_packages):
        super().__init__()
        self.source = source
        self.watchers = watchers
        self.cohort = cohort
        self.open_packages = open_packages
        self.next_book = next(source, None)

    def advance(self, at):
        while self.next_book is not None and self.next_book.venue <= at:
            book = self.next_book
            self.next_book = next(self.source, None)
            if self.update(book) and book.depth and self.depth.get(book.asset) is book:
                for index in self.watchers[book.asset] & self.open_packages:
                    adaptive = self.cohort[index][1].adaptive
                    if adaptive is not None:
                        adaptive.observe(book, exchange=True)

    def close(self):
        self.source.close()
        self.next_book = None


def plan(package, books, at):
    if package.adding():
        slowest = min(leg.size_multiple for leg in package.slices.legs.values())
        intents = []
        for token in package.unfilled_tokens():
            if entry_closed(token, at) or books.bid(token.asset, at) != "ready":
                continue
            book = books.ask_book(token.asset, at)
            if book and book.asks and (intent := package.slices.quote(token, book, slowest)):
                intents.append(intent)
        return tuple(intents), "add_on_ready" if intents else "add_on_no_affordable_depth"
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
    if books.order_time != at:
        books.order_time = at
        books.orders.clear()
    key = token, scale
    if key not in books.orders:
        books.orders[key] = quote_entry_at(token, books, at, scale)
    return books.orders[key]


def quote_entry_at(token, books, at, scale):
    if token.terms.fee_rate is None:
        return "fee_unknown", None
    if at < token.terms.opened or entry_closed(token, at):
        return "market_not_open", None
    status = books.bid(token.asset, at)
    if status != "ready":
        return status, None
    book = books.ask_book(token.asset, at)
    if not book:
        return "ask_depth_unknown", None
    intent = order(token, book, scale)
    return ("ready", intent) if intent else ("depth_or_venue_minimum", None)


def entry_closed(token, at):
    return (token.closed is not None and at >= token.closed) or (
        token.settled is not None and at >= token.settled
    )


def execute(intent, books, at):
    if entry_closed(intent.token, at):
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


def scan_maker_sale(tape, asset, started, stop, target, qty):
    books = Books()
    due = started + LATENCY
    resting = None
    saw_depth = False
    maker_books = getattr(tape, "maker_books", None)
    rows = (
        maker_books(asset, started - AGE, stop, target)
        if maker_books is not None
        else tape.events((asset,), started - AGE, stop, depth_only=True)
    )
    for at, batch in receipt_batches(rows, due):
        book = None
        for row in batch:
            if books.update(row):
                book = row
        if book is None or book.bids is None or not book.fresh(at):
            continue
        saw_depth = True
        if resting is None:
            if not book.bids or book.bids[0][0] < target:
                resting = at
            continue
        if book.venue > resting and sum(size for price, size in book.bids if price > target) >= qty:
            return (at, qty, target), "sold"
    if not saw_depth:
        return None, "exit_depth_unknown"
    if not tape.covers((asset,), started - AGE, stop, exit=True):
        return None, "exit_depth_incomplete"
    return None, "unfilled"


def maker_sale(tape, token, started, cutoff, shares, vwap, multiple, *, scan=None):
    terms = token.terms
    target = (vwap * multiple / terms.tick).to_integral_value(rounding="ROUND_CEILING") * terms.tick
    qty = (shares / 2).quantize(LOT, rounding="ROUND_FLOOR")
    stop = min(filter(None, (cutoff, token.closed, token.settled)))
    if target >= ONE or qty < terms.minimum or started + LATENCY >= stop:
        return None, "ineligible"
    if scan is None:
        return scan_maker_sale(tape, token.asset, started, stop, target, qty)
    return scan(token.asset, started, stop, target, qty)


def maker_lookup(tape):
    # Identical executable orders can come from independently funded arms and overlays.
    scan = lru_cache(maxsize=65_536)(partial(scan_maker_sale, tape))
    return partial(maker_sale, tape, scan=scan)


@dataclass
class Portfolio:
    exit_multiple: int
    starting_cash: D | None
    cash: D | None = None
    reservations: dict[int, D] = field(default_factory=dict)
    realized: D = ZERO
    peak_realized: D = ZERO
    drawdown: D = ZERO
    fills: list = field(default_factory=list)
    pending_cash: list = field(default_factory=list)
    peak_funding: D = ZERO
    peak_reservations: D = ZERO
    peak_open_cost: D = ZERO
    open_capital: D = ZERO
    pending_costs: list = field(default_factory=list)
    track_capital: bool = False

    def __post_init__(self):
        self.cash = self.starting_cash

    @property
    def reserved(self):
        return sum(self.reservations.values(), ZERO)

    def advance(self, at):
        while self.pending_costs and self.pending_costs[0][0] <= at:
            _, _, cost = heappop(self.pending_costs)
            self.open_capital -= cost
        while self.pending_cash and self.pending_cash[0][0] <= at:
            stamp = self.pending_cash[0][0]
            while self.pending_cash and self.pending_cash[0][0] == stamp:
                _, _, proceeds, realized = heappop(self.pending_cash)
                if self.cash is not None:
                    self.cash += proceeds
                self.realized += realized
            self.peak_realized = max(self.realized, self.peak_realized)
            self.drawdown = max(self.drawdown, self.peak_realized - self.realized)

    def capital(self):
        if self.track_capital:
            reserved = self.reserved
            self.peak_funding = max(self.peak_funding, self.starting_cash - self.cash + reserved)
            self.peak_reservations = max(self.peak_reservations, reserved)
            self.peak_open_cost = max(self.peak_open_cost, self.open_capital)


def receipt_batches(events, opening):
    """Apply all packets received by the opening before its first decision."""
    seed = []
    for at, rows in groupby(events, key=lambda book: book.received):
        if at <= opening:
            seed.extend(rows)
            continue
        if seed is not None:
            yield opening, seed
            seed = None
        yield at, tuple(rows)
    if seed is not None:
        yield opening, seed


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
    choose_sale=None,
):
    if fixed_entries is None:
        return run_matrix(
            rows,
            tape,
            [(variant, scale, exit_multiple)],
            cutoff,
            delay=delay,
            starting_cash=starting_cash,
            choose_sale=choose_sale,
        )[arm_key(variant, scale, exit_multiple)]
    state = Portfolio(exit_multiple, starting_cash)
    sequence = count()
    for entry in fixed_entries:
        at, package, intent, fill = entry
        state.advance(at)
        record(state, tape, at, package, intent, fill, cutoff, sequence, choose_sale=choose_sale)
    state.advance(cutoff)
    return state, [], fixed_entries


def run_matrix(
    rows,
    tape,
    arms,
    cutoff,
    *,
    delay=0,
    starting_cash=D(1000),
    shared=None,
    progress=None,
    choose_sale=None,
    capacity_scenarios=None,
):
    """Share archive decoding across arms with independently funded portfolios."""
    names = ("full",) if shared is None else ("full", "shared")
    regimes = [
        ((name, *arm_key(variant, scale, multiple)), variant, scale, multiple)
        for name in names
        for variant, scale, multiple in arms
    ]
    has_slices = any(variant.sliced for _, variant, _, _ in regimes)
    scenarios = capacity_scenarios
    if scenarios is None:
        results = {
            key: (Portfolio(multiple, starting_cash), [], []) for key, _, _, multiple in regimes
        }
    else:
        has_slices = any(scenario.mode == "legacy-sliced" for scenario in scenarios.values())
        results = {
            key: (Portfolio(0, scenario.cash or ZERO, track_capital=True), [], [])
            for key, scenario in scenarios.items()
        }
    if choose_sale is None:
        choose_sale = maker_lookup(tape)
    sequence = count()
    queue = []
    cash_waiters = defaultdict(dict)
    cash_events = set()
    openings = iter(sorted(rows, key=lambda row: (row[0].window(delay)[0], row[0].station)))
    upcoming = next(openings, None)
    scanned = 0

    def push(at, priority, tag, payload):
        heappush(queue, (at, priority, next(sequence), tag, payload))

    def stream(watchers, cohort, books, iterator):
        event = next(iterator, None)
        if event:
            at, data = event
            push(at, 0, "market", (watchers, cohort, books, iterator, data))

    def eligible_time(package, at):
        return at + LATENCY <= cutoff and at + LATENCY < package.deadline

    def request_check(key, package, books, at):
        queued = package.queued_check
        if queued is not None and (queued <= at or queued <= package.next_check):
            return
        at = max(at, package.next_check)
        if not completed(package) and eligible_time(package, at):
            package.queued_check = at
            push(at, 3, "check", (key, package, books))

    def wake_waiters(key, at):
        for package_id, (package, books) in tuple(cash_waiters[key].items()):
            if eligible_time(package, at):
                request_check(key, package, books, at)
            else:
                del cash_waiters[key][package_id]

    def packages_for(forecast, market, common_day):
        if scenarios is not None:
            for key, scenario in scenarios.items():
                for package in scenario.packages(forecast, market, delay):
                    yield key, package
            return
        for key, variant, scale, _ in regimes:
            if key[0] != "shared" or common_day:
                yield key, prepare(forecast, market, variant, scale, delay)

    while queue or upcoming:
        if upcoming and (not queue or upcoming[0].window(delay)[0] <= queue[0][0]):
            forecast, market = upcoming
            upcoming = next(openings, None)
            scanned += 1
            if progress and (scanned % 100 == 0 or not upcoming):
                progress(scanned)
            opening, closing = forecast.window(delay)
            if opening >= closing or opening > cutoff:
                continue
            cohort, watchers, books = [], defaultdict(set), Books()
            common_day = shared is not None and (forecast.station, forecast.day) in shared
            for key, package in packages_for(forecast, market, common_day):
                results[key][1].append(package)
                tokens = package.unfilled_tokens()
                if not tokens:
                    package.last_reason = "no_candidate"
                    package.reasons["no_candidate"] += 1
                    continue
                package.watch_index = len(cohort)
                for token in tokens:
                    watchers[token.asset].add(package.watch_index)
                cohort.append((key, package))
                boundaries = {
                    when
                    for token in tokens
                    for when in (token.terms.opened, token.closed, token.settled)
                    if when is not None and opening < when and eligible_time(package, when)
                }
                for when in sorted(boundaries):
                    push(when, 2, "wake", (key, package, books))
            if cohort:
                books.open_packages.update(range(len(cohort)))
                iterator = receipt_batches(tape.events(watchers, opening - AGE, closing), opening)
                if any(package.adaptive is not None for _, package in cohort):
                    books.exchange = ExchangeBooks(
                        tape.events(watchers, opening - AGE, closing, depth_only=True, venue_clock=True),
                        watchers, cohort, books.open_packages,
                    )
                    push(closing, 2, "close_exchange", books.exchange)
                stream(watchers, cohort, books, iterator)
            continue

        at, _, _, tag, payload = heappop(queue)
        if at > cutoff:
            break
        if tag == "close_exchange":
            payload.close()
            continue
        if tag == "arrival":
            key, package, books, intents = payload
            state, _, entries = results[key]
            previously_available = state.cash - state.reserved if state.cash is not None else None
            state.advance(at)
            package.pending = False
            # Release the original order reservation as a unit.
            state.reservations.pop(id(package))
            add_on = package.adding()
            if package.adaptive is not None:
                books.exchange.advance(at)
            for intent in intents:
                asset = intent.token.asset
                if package.adaptive is not None:
                    fill = package.adaptive.execute(intent, books.exchange, at)
                elif add_on:
                    book = books.ask_book(asset, at)
                    fill = (
                        package.slices.execute(intent, book)
                        if book and book.asks and not entry_closed(intent.token, at)
                        else None
                    )
                else:
                    fill = execute(intent, books, at)
                if not fill:
                    reason = "add_on_unfilled" if add_on else "fok_unfilled"
                    package.reasons[reason] += 1
                    package.last_reason = reason
                    continue
                if state.cash is not None:
                    if scenarios is None or scenarios[key].cash is not None:
                        assert state.cash - state.reserved >= sum(fill[2])
                    state.cash -= sum(fill[2])
                if not add_on:
                    package.filled.add(asset)
                    package.used += fill[1][-1][0]
                if package.slices is not None:
                    package.slices.note_fill(asset, fill, add_on=add_on)
                entries.append((at, package, intent, fill))
                cash_times = record(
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
                if package.slices is not None:
                    leg = package.slices.legs[asset]
                    state.fills[-1].update(
                        entry_stage="add_on" if add_on else "base",
                        base_shares=leg.base_shares,
                        base_unit_cost=leg.unit_cost,
                    )
                if scenarios is not None:
                    state.fills[-1]["strategy"] = package.variant.name
                    state.capital()
                if state.cash is not None:
                    for when in cash_times:
                        event_key = (when, key)
                        if event_key not in cash_events:
                            cash_events.add(event_key)
                            push(when, 2, "cash", key)
            if completed(package):
                books.open_packages.remove(package.watch_index)
            if (
                previously_available is not None
                and state.cash - state.reserved > previously_available
            ):
                wake_waiters(key, at)
            continue

        if tag == "cash":
            cash_events.discard((at, payload))
            results[payload][0].advance(at)
            wake_waiters(payload, at)
            continue
        if tag == "wake":
            key, package, books = payload
            request_check(key, package, books, at)
            continue
        if tag == "market":
            watchers, cohort, books, iterator, data = payload
            if not books.open_packages:
                iterator.close()
                if books.exchange is not None:
                    books.exchange.close()
                continue
            stream(watchers, cohort, books, iterator)
            changed = set()
            for book in data:
                if books.update(book):
                    changed.update(watchers[book.asset])
                    if (has_slices or scenarios is not None) and book.depth and books.depth.get(book.asset) is book:
                        for index in watchers[book.asset] & books.open_packages:
                            package = cohort[index][1]
                            if package.slices is not None:
                                package.slices.observe(book)
                            if package.adaptive is not None:
                                package.adaptive.observe(book)
            visiting = (
                range(len(cohort))
                if at == cohort[0][1].opening
                else sorted(changed.intersection(books.open_packages))
            )
            for index in visiting:
                key, package = cohort[index]
                request_check(key, package, books, at)
            continue

        key, package, books = payload
        if package.queued_check != at:
            continue
        package.queued_check = None
        if completed(package) or package.pending:
            continue
        tokens = package.unfilled_tokens()
        if all(books.bid(token.asset, at) == "bid_unknown" for token in tokens):
            if at == package.opening:
                package.reasons["bid_unknown"] += 1
                package.last_reason = "bid_unknown"
            # Wait for evidence instead of restarting the cooldown on a blind check.
            continue
        state = results[key][0]
        state.advance(at)
        constrained = state.cash is not None and (scenarios is None or scenarios[key].cash is not None)
        available = state.cash - state.reserved if constrained else None
        if package.adaptive is not None:
            intents, reason = package.adaptive.plan(package, books, at, available)
        else:
            intents, reason = plan(package, books, at)
        if reason not in ("market_not_open", "no_open_leg"):
            package.next_check = at + RETRY
        if intents:
            reserve = sum(i.reserve for i in intents)
            if constrained and available < reserve:
                reason = "cash_insufficient"
            else:
                if package.variant.kind == "no-edge" and not package.selected:
                    package.selected = (intents[0].token,)
                state.reservations[id(package)] = reserve
                state.capital()
                package.pending = True
                push(at + LATENCY, 1, "arrival", (key, package, books, intents))
        if reason == "cash_insufficient":
            cash_waiters[key][id(package)] = (package, books)
        else:
            cash_waiters[key].pop(id(package), None)
        package.reasons[reason] += 1
        package.last_reason = reason

    for state, _, entries in results.values():
        state.advance(cutoff)
    if scenarios is not None:
        return results
    full = {key[1:]: value for key, value in results.items() if key[0] == "full"}
    if shared is None:
        return full
    return full, {key[1:]: value for key, value in results.items() if key[0] == "shared"}


def completed(package):
    if package.adaptive is not None:
        if package.adaptive.one_shot and package.filled:
            return True
        return bool(package.adaptive.legs) and not package.unfilled_tokens()
    if package.adding():
        return not package.unfilled_tokens()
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
    cash_times = []
    if sale:
        when, qty, price = sale
        remaining -= qty
        proceeds = qty * price
        heappush(
            state.pending_cash, (when, next(sequence), proceeds, proceeds - cost * qty / shares)
        )
        cash_times.append(when)
        weighted_days += cost * qty / shares * D(str((when - at).total_seconds())) / 86400
    settled = token.settled if token.payout is not None else None
    payout = remaining * token.payout if settled and at <= settled <= cutoff else None
    if payout is not None:
        heappush(
            state.pending_cash,
            (settled, next(sequence), payout, payout - cost * remaining / shares),
        )
        if payout > ZERO:
            cash_times.append(settled)
        if state.track_capital:
            heappush(state.pending_costs, (settled, next(sequence), cost))
    if state.track_capital:
        state.open_capital += cost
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
    return cash_times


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
