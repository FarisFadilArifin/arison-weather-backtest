"""Export frozen pre-2026 ML08 forecasts from the private weather research checkout."""

import hashlib
import json
from argparse import ArgumentParser
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from arison_weather.ml.contracts import ErrorRecord, digest
from arison_weather.ml.offline_probability import predictions
from arison_weather.ml.settlement import definition, outcome_edge, validate_binding

STATIONS = {
    "RJTT": "conditional:all",
    "RKSI": "conditional:all",
    "RKPK": "simple:24m",
    "ZSPD": "conditional:24m",
    "RCSS": "conditional:all",
}


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def export(root, station, selected):
    root = root / ("taipei" if station == "RCSS" else "fleet") / "models" / f"{station}-08"
    evaluation = root / "evaluation" / "2026-10-08"
    files = read(evaluation / "manifest.json")["files"]
    for name in ("probabilities.json", "fixed-errors.json", "fixed/model.ubj"):
        if sha(evaluation / name) != files[name]:
            raise ValueError(f"{station} evaluation digest differs for {name}")
    recorded = {
        row["day"]: row
        for row in read(evaluation / "probabilities.json")
        if row["experiment"] == "fixed" and row["preselected"]
    }
    calibration = read(root / "calibration" / f"{selected.replace(':', '-')}.json")
    calibration_hash = digest(calibration)
    if calibration["before"] != "2026-01-01" or any(
        row["candidate"] != selected or row["calibration_hash"] != calibration_hash
        for row in recorded.values()
    ):
        raise ValueError(f"{station} probability selection differs from the frozen artifact")
    records = [ErrorRecord(**row) for row in read(evaluation / "fixed-errors.json")]
    if len({r.sample.day for r in records}) != len(records) or len(records) != len(recorded):
        raise ValueError(f"{station} ledger and evaluation dates differ")
    for record in records:
        row = record.sample
        recorded_day = recorded[row.day]
        if (
            row.station != station
            or row.cutoff != 8
            or record.experiment != "fixed-2026"
            or record.training_through >= "2026-01-01"
            or record.training_through != recorded_day["model_origin"]
            or record.prediction_c != recorded_day["point_c"]
            or record.model_hash != files["fixed/model.ubj"]
            or record.point_target_sha256 != calibration["point_target_sha256"]
        ):
            raise ValueError(f"{station} fixed origin differs on {row.day}")
        validate_binding(row.station, row.target_version, row.target_contract_sha256)
    distributions = predictions(calibration, records)
    for record, distribution in zip(records, distributions, strict=True):
        row = record.sample
        target = definition(station, row.target_version)
        original = dict(target["identity"])
        original["contract_sha256"] = row.target_contract_sha256
        original["rounding"] = rounding = target["outcome_rounding"]
        available = datetime.fromisoformat(row.cutoff_at) + timedelta(minutes=3)
        first, last = -150, 220
        cdf = [distribution.cdf(outcome_edge(edge, rounding)) for edge in range(first, last + 1)]
        if cdf[0] > 1e-10 or 1 - cdf[-1] > 1e-10:
            raise ValueError(f"{station} forecast tail outside export range on {row.day}")
        yield {
            "station": station,
            "day": row.day,
            "stage": "08",
            "available_at": available.isoformat(),
            "source": original["source"],
            "unit": original["unit"],
            "timezone": original["timezone"],
            "cdf_lower": first,
            "cdf_values": cdf,
            "provenance": {
                "original_target": original,
                "availability_basis": "assumed_issue",
                "training_through": record.training_through,
                "training_origin": datetime.combine(
                    datetime.fromisoformat(calibration["before"]).date(),
                    time(0),
                    tzinfo=ZoneInfo(original["timezone"]),
                ).isoformat(),
                "model_sha256": record.model_hash,
                "calibration_sha256": calibration_hash,
            },
        }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    rows = []
    for station, selected in STATIONS.items():
        forecasts = list(export(options.artifacts, station, selected))
        rows.extend(forecasts)
        print(f"{station}  {len(forecasts)} fixed-origin forecasts", flush=True)
    options.output.write_text(json.dumps({"predictions": rows}, separators=(",", ":")))


if __name__ == "__main__":
    main()
