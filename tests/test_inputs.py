import json
from dataclasses import replace
from datetime import date, timedelta

import pytest

from arison_backtest.inputs import (
    SOURCE_BRIDGE,
    forecasts,
    gamma_market,
    probabilities,
    skill_input,
    slug,
)
from arison_backtest.model import STATIONS, D, Forecast, local

DAY = date(2026, 8, 16)
STATION = "RCSS"
SEALED_SHA256 = "a" * 64


def export(tmp_path, body):
    path = tmp_path / "weather.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def forecast_record(*, status="research"):
    cutoff = local(STATION, DAY, 8).isoformat()
    return {
        "status": status,
        "station": STATION,
        "local_date": DAY.isoformat(),
        "cutoff_at": cutoff,
        "cutoff": 8,
        "issued_at": cutoff,
        "released_at": cutoff,
        "available_at": cutoff,
        "synthetic": False,
        "point": {"unit": "C"},
        "target": {"source": "wunderground", "unit": "C", "contract_sha256": "native"},
        "buckets": [
            {"lower": None, "upper": 21, "upper_inclusive": True, "ordinal": 0, "probability": 0.4},
            {"lower": 22, "upper": None, "lower_inclusive": True, "ordinal": 1, "probability": 0.6},
        ],
    }


def cdf_record(source="weather_underground", unit="C"):
    return {
        "station": STATION,
        "day": DAY.isoformat(),
        "stage": "08",
        "available_at": local(STATION, DAY, 8).isoformat(),
        "timezone": STATIONS[STATION],
        "unit": unit,
        "source": source,
        "provenance": {
            "availability_basis": "assumed_issue",
            "training_origin": local(STATION, DAY - timedelta(days=1), 0).isoformat(),
            "training_through": (DAY - timedelta(days=1)).isoformat(),
            "model_sha256": SEALED_SHA256,
        },
        "cdf_lower": -2,
        "cdf_values": [0, 0.1, 0.8, 1],
    }


def cdf_actual(*, source="wunderground", unit="C", **overrides):
    return {
        "station": STATION,
        "day": DAY.isoformat(),
        "source": source,
        "unit": unit,
        "value": -1,
        "is_proxy": False,
        "available_at": local(STATION, DAY + timedelta(days=1), 0).isoformat(),
        "availability_basis": "sealed_snapshot_reconstructed_availability",
        "sha256": SEALED_SHA256,
        **overrides,
    }


def test_native_envelope_cannot_bypass_reconstructed_training_gate(tmp_path):
    row = forecast_record()
    for kind in ("forecast", "research_forecast"):
        path = export(tmp_path, [{"kind": kind, "record": row}])
        selected, rejected, _ = forecasts([path])
        assert not selected
        assert rejected == {(STATION, DAY): "invalid_forecast_lineage"}
    row.update(model_training_through=(DAY - timedelta(days=1)).isoformat(), model_sha256="known")
    selected, rejected, _ = forecasts(
        [export(tmp_path, [{"kind": "research_forecast", "record": row}])]
    )
    assert not rejected
    assert selected[STATION, DAY].evidence == "reconstructed"


def test_taipei_rule_admits_native_weather_underground_alias():
    forecast = Forecast.parse(forecast_record())
    description = (
        "The temperature recorded in degrees Celsius on 16 Aug '26. "
        "https://www.wunderground.com/history/daily/tw/taipei/RCSS"
    )
    event = {
        "slug": slug(STATION, DAY),
        "markets": [
            {
                "conditionId": str(index),
                "description": description,
                "groupItemTitle": title,
                "outcomes": ["Yes", "No"],
                "clobTokenIds": [str(index * 2), str(index * 2 + 1)],
                "createdAt": local(STATION, DAY - timedelta(days=1), 0).isoformat(),
                "feesEnabled": False,
                "orderMinSize": 5,
                "orderPriceMinTickSize": 0.01,
            }
            for index, title in enumerate(("21°C or below", "22°C or higher"), start=1)
        ],
    }
    market, _ = gamma_market(forecast, event, {}, {}, {})
    assert market.contract == forecast.contract
    assert set(market.brackets) == {b.bounds for b in forecast.ranked}
    with pytest.raises(ValueError, match="Legacy source"):
        gamma_market(replace(forecast, source="noaa"), event, {}, {}, {})


@pytest.mark.parametrize(
    ("unit", "expected"), [("C", ((-1, -1), D(".7"))), ("F", ((-2, -1), D(".8")))]
)
def test_cdf_trading_and_skill_use_strict_edges_and_native_bins(tmp_path, unit, expected):
    path = export(
        tmp_path, {"forecasts": [cdf_record(unit=unit)], "actuals": [cdf_actual(unit=unit)]}
    )
    selected, _, actuals = forecasts([path])
    forecast = selected[STATION, DAY]
    venue = probabilities(forecast, [(None, -2), (-1, -1), (0, None)])
    assert [(b.bounds, b.probability) for b in venue] == [
        ((-1, -1), D(".7")),
        ((0, None), D(".2")),
        ((None, -2), D(".1")),
    ]
    scored, actual, basis = skill_input(forecast, actuals)
    assert (scored.ranked[0].bounds, scored.ranked[0].probability) == expected
    assert sum(item.probability for item in scored.ranked) == 1
    assert actual == -1
    assert basis == "arison_actual_cdf_fixed_bins"


def test_cdf_actual_requires_native_unit_and_nonproxy_evidence(tmp_path):
    bad_rows = [
        cdf_actual(is_proxy=True),
        cdf_actual(sha256="bad"),
        cdf_actual(availability_basis="unsupported"),
        cdf_actual(value="-0.5"),
        cdf_actual(available_at=local(STATION, DAY, 8).isoformat()),
        cdf_actual(source="noaa"),
        cdf_actual(unit="F"),
    ]
    selected, _, actuals = forecasts(
        [export(tmp_path, {"forecasts": [cdf_record()], "actuals": bad_rows})]
    )
    assert skill_input(selected[STATION, DAY], actuals) is None


def test_cdf_extension_requires_recorded_snapshot_for_approved_source_bridge(tmp_path):
    target = {
        "source": "awc",
        "unit": "C",
        "timezone": STATIONS[STATION],
        "contract_sha256": "awc-contract",
    }
    body = {
        "forecasts": [cdf_record(source="noaa")],
        "actuals": [
            cdf_actual(source="noaa", original_target=target, source_snapshot_sha256=SEALED_SHA256)
        ],
        "extension": {"source_bridge": SOURCE_BRIDGE, "owner_snapshot_sha256": SEALED_SHA256},
    }
    selected, _, actuals = forecasts([export(tmp_path, body)])
    assert skill_input(selected[STATION, DAY], actuals) is not None
    assert (STATION, DAY, "awc", "C", "awc-contract") in actuals
    assert skill_input(replace(selected[STATION, DAY], contract="other"), actuals) is None
    body["extension"]["owner_snapshot_sha256"] = "b" * 64
    selected, _, actuals = forecasts([export(tmp_path, body)])
    assert skill_input(selected[STATION, DAY], actuals) is None
