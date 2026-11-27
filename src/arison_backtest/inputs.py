"""Load reviewed Arison forecast exports and match Polymarket market rules."""

import hashlib
import json
import re
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .model import (
    ONE,
    STATIONS,
    ZERO,
    Bracket,
    D,
    Forecast,
    Market,
    MarketBracket,
    Terms,
    Token,
    instant,
    local,
    number,
)

MONTHS = (
    "january february march april may june july august september october november december".split()
)
SERIES = dict(
    item.split("=")
    for item in """
CYYZ=toronto EDDM=munich EGLC=london EHAM=amsterdam KATL=atlanta KAUS=austin
KDAL=dallas KHOU=houston KLAX=los-angeles KLGA=nyc KMIA=miami KORD=chicago KSEA=seattle
KSFO=san-francisco LEMD=madrid LFPB=paris LIMC=milan MMMX=mexico-city RCSS=taipei RJTT=tokyo
RKPK=busan RKSI=seoul WMKK=kuala-lumpur WSSS=singapore ZBAA=beijing ZGGG=guangzhou
ZGSZ=shenzhen ZSPD=shanghai ZUUU=chengdu
""".split()
)
LABEL = re.compile(
    r"(-?\d+)(?:\s*[-–]\s*(-?\d+))?\s*°?\s*([CF])(?:\s+or\s+(below|lower|higher|above))?",
    re.I,
)
AWC_URL = re.compile(r"https://aviationweather\.gov/api/data/metar\?\S+")
RULE_DATE = re.compile(r"\bon (\d{1,2} [A-Z][a-z]{2} '\d{2})\.")
SOURCE_BRIDGE = "NOAA/AWC METAR equivalence explicitly accepted by owner; WU not bridged"
SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def read(path):
    return json.loads(Path(path).read_bytes(), parse_float=D)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def slug(station, day):
    return (
        f"highest-temperature-in-{SERIES[station]}-on-{MONTHS[day.month - 1]}-{day.day}-{day.year}"
    )


def forecasts(paths):
    selected, rejected, actuals = {}, {}, {}
    for path in paths:
        source = read(path)
        if isinstance(source, dict):
            for row in source["forecasts"]:
                if row["stage"] != "08" or row["station"] not in STATIONS:
                    continue
                key = row["station"], date.fromisoformat(row["day"])
                try:
                    forecast = cdf_forecast(row, key)
                    keep_forecast(selected, forecast)
                except (ValueError, KeyError, TypeError, ArithmeticError):
                    rejected[key] = "invalid_forecast_lineage"
            for row in source.get("actuals", ()):
                if row.get("station") in STATIONS:
                    try:
                        load_cdf_actual(actuals, row, source.get("extension") or {})
                    except (ValueError, KeyError, TypeError, ArithmeticError):
                        continue
            continue
        for item in source:
            row = item["record"]
            if row.get("station") not in STATIONS:
                continue
            key = row["station"], date.fromisoformat(row["local_date"])
            if item["kind"] in ("actual", "research_actual"):
                try:
                    expected = "research" if item["kind"] == "research_actual" else "finalized"
                    if row.get("synthetic") is False and row.get("status") == expected:
                        point, target = row["point"], row["target"]
                        if point["unit"] != target["unit"]:
                            raise ValueError("Actual target unit mismatch")
                        keep_actual(
                            actuals,
                            key,
                            target["source"],
                            point["unit"],
                            target["contract_sha256"],
                            row["finalized_at"],
                            point["value"],
                        )
                except (ValueError, KeyError, TypeError, ArithmeticError):
                    pass
                continue
            if (
                item["kind"] not in ("forecast", "research_forecast")
                or row.get("cutoff") != 8
                or row.get("supersedes_id")
            ):
                continue
            try:
                research = item["kind"] == "research_forecast"
                if row.get("status") != ("research" if research else "published"):
                    raise ValueError("Forecast envelope and record status disagree")
                if research and not prior_training(
                    row.get("model_training_through"), key[1], row.get("model_sha256")
                ):
                    raise ValueError("Unverified training cutoff")
                keep_forecast(selected, Forecast.parse(row, item.get("seen")))
            except (ValueError, KeyError, TypeError, ArithmeticError):
                rejected[key] = "invalid_forecast_lineage"
    return selected, rejected, actuals


def prior_training(raw, day, model):
    return bool(raw and model and date.fromisoformat(raw[:10]) < day)


def keep_forecast(selected, forecast):
    key = forecast.station, forecast.day
    previous = selected.get(key)
    if previous is None or forecast_key(forecast) < forecast_key(previous):
        selected[key] = forecast


