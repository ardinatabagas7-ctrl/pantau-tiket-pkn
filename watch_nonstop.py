"""Overnight monitor for ALL nonstop flights (Batik Air & NAM Air) PKN -> CGK on Fri & Sat."""

from __future__ import annotations

import argparse
import json
import random
import time
from datetime import datetime

from crawler import BASE_DIR, FlightOption, fetch_date_flights, format_idr, save_snapshot
from notifier import NotifyConfig, broadcast_alert, set_windows_keep_awake

STATE_FILE = BASE_DIR / "nonstop_watch_state.json"


def _load_state() -> dict[str, dict[str, int | str | None]]:
    if not STATE_FILE.exists():
        return {}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_state(state: dict[str, dict[str, int | str | None]]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _flight_key(opt: FlightOption) -> str:
    return f"{opt.date}|{'+'.join(opt.airlines)}|{opt.departure_time}"


def _evaluate_flight_change(
    opt: FlightOption,
    prev_entry: dict[str, int | str | None] | None,
    buy_target: int,
    danger_threshold: int,
) -> tuple[str | None, bool]:
    """Return (event_label, is_urgent) if this flight warrants an alert."""
    price = opt.price_idr
    prev_price = prev_entry.get("last_price") if prev_entry else None

    if price is None:
        if isinstance(prev_price, int):
            return ("KURSI/HARGA HILANG", True)
        return (None, False)

    if price <= buy_target:
        return (f"TARGET TERCAPAI ({format_idr(price)})", True)

    if opt.date == "2026-12-12" and price >= danger_threshold:
        return (f"HARGA SABTU NAIK ({format_idr(price)})", True)

    if prev_entry is not None and prev_price is None:
        return (f"HARGA BARU MUNCUL ({format_idr(price)})", True)

    if isinstance(prev_price, int) and price != prev_price:
        diff = price - prev_price
        tag = "TURUN" if diff < 0 else "NAIK"
        return (f"HARGA {tag} {format_idr(abs(diff))} -> {format_idr(price)}", diff < 0)

    return (None, False)


def run_single_check(
    dates: list[str],
    airlines: list[str] | None,
    buy_target: int,
    danger_threshold: int,
    cfg: NotifyConfig,
    force_notify: bool = False,
) -> tuple[list[FlightOption], dict[str, str]]:
    """Fetch all nonstop options for the given dates and send alerts if triggered."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    all_nonstop: list[FlightOption] = []
    errors: list[str] = []
    for idx, d in enumerate(dates):
        if idx > 0:
            time.sleep(random.uniform(1.5, 3.0))
        try:
            opts = fetch_date_flights(
                date_str=d,
                origin="PKN",
                destination="CGK",
                buy_target=buy_target,
                hurry_threshold=danger_threshold,
                max_stops=0,
                airlines=airlines,
            )
            all_nonstop.extend([o for o in opts if o.stops == 0])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{d}: {exc}")

    if not all_nonstop and errors:
        raise RuntimeError("; ".join(errors))

    save_snapshot(ts, all_nonstop)
    state = _load_state()

    lines: list[str] = []
    events: list[str] = []
    urgent = False

    for opt in sorted(all_nonstop, key=lambda o: (o.date, o.departure_time)):
        key = _flight_key(opt)
        prev_entry = state.get(key)
        event_label, ev_urgent = _evaluate_flight_change(
            opt, prev_entry, buy_target, danger_threshold
        )
        if event_label:
            events.append(f"{opt.date} {'/'.join(opt.airlines)} ({opt.departure_time}): {event_label}")
            urgent = urgent or ev_urgent

        prev_low = prev_entry.get("lowest_seen") if prev_entry else None
        lowest = opt.price_idr
        if isinstance(prev_low, int) and (lowest is None or prev_low < lowest):
            lowest = prev_low

        state[key] = {
            "last_price": opt.price_idr,
            "lowest_seen": lowest,
            "last_check": ts,
        }
        air = "/".join(opt.airlines)
        lines.append(
            f"- {opt.date} | {opt.departure_time}-{opt.arrival_time} | {air}: {format_idr(opt.price_idr)}"
        )

    _save_state(state)

    header = f"Nonstop PKN->CGK ({', '.join(dates)}) @ {ts}"
    print(f"\n=== {header} ===")
    for ln in lines:
        print(" ", ln)
    if events:
        print("  [EVENT]", " ; ".join(events))

    notify_status: dict[str, str] = {}
    if cfg.has_any() and (force_notify or events):
        title = events[0] if events else f"Monitor Nonstop PKN-CGK Aktif ({len(all_nonstop)} jadwal)"
        body = "\n".join(lines)
        if events:
            body = "Pemicu:\n" + "\n".join(f"* {e}" for e in events) + "\n\nSnapshot:\n" + body
        notify_status = broadcast_alert(cfg, title, body, urgent=urgent)
        print("  Status kirim ke HP:", notify_status)

    return all_nonstop, notify_status


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Monitor Nonstop Jumat & Sabtu PKN->CGK + notifikasi HP"
    )
    parser.add_argument("--dates", nargs="+", default=["2026-12-11", "2026-12-12"])
    parser.add_argument(
        "--airlines",
        nargs="+",
        default=None,
        help="Opsional filter kode IATA (mis. ID untuk Batik Air saja). Default: semua nonstop",
    )
    parser.add_argument("--interval", type=int, default=8, help="Interval cek dalam menit")
    parser.add_argument("--buy-target", type=int, default=1_300_000)
    parser.add_argument("--danger-threshold", type=int, default=1_450_000)
    parser.add_argument("--ntfy", default=None, help="Topik ntfy.sh")
    parser.add_argument("--tg-token", default=None, help="Telegram bot token")
    parser.add_argument("--tg-chat-id", default=None, help="Telegram chat ID")
    parser.add_argument("--wa-phone", default=None, help="Nomor WA CallMeBot (628xxx)")
    parser.add_argument("--wa-apikey", default=None, help="API key CallMeBot")
    parser.add_argument("--once", action="store_true", help="Jalankan 1x lalu keluar")
    parser.add_argument("--test-notify", action="store_true", help="Kirim notifikasi tes langsung")
    parser.add_argument("--hourly-ping", action="store_true", help="Kirim laporan rutin tiap ~1 jam")
    parser.add_argument("--no-keep-awake", action="store_true", help="Jangan tahan sleep Windows")
    args = parser.parse_args()

    env_cfg = NotifyConfig.from_env()
    cfg = NotifyConfig(
        ntfy_topic=args.ntfy or env_cfg.ntfy_topic,
        tg_token=args.tg_token or env_cfg.tg_token,
        tg_chat_id=args.tg_chat_id or env_cfg.tg_chat_id,
        wa_phone=args.wa_phone or env_cfg.wa_phone,
        wa_apikey=args.wa_apikey or env_cfg.wa_apikey,
    )

    if not args.once and not args.no_keep_awake:
        if set_windows_keep_awake(True):
            print("[Anti-Sleep] Windows ditahan agar tetap aktif (layar tetap boleh mati).")

    last_ping_ts = time.time()
    first_run = True
    try:
        while True:
            hourly_due = args.hourly_ping and (time.time() - last_ping_ts >= 3600)
            force = args.test_notify or (first_run and not args.once and cfg.has_any()) or hourly_due
            try:
                run_single_check(
                    args.dates,
                    args.airlines,
                    args.buy_target,
                    args.danger_threshold,
                    cfg,
                    force_notify=force,
                )
                if hourly_due:
                    last_ping_ts = time.time()
            except Exception as exc:  # noqa: BLE001
                print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] Error crawl: {exc}")
            first_run = False

            if args.once:
                break

            jitter = random.randint(-30, 30)
            sleep_sec = max(60, args.interval * 60 + jitter)
            print(f"  Menunggu {sleep_sec // 60}m {sleep_sec % 60}s... (Ctrl+C berhenti)")
            time.sleep(sleep_sec)
    finally:
        if not args.once and not args.no_keep_awake:
            set_windows_keep_awake(False)


if __name__ == "__main__":
    main()
