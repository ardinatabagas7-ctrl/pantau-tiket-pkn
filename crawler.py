"""Open-source Google Flights crawler and price-band evaluator for PKN -> CGK."""

from __future__ import annotations

import argparse
import csv
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fast_flights import FlightQuery, Passengers, create_query, fetch_flights_html
from selectolax.lexbor import LexborHTMLParser

BASE_DIR = Path(__file__).resolve().parent
HISTORY_CSV = BASE_DIR / "history.csv"
SNAPSHOTS_JSONL = BASE_DIR / "snapshots.jsonl"
LATEST_JSON = BASE_DIR / "latest_report.json"

DEFAULT_BUY_TARGET = 1_250_000
DEFAULT_HURRY_THRESHOLD = 1_450_000


@dataclass
class FlightOption:
    """Normalized flight search result."""

    date: str
    bucket: str
    airlines: list[str]
    stops: int
    departure_time: str
    arrival_time: str
    duration_minutes: int | None
    price_idr: int | None
    zone: str


def _fmt_time(pair: list[int | None] | None) -> str:
    padded = [*(pair or []), None, None]
    hour = padded[0] or 0
    minute = padded[1] or 0
    return f"{hour:02d}:{minute:02d}"


def classify_price(
    price_idr: int | None,
    stops: int,
    buy_target: int = DEFAULT_BUY_TARGET,
    hurry_threshold: int = DEFAULT_HURRY_THRESHOLD,
) -> str:
    """Classify a flight price into an actionable execution zone."""
    if price_idr is None:
        return "NO_PRICE"
    if stops > 0:
        return "TRANSIT_BACKUP" if price_idr <= 1_900_000 else "TRANSIT_EXPENSIVE"
    if price_idr <= buy_target:
        return "GREEN_BUY_NOW"
    if price_idr <= hurry_threshold:
        return "YELLOW_TARGET_PROMO"
    return "RED_BUY_OR_SWITCH"


def _extract_bucket(
    bucket: Any,
    bucket_name: str,
    date_str: str,
    buy_target: int,
    hurry_threshold: int,
) -> list[FlightOption]:
    """Safely extract flights from a Google Flights payload bucket."""
    if not isinstance(bucket, list):
        return []

    results: list[FlightOption] = []
    for entry in bucket:
        try:
            flight = entry[0]
            price_block = entry[1]
            price_idr = (
                int(price_block[0][1])
                if price_block and len(price_block) > 0 and len(price_block[0]) > 1 and price_block[0][1] is not None
                else None
            )
            airlines = list(flight[1] or [])
            legs = flight[2] or []
            if not legs:
                continue
            stops = max(0, len(legs) - 1)
            dep_time = _fmt_time(legs[0][8])
            arr_time = _fmt_time(legs[-1][10])
            duration = flight[9] if len(flight) > 9 and isinstance(flight[9], int) else None
            zone = classify_price(price_idr, stops, buy_target, hurry_threshold)
            results.append(
                FlightOption(
                    date=date_str,
                    bucket=bucket_name,
                    airlines=airlines,
                    stops=stops,
                    departure_time=dep_time,
                    arrival_time=arr_time,
                    duration_minutes=duration,
                    price_idr=price_idr,
                    zone=zone,
                )
            )
        except (IndexError, TypeError, ValueError):
            continue
    return results