def forecast_key(forecast):
    return (forecast.evidence != "issued", not bool(forecast.ranked), forecast.received)


def normalized_source(source):
    if not isinstance(source, str):
        raise ValueError("Invalid source name")
    source = source.casefold()
    return "weather_underground" if source == "wunderground" else source


def keep_actual(actuals, identity, source, unit, contract, available, value):
    station, day = identity
    source, available, value = normalized_source(source), instant(available), number(value)
    if (
        not source
        or unit not in ("C", "F")
        or not isinstance(contract, str)
        or value != value.to_integral_value()
        or available < local(station, day + timedelta(days=1), 0)
    ):
        raise ValueError("Invalid provenance or native integer actual")
    key = (*identity, source, unit, contract)
    previous = actuals.get(key)
    if previous is None or previous[0] < available:
        actuals[key] = (available, value)


def load_cdf_actual(actuals, row, extension):
    if row.get("is_proxy") is not False or not SHA256.fullmatch(row.get("sha256") or ""):
        return
    identity = row["station"], date.fromisoformat(row["day"])
    source, unit = normalized_source(row["source"]), row["unit"]
    target = row.get("original_target")
    if target is None:
        if row.get("availability_basis") == "sealed_snapshot_reconstructed_availability":
            keep_actual(actuals, identity, source, unit, "", row["available_at"], row["value"])
        return
    # Issued snapshot actuals keep the original contract even when the seal
    # additionally permits an observation-family comparison for research CDFs.
    original_source = normalized_source(target["source"])
    contract = target.get("contract_sha256") or ""
    snapshot = row.get("source_snapshot_sha256") or ""
    if (
        target["timezone"] != STATIONS[identity[0]]
        or target["unit"] != unit
        or not contract
        or not SHA256.fullmatch(snapshot)
        or snapshot != extension.get("owner_snapshot_sha256")
    ):
        return
    bridged = {source, original_source} == {"noaa", "awc"} and extension.get(
        "source_bridge"
    ) == SOURCE_BRIDGE
    if source != original_source and not bridged:
        return
    keep_actual(
        actuals, identity, original_source, unit, contract, row["available_at"], row["value"]
    )
    keep_actual(actuals, identity, source, unit, "", row["available_at"], row["value"])


def skill_input(forecast, actuals):
    value = actuals.get(
        (
            forecast.station,
            forecast.day,
            normalized_source(forecast.source),
            forecast.unit,
            forecast.contract,
        )
    )
    if value is None or value[0] <= forecast.received:
        return None
    if not forecast.cdf:
        return forecast, value[1], "arison_actual"
    lower, values = forecast.cdf
    step = 2 if forecast.unit == "F" else 1
    start = lower // step * step
    starts = range(start, lower + len(values), step)
    bounds = [
        (None, start - 1),
        *((k, k + step - 1) for k in starts),
        (starts[-1] + step, None),
    ]
    # The fixed finite bins define the prediction ranks. Include tails in the
    # distribution for scoring when the outcome is beyond the stored support.
    ranked = tuple(sorted(probabilities(forecast, bounds), key=lambda b: None in b.bounds))
    return replace(forecast, ranked=ranked), value[1], "arison_actual_cdf_fixed_bins"


def cdf_forecast(row, key):
    station, day = key
    lineage = row["provenance"]
    basis = lineage.get("availability_basis")
    issued = basis in ("recorded", "recorded_publication")
    if (not issued and basis != "assumed_issue") or not prior_training(
        lineage.get("training_through"), day, lineage.get("model_sha256")
    ):
        raise ValueError("Unverified historical training")
    utc_cutoff = local(station, day, 8)
    if row["timezone"] != STATIONS[station] or row["unit"] not in ("C", "F"):
        raise ValueError("CDF time zone or temperature unit mismatch")
    if instant(lineage["training_origin"]) > utc_cutoff:
        raise ValueError("Training origin comes after input cutoff")
    available = instant(row["available_at"])
    if available < utc_cutoff:
        raise ValueError("Forecast availability precedes its cutoff")
    received = max(
        available,
        utc_cutoff + (timedelta(0) if issued else timedelta(minutes=3)),
    )
    lower = row["cdf_lower"]
    values = tuple(map(number, row["cdf_values"]))
    if (
        type(lower) is not int
        or not 3 <= len(values) <= 4002
        or any(not ZERO <= x <= ONE for x in values)
        or sorted(values) != list(values)
        or values[0] > D("1e-10")
        or ONE - values[-1] > D("1e-10")
    ):
        raise ValueError("Invalid CDF")
    # Preserved integer-temperature CDF. Brackets must come from a reviewed
    # market mapping, since this export has no native bracket distribution.
    target = lineage.get("original_target") or {}
    if target and (target.get("timezone") != row["timezone"] or target.get("unit") != row["unit"]):
        raise ValueError("Original CDF target does not match the native time zone or unit")
    source = target.get("source", row["source"])
    contract = target.get("contract_sha256", "")
    return Forecast(
        station,
        day,
        received,
        contract,
        source,
        row["unit"],
        "issued" if issued else "reconstructed",
        (),
        (lower, values),
    )


