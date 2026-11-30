"""Decimal sizing and forecast eligibility adapted from the Arison bot replay."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

D = Decimal
ZERO = D(0)
ONE = D(1)
LOT = D(".01")
FEE_QUANTUM = D(".00001")
FILL_QUANTUM = D(".000001")
AGE = timedelta(seconds=2)
LATENCY = AGE
RETRY = timedelta(seconds=5)
DELAYS = (0, 15, 30, 45, 60)
START, END = date(2026, 1, 1), date(2026, 11, 24)
STATIONS = dict(
    item.split("=")
    for item in """
CYYZ=America/Toronto EDDM=Europe/Berlin EGLC=Europe/London EHAM=Europe/Amsterdam
KATL=America/New_York KAUS=America/Chicago KDAL=America/Chicago KHOU=America/Chicago
KLAX=America/Los_Angeles KLGA=America/New_York KMIA=America/New_York KORD=America/Chicago
KSEA=America/Los_Angeles KSFO=America/Los_Angeles LEMD=Europe/Madrid LFPB=Europe/Paris
LIMC=Europe/Rome MMMX=America/Mexico_City RCSS=Asia/Taipei RJTT=Asia/Tokyo
RKPK=Asia/Seoul RKSI=Asia/Seoul WMKK=Asia/Kuala_Lumpur WSSS=Asia/Singapore
ZBAA=Asia/Shanghai ZGGG=Asia/Shanghai ZGSZ=Asia/Shanghai ZSPD=Asia/Shanghai ZUUU=Asia/Shanghai
""".split()
)


def number(value):
    result = D(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite value")
    return result


def instant(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Timestamp must have an offset")
    return result.astimezone(UTC)


def local(station, day, hour):
    return datetime.combine(day, time(hour), ZoneInfo(STATIONS[station])).astimezone(UTC)


def days(first, last):
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


@dataclass(frozen=True)
class Variant:
    name: str
    kind: str
    cap: D | None = None
    threshold: D | None = None
    sliced: bool = False


VARIANTS = (
    *(Variant(f"yes1-{cap}", "yes1", D(cap) / 100) for cap in (50, 60, 70)),
    Variant("yes1-uncapped", "yes1"),
    *(Variant(f"yes2-{cap}", "yes2", D(cap) / 100) for cap in (70, 80, 90)),
    *(
        Variant(f"{kind}-{p}", kind, threshold=D(p) / 100)
        for kind in ("no-lowest", "no-edge")
        for p in (10, 15, 20)
    ),
)


@dataclass(frozen=True)
class Bracket:
    bounds: tuple[int | None, int | None]
    probability: D
    ordinal: int

    @classmethod
    def parse(cls, row):
        def edge(name, lower):
            raw = row[name]
            if raw is None:
                return None
            value = number(raw)
            rounded = value.to_integral_value(rounding=ROUND_CEILING if lower else ROUND_FLOOR)
            if rounded == value and not row[f"{name}_inclusive"]:
                rounded += 1 if lower else -1
            return int(rounded)

        return cls(
            (edge("lower", True), edge("upper", False)),
            number(row["probability"]),
            int(row["ordinal"]),
        )


@dataclass(frozen=True)
class Forecast:
    station: str
    day: date
    received: datetime
    contract: str
    source: str
    unit: str
    evidence: str
    ranked: tuple[Bracket, ...]
    cdf: tuple[int, tuple[D, ...]] | None = None

    @classmethod
    def parse(cls, row, seen=None):
        research = row["status"] == "research"
        if (
            row.get("synthetic") is not False
            or row.get("supersedes_id")
            or row["cutoff"] != 8
            or row["status"] not in ("published", "research")
        ):
            raise ValueError("Expected original ML08 or validated historical ML08 export")
        station = row["station"]
        day = date.fromisoformat(row["local_date"])
        cutoff = local(station, day, 8)
        issued, released, available = map(
            instant, (row["issued_at"], row["released_at"], row["available_at"])
        )
        target = row["target"]
        if (
            instant(row["cutoff_at"]) != cutoff
            or not cutoff <= issued <= released <= available
            or row["point"]["unit"] != target["unit"]
        ):
            raise ValueError("Invalid forecast clock or unit")
        buckets = tuple(
            sorted(map(Bracket.parse, row["buckets"]), key=lambda b: (-b.probability, b.ordinal))
        )
        bounds = sorted((b.bounds for b in buckets), key=lambda b: (b[0] is not None, b[0]))
        if (
            len(buckets) < 2
            or bounds[0][0] is not None
            or bounds[-1][1] is not None
            or any(lo is not None and hi is not None and lo > hi for lo, hi in bounds)
            or any(a[1] is None or b[0] != a[1] + 1 for a, b in zip(bounds, bounds[1:]))
            or len({b.ordinal for b in buckets}) != len(buckets)
            or any(not ZERO <= b.probability <= ONE for b in buckets)
            or abs(sum(b.probability for b in buckets) - ONE) > D(".000001")
        ):
            raise ValueError("Invalid forecast distribution")
        received = max(available, instant(seen) if seen else available)
        if research:
            received = max(received, cutoff + timedelta(minutes=3))
        return cls(
            station,
            day,
            received,
            target["contract_sha256"],
            target["source"],
            target["unit"],
            "reconstructed" if research else "issued",
            buckets,
        )

    @property
    def deadline(self):
        return local(self.station, self.day, 9)

    def window(self, delay):
        if delay == 0:
            return self.received, self.deadline
        opening = local(self.station, self.day, 8) + timedelta(minutes=delay)
        return max(self.received, opening), opening + timedelta(minutes=57)


@dataclass(frozen=True)
class Terms:
    tick: D
    minimum: D
    fee_rate: D | None
    opened: datetime


@dataclass(frozen=True)
class Token:
    asset: str
    terms: Terms
    payout: D | None
    settled: datetime | None
    closed: datetime | None = None


@dataclass(frozen=True)
class MarketBracket:
    bounds: tuple[int | None, int | None]
    yes: Token
    no: Token | None


@dataclass
class Market:
    station: str
    day: date
    contract: str
    brackets: dict[tuple, MarketBracket]


@dataclass(frozen=True)
class Book:
    asset: str
    received: datetime
    venue: datetime
    bids: tuple[tuple[D, D], ...] | None
    asks: tuple[tuple[D, D], ...] | None
    depth: bool

    def fresh(self, at):
        return self.venue <= self.received <= at and at - self.venue <= AGE


@dataclass(frozen=True)
class Intent:
    token: Token
    shares: D
    price: D
    budget: D
    reserve: D
    quoted_cost: D


def walk(levels, *, shares=None, budget=None, limit=ONE):
    """Return executable levels for a share target or collateral budget."""
    remaining = budget if shares is None else shares
    fills = []
    for price, size in levels:
        if price > limit:
            break
        qty = min(size, remaining if shares is not None else remaining / price)
        if qty <= ZERO:
            continue
        fills.append((price, qty))
        remains = qty if shares is not None else qty * price
        # Decimal division of a budget can round the last level by a tiny amount.
        if abs(remaining - remains) < D("1e-20"):
            return fills
        remaining -= remains
    return None


def costs(levels, rate):
    notional = sum((p * q for p, q in levels), ZERO)
    fees = sum(
        ((q * rate * p * (ONE - p)).quantize(FEE_QUANTUM, ROUND_HALF_UP) for p, q in levels), ZERO
    )
    return notional, fees


def order(token, book, scale):
    terms = token.terms
    if terms.fee_rate is None or not book.asks:
        return None
    baseline = walk(book.asks, budget=ONE)
    if not baseline:
        return None
    floor = terms.minimum.quantize(LOT, ROUND_CEILING)
    shares = max(floor, sum(q for _, q in baseline).quantize(LOT, ROUND_CEILING))
    shares = (shares * scale).quantize(LOT, ROUND_CEILING)
    # The venue's FOK buy specifies a collateral budget. At 1× the existing
    # planner quotes the minimum lot and tops that budget up to at least $1.
    levels = walk(book.asks, shares=shares)
    if not levels:
        return None
    price = levels[-1][0]
    if price % terms.tick:
        return None
    budget_levels = walk(book.asks, shares=floor, limit=price) if scale == 1 else levels
    budget = max(D(scale), costs(budget_levels, ZERO)[0]).quantize(LOT, ROUND_CEILING)
    if budget < floor * price:
        return None
    fill = walk(book.asks, budget=budget, limit=price)
    if not fill:
        return None
    cost = sum(costs(fill, terms.fee_rate), ZERO)
    reserve = budget * (ONE + terms.fee_rate) + (len(book.asks) + 1) * FEE_QUANTUM
    return Intent(token, shares, price, budget, reserve, cost)