def fetch_date_flights(
    date_str: str,
    origin: str = "PKN",
    destination: str = "CGK",
    buy_target: int = DEFAULT_BUY_TARGET,
    hurry_threshold: int = DEFAULT_HURRY_THRESHOLD,
    max_stops: int | None = None,
    airlines: list[str] | None = None,
) -> list[FlightOption]:
    """Fetch and parse live flight options from Google Flights for one date."""
    query = create_query(
        flights=[
            FlightQuery(
                date=date_str,
                from_airport=origin,
                to_airport=destination,
                max_stops=max_stops,
                airlines=airlines,
            )
        ],
        seat="economy",
        trip="one-way",
        passengers=Passengers(adults=1),
        currency="IDR",
        language="id",
    )
    html = ""
    script = None
    for attempt in range(2):
        html = fetch_flights_html(query)
        parser = LexborHTMLParser(html)
        script = parser.css_first(r"script.ds\:1")
        if script is not None:
            break
        if attempt == 0:
            time.sleep(2.0)
    if script is None:
        raise RuntimeError(f"Google Flights payload not found for {date_str}")

    raw_data = script.text().split("data:", 1)[1].rsplit(",", 1)[0]
    if raw_data.endswith("errorHasStatus: true"):
        raise RuntimeError(f"Google Flights returned error payload for {date_str}")

    payload = json.loads(raw_data)
    options: list[FlightOption] = []
    for idx, label in ((2, "Terbaik"), (3, "Lainnya")):
        if len(payload) > idx and isinstance(payload[idx], list) and payload[idx]:
            options.extend(
                _extract_bucket(payload[idx][0], label, date_str, buy_target, hurry_threshold)
            )
    return options


def save_snapshot(timestamp: str, all_options: list[FlightOption]) -> None:
    """Persist crawl results to CSV, JSONL, and latest JSON report."""
    csv_exists = HISTORY_CSV.exists()
    with HISTORY_CSV.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        if not csv_exists:
            writer.writerow(
                ["timestamp", "date", "bucket", "airlines", "stops", "dep", "arr", "price_idr", "zone"]
            )
        for opt in all_options:
            writer.writerow(
                [
                    timestamp,
                    opt.date,
                    opt.bucket,
                    " + ".join(opt.airlines),
                    opt.stops,
                    opt.departure_time,
                    opt.arrival_time,
                    opt.price_idr if opt.price_idr is not None else "",
                    opt.zone,
                ]
            )

    record = {"timestamp": timestamp, "flights": [asdict(opt) for opt in all_options]}
    with SNAPSHOTS_JSONL.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    LATEST_JSON.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")


def format_idr(amount: int | None) -> str:
    """Format integer IDR nicely."""
    return f"Rp {amount:,.0f}".replace(",", ".") if amount is not None else "N/A"


def print_report(timestamp: str, all_options: list[FlightOption]) -> None:
    """Print concise terminal report sorted by date and price."""
    print(f"\n=== CRAWL PKN -> CGK @ {timestamp} ===")
    dates = sorted({opt.date for opt in all_options})
    for d in dates:
        print(f"\nTanggal: {d}")
        day_opts = sorted(
            [o for o in all_options if o.date == d],
            key=lambda x: (x.stops, x.price_idr if x.price_idr is not None else 99_999_999),
        )
        for opt in day_opts:
            air = " + ".join(opt.airlines)
            stop_txt = "Nonstop" if opt.stops == 0 else f"{opt.stops} transit"
            print(
                f"  [{opt.zone:<19}] {opt.departure_time}-{opt.arrival_time} | "
                f"{stop_txt:<9} | {air:<22} | {format_idr(opt.price_idr)}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Open-source PKN->CGK Google Flights crawler")
    parser.add_argument("--dates", nargs="+", default=["2026-12-11", "2026-12-12"])
    parser.add_argument("--origin", default="PKN")
    parser.add_argument("--dest", default="CGK")
    parser.add_argument("--buy-target", type=int, default=DEFAULT_BUY_TARGET)
    parser.add_argument("--hurry-threshold", type=int, default=DEFAULT_HURRY_THRESHOLD)
    args = parser.parse_args()

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    collected: list[FlightOption] = []
    for d in args.dates:
        collected.extend(
            fetch_date_flights(d, args.origin, args.dest, args.buy_target, args.hurry_threshold)
        )

    save_snapshot(timestamp, collected)
    print_report(timestamp, collected)


if __name__ == "__main__":
    main()