def probabilities(forecast, bounds):
    if not forecast.cdf:
        return forecast.ranked
    lower, values = forecast.cdf

    def edge(k):
        if k < lower:
            return ZERO
        offset = k - lower
        return values[offset] if offset < len(values) else ONE

    buckets = [
        Bracket(
            (lo, hi),
            # The sealed CDF stores P(rounded temperature < k) at edge k.
            (ONE if hi is None else edge(hi + 1)) - (ZERO if lo is None else edge(lo)),
            ordinal,
        )
        for ordinal, (lo, hi) in enumerate(sorted(bounds, key=lambda b: (b[0] is not None, b[0])))
    ]
    return tuple(sorted(buckets, key=lambda b: (-b.probability, b.ordinal)))


def parse_range(label, unit):
    match = LABEL.fullmatch(label.strip().replace("−", "-"))
    if not match or match[3].upper() != unit or (match[2] and match[4]):
        raise ValueError("Bracket unit or label mismatch")
    lo = int(match[1])
    if match[4]:
        return (None, lo) if match[4].lower() in ("below", "lower") else (lo, None)
    return (lo, int(match[2]) if match[2] else lo)


def check_partition(brackets):
    bounds = sorted(brackets, key=lambda b: (b[0] is not None, b[0]))
    if (
        not bounds
        or bounds[0][0] is not None
        or bounds[-1][1] is not None
        or any(lo is not None and hi is not None and lo > hi for lo, hi in bounds)
        or any(a[1] is None or b[0] != a[1] + 1 for a, b in zip(bounds, bounds[1:]))
    ):
        raise ValueError("Venue brackets do not partition temperature")


def awc_hash(body, station, day):
    urls = AWC_URL.findall(body)
    match = RULE_DATE.search(body)
    expected = f"{day.day} {MONTHS[day.month - 1][:3].title()} '{day.year % 100:02}"
    if len(urls) != 1 or not match or match[1] != expected:
        raise ValueError("Rule date or source mismatch")
    query = parse_qs(urlsplit(urls[0]).query)
    if query.get("ids") != [station] or query.get("format") != ["raw"]:
        raise ValueError("Rule station mismatch")
    end = instant(query["date"][0])
    start = end - timedelta(hours=int(query["hours"][0]))
    if start > local(station, day, 0) or end < local(station, day + timedelta(days=1), 0):
        raise ValueError("Rule does not cover the local date")
    normalized = " ".join(body.replace(match[1], "{date}", 1).replace(urls[0], "{source}").split())
    return hashlib.sha256(normalized.encode()).hexdigest()


def legacy_noaa(body, forecast):
    # Same native NOAA station and date rule used by the earlier archive replay.
    day = forecast.day
    written = f"{day.day} {MONTHS[day.month - 1][:3].title()} '{day.year % 100:02}"
    sites = re.findall(r"weather\.gov/wrh/timeseries\?site=([a-z]+)", body, re.IGNORECASE)
    return (
        forecast.source.casefold() == "noaa"
        and [code.upper() for code in sites] == [forecast.station]
        and written in body
    )


def legacy_wu(body, forecast):
    day = forecast.day
    written = f"{day.day} {MONTHS[day.month - 1][:3].title()} '{day.year % 100:02}"
    stations = re.findall(
        r"https://www\.wunderground\.com/history/daily/[^\s?#]+/([a-z]{4})(?:[\s./?#]|$)",
        body,
        re.IGNORECASE,
    )
    unit = {"C": "celsius", "F": "fahrenheit"}[forecast.unit]
    return (
        normalized_source(forecast.source) == "weather_underground"
        and {code.upper() for code in stations} == {forecast.station}
        and f"in degrees {unit} on {written}".casefold() in body.casefold()
    )


def gamma_market(forecast, event, templates, reviewed_legacy, official):
    station, day = forecast.station, forecast.day
    event_slug = slug(station, day)
    venue_slug = event.get("slug")
    valid_slug = venue_slug == event_slug or (
        venue_slug == event_slug.rsplit("-", 1)[0]
        and (event.get("eventDate") or event.get("endDate") or "")[:10] == str(day)
    )
    if not valid_slug or event.get("eventDate") not in (None, str(day)):
        raise ValueError("Market identity mismatch")
    resolved = {}
    brackets = {}
    contracts = set()
    for child in event["markets"]:
        body = child["description"]
        condition = child["conditionId"].casefold()
        if forecast.source.casefold() == "awc" and forecast.contract:
            if awc_hash(body, station, day) != templates.get(station):
                raise ValueError("Unreviewed AWC rule template")
            contracts.add(forecast.contract)
        else:
            # A curated legacy mapping is tied to the exact market text,
            # station and local day, plus the forecast's source and contract.
            legacy = reviewed_legacy.get(condition, {})
            pieces = ("station", "day", "source", "contract", "description_sha256")
            expected = (
                station,
                str(day),
                forecast.source,
                forecast.contract,
                hashlib.sha256(body.encode()).hexdigest(),
            )
            if tuple(legacy.get(key) for key in pieces) == expected:
                contracts.add(legacy["contract"])
            elif legacy_noaa(body, forecast):
                contracts.add(forecast.contract or f"noaa:{station}:{forecast.unit}")
            elif legacy_wu(body, forecast):
                contracts.add(forecast.contract or f"weather_underground:{station}:{forecast.unit}")
            else:
                raise ValueError("Legacy source/rule mapping lacks matching review")
        bounds = parse_range(child["groupItemTitle"], forecast.unit)
        outcomes = decode_sequence(child["outcomes"])
        ids = decode_sequence(child["clobTokenIds"])
        if len(ids) != 2 or {v.casefold() for v in outcomes} != {"yes", "no"}:
            raise ValueError("Unverified YES/NO token map")
        indexed = dict(zip(map(str.lower, outcomes), map(str, ids), strict=True))
        if bounds in brackets or len(set(indexed.values())) != 2:
            raise ValueError("Duplicate bracket or token")
        terms = market_terms(child)
        closed = instant(child["closedTime"]) if child.get("closedTime") else None
        evidence = official.get(condition, {})
        verified = evidence.get("payout")
        when = max(
            (
                instant(evidence[k])
                for k in ("resolved_at", "last_updated_at")
                if evidence.get(k) not in (None, "None", "")
            ),
            default=None,
        )
        yes_payout = None
        if verified is not None:
            yes_payout = number(verified)
            if yes_payout in (D(10**18), D(5 * 10**17)):
                yes_payout /= D(10**18)
            if yes_payout not in (ZERO, D(".5"), ONE):
                raise ValueError("Unexpected oracle payout")
            if child.get("closed") and child.get("umaResolutionStatus") == "resolved":
                final = list(map(number, decode_sequence(child["outcomePrices"])))
                if (
                    final[outcomes.index(next(o for o in outcomes if o.lower() == "yes"))]
                    != yes_payout
                ):
                    raise ValueError("Venue and oracle payouts disagree")
            if when is None or when < terms.opened:
                raise ValueError("Oracle timestamp missing or before opening")
        yes = Token(indexed["yes"], terms, yes_payout, when, closed)
        no = Token(
            indexed["no"], terms, None if yes_payout is None else ONE - yes_payout, when, closed
        )
        brackets[bounds] = MarketBracket(bounds, yes, no)
        resolved[condition] = yes
    check_partition(brackets)
    if len({t.asset for b in brackets.values() for t in (b.yes, b.no)}) != len(brackets) * 2:
        raise ValueError("Duplicate asset across brackets")
    if len(contracts) != 1:
        raise ValueError("Multiple settlement contracts")
    return Market(station, day, contracts.pop(), brackets), resolved


def decode_sequence(raw):
    return json.loads(raw) if isinstance(raw, str) else raw


def market_terms(row):
    schedule = row.get("feeSchedule") or {}
    rate = None
    if row.get("feesEnabled") is False:
        rate = ZERO
    if row.get("feesEnabled") is True and schedule.get("exponent") == 1:
        rate = number(schedule["rate"])
    minimum, tick = map(number, (row["orderMinSize"], row["orderPriceMinTickSize"]))
    if not ZERO < tick < ONE or minimum <= ZERO or rate is not None and not ZERO <= rate <= ONE:
        raise ValueError("Invalid market terms")
    opened = max(instant(row[k]) for k in ("createdAt", "acceptingOrdersTimestamp") if row.get(k))
    return Terms(tick, minimum, rate, opened)
