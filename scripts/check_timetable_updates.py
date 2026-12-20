#!/usr/bin/env python3
"""Check official timetable sources and update safe GTFS-backed routes.

This script is designed for GitHub Actions. It downloads known official/public
sources, compares their fingerprints, and updates only routes that can be
reliably derived from GTFS stop times.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unicodedata import normalize

import jr_stop_timetables as jr


DAY_TYPES = ("weekday", "saturday", "holiday")

SOURCES = {
    "chuo_gtfs": {
        "label": "北海道中央バス GTFS",
        "url": "https://ckan.hoda.jp/dataset/24d1dd70-5395-4d6b-b41f-0d83e8eabdb9/resource/dbadfccc-670e-49b9-be77-c3f346ee3160/download/hokkaido_chuo.zip",
        "kind": "gtfs",
    },
    "yutetsu_gtfs": {
        "label": "夕鉄バス GTFS",
        "url": "https://ckan.hoda.jp/dataset/24d1dd70-5395-4d6b-b41f-0d83e8eabdb9/resource/594c9dd3-d356-4445-98e2-c480d49c9d65/download/yutetsu_bus.zip",
        "kind": "gtfs",
    },
}

for key, stop_code in {
    "jhb_n9_pdf": "01229", "jhb_n10_pdf": "012210",
    "jhb_jinja_pdf": "05922", "jhb_atsubetsu_pdf": "08232",
}.items():
    SOURCES[key] = {
        "label": f"JR北海道バス 停留所PDF {stop_code}",
        "url": f"http://www.busdia.com/polpdf//{stop_code}.pdf",
        "kind": "pdf",
    }

ROUTE_RULES = [
    {
        "id": "chuo-shiro38-n13",
        "source": "chuo_gtfs",
        "route_ids": ["R010200233"],
        "origin_stop_ids": ["S010200097300400"],
        "target_stop_ids": ["S010200238900100"],
        "origin_name": "新さっぽろ駅",
        "target_name": "小野幌神社",
        "auto_apply": True,
    },
    {
        "id": "chuo-shiro35-n13",
        "source": "chuo_gtfs",
        "route_ids": ["R010200232"],
        "origin_stop_ids": ["S010200097300400"],
        "target_stop_ids": ["S010200238900100"],
        "origin_name": "新さっぽろ駅",
        "target_name": "小野幌神社",
        "auto_apply": True,
    },
    {
        "id": "yutetsu-ebetsu-n12",
        "source": "yutetsu_gtfs",
        "route_ids": ["R018100002", "R018100006"],
        "origin_stop_ids": ["S018100004200100"],
        "target_stop_ids": ["S018100007800200"],
        "origin_name": "新さっぽろ駅前",
        "target_name": "厚別東4条4丁目",
        "exclude_headsigns": ["文教通西"],
        "auto_apply": False,
    },
    {
        "id": "yutetsu-bunkyodai-n12",
        "source": "yutetsu_gtfs",
        "route_ids": ["R018100002"],
        "origin_stop_ids": ["S018100004200100"],
        "target_stop_ids": ["S018100007800200"],
        "origin_name": "新さっぽろ駅前",
        "target_name": "厚別東4条4丁目",
        "headsigns": ["文教通西"],
        "auto_apply": False,
        "allow_empty": ["saturday", "holiday"],
    },
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timetable", default="data/timetable.json")
    parser.add_argument("--fingerprints", default="data/source-fingerprints.json")
    parser.add_argument("--report", default="reports/timetable-check.md")
    parser.add_argument("--write", action="store_true", help="write updates to timetable/fingerprint files")
    parser.add_argument("--no-report", action="store_true", help="do not write a markdown report")
    parser.add_argument("--verify", action="store_true", help="fail if the timetable differs from the sources")
    args = parser.parse_args()

    timetable_path = Path(args.timetable)
    fingerprint_path = Path(args.fingerprints)
    report_path = Path(args.report)

    timetable = read_json(timetable_path)
    validate_timetable(timetable)
    previous_fingerprints = read_json(fingerprint_path, default={"sources": {}})

    downloads, download_notes = {}, []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {key: pool.submit(download_source, key, source) for key, source in SOURCES.items()}
        for key, job in jobs.items():
            try:
                downloads[key] = job.result()
            except Exception as error:
                download_notes.append(f"- {key}: 取得失敗: {error}")
    current_fingerprints = build_fingerprints(downloads)
    source_changes = diff_fingerprints(previous_fingerprints, current_fingerprints)
    current_fingerprints["sources"] = {**previous_fingerprints.get("sources", {}), **current_fingerprints["sources"]}

    extracted, extraction_notes = check_sources(timetable, downloads)
    extraction_notes = download_notes + extraction_notes
    route_changes = apply_safe_updates(timetable, extracted) if not extraction_notes else []
    if route_changes:
        today = dt.date.today().isoformat()
        timetable.setdefault("metadata", {})["updatedAt"] = today
        timetable["metadata"]["version"] = f"auto-check-{today}"

    should_write_report = bool(source_changes or route_changes or extraction_notes)
    if args.write:
        if route_changes:
            write_json(timetable_path, timetable)
        if source_changes or not fingerprint_path.exists():
            write_json(fingerprint_path, current_fingerprints)
        if should_write_report and not args.no_report:
            write_report(report_path, source_changes, route_changes, extracted, extraction_notes)

    print_summary(source_changes, route_changes, extracted, extraction_notes)
    return int(args.verify and bool(route_changes or extraction_notes))


def check_sources(timetable, downloads):
    routes = {route["id"]: route for route in timetable["routes"]}
    extracted, notes = {}, []
    for rule in ROUTE_RULES:
        route_id = rule["id"]
        if rule["source"] not in downloads:
            continue
        try:
            route = routes[route_id]
            if route["alightingStop"] != rule["target_name"]:
                raise ValueError(f"降車停留所が一致しません: {rule['target_name']}")
            exceptions = route_exceptions(timetable, route_id)
            result = extract_gtfs_route(downloads[rule["source"]]["bytes"], rule, exceptions)
            extracted[route_id] = result
            if not rule["auto_apply"]:
                for day, times in result["timetables"].items():
                    add_diff(notes, route_id, day, route["timetables"][day], times)
                    for time in times:
                        travel = route.get("travelTimeOverrides", {}).get(time, route["travelTimeMinutes"])
                        if travel != result["travelByTime"][day][time]:
                            notes.append(f"- {route_id} {day} {time}: 降車停留所までの所要時間が変わっています。")
            for date, override in exceptions.items():
                expected = result["exceptionTimes"].get(date)
                if expected is not None:
                    add_diff(notes, route_id, date, resolve_exception_times(route, override), expected)
        except Exception as error:
            notes.append(f"- {route_id}: 照合失敗: {error}")

    for route_id in jr.ROUTES:
        if any(key not in downloads for key in jr.ROUTES[route_id][:2]):
            continue
        try:
            trips = jr.extract_route(downloads, route_id)
            today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
            for day, extra, missing in jr.check_route(timetable, route_id, routes[route_id], trips, resolve_exception_times, today):
                notes.append(f"- {route_id} {day}: 降車停留所まで確認できない登録 {extra} / 未登録 {missing}")
        except Exception as error:
            notes.append(f"- {route_id}: 照合失敗: {error}")
    return extracted, notes


def route_exceptions(timetable, route_id):
    return {date: entry["routes"][route_id] for entry in timetable["serviceExceptions"]
            if route_id in entry["routes"] for date in entry["dates"]}


def resolve_exception_times(route, override):
    return override["times"] if "times" in override else route["timetables"][override["dayType"]]


def add_diff(notes, route_id, day, current, verified):
    extra = sorted(set(current) - set(verified))
    missing = sorted(set(verified) - set(current))
    if extra or missing:
        notes.append(f"- {route_id} {day}: 降車停留所まで確認できない登録 {extra} / 未登録 {missing}")


def validate_timetable(timetable):
    route_ids = [route["id"] for route in timetable["routes"]]
    expected = set(jr.ROUTES) | {rule["id"] for rule in ROUTE_RULES}
    if len(set(route_ids)) != len(route_ids) or set(route_ids) != expected:
        raise ValueError("検証ルールと時刻表の対象路線が一致しません")
    for route in timetable["routes"]:
        if set(route["timetables"]) != set(DAY_TYPES):
            raise ValueError(f"曜日種別が一致しません: {route['id']}")
        for times in route["timetables"].values():
            validate_times(times)
    seen = set()
    for entry in timetable["serviceExceptions"]:
        for date in entry["dates"]:
            if dt.date.fromisoformat(date).isoformat() != date:
                raise ValueError(f"日付の形式は YYYY-MM-DD を使用: {date}")
            for route_id, override in entry["routes"].items():
                key = (date, route_id)
                if key in seen or route_id not in expected:
                    raise ValueError(f"特別ダイヤの対象が重複または未定義: {key}")
                if ("times" in override) == ("dayType" in override):
                    raise ValueError(f"特別ダイヤは times または dayType のどちらか一方を指定: {key}")
                if "times" in override:
                    validate_times(override["times"])
                elif override["dayType"] not in DAY_TYPES:
                    raise ValueError(f"通常ダイヤの曜日種別が不明: {key}")
                seen.add(key)


def validate_times(times):
    if not isinstance(times, list) or sorted(set(times)) != times:
        raise ValueError("発車時刻は重複のない昇順のリストにしてください")
    for time in times:
        if dt.time.fromisoformat(time).isoformat(timespec="minutes") != time:
            raise ValueError(f"発車時刻の形式は HH:MM を使用: {time}")


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def download_source(key: str, source: dict) -> dict:
    request = urllib.request.Request(source["url"], headers={"User-Agent": "atsubetsu-bus-timetable-checker/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = response.read()
        headers = dict(response.headers.items())
    return {
        "key": key,
        "source": source,
        "bytes": body,
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
        "headers": headers,
    }


def build_fingerprints(downloads: dict) -> dict:
    sources = {}
    for key, item in downloads.items():
        feed_info = {}
        if item["source"]["kind"] == "gtfs":
            feed_info = read_feed_info(item["bytes"])
        sources[key] = {
            "label": item["source"]["label"],
            "url": item["source"]["url"],
            "sha256": item["sha256"],
            "size": item["size"],
            "lastModified": item["headers"].get("Last-Modified", ""),
            "etag": item["headers"].get("ETag", ""),
            "feedInfo": feed_info,
        }
    return {
        "checkedAt": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        "sources": sources,
    }


def read_feed_info(zip_bytes: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        if "feed_info.txt" not in archive.namelist():
            return {}
        rows = read_csv_from_zip(archive, "feed_info.txt")
    return rows[0] if rows else {}


def diff_fingerprints(previous: dict, current: dict) -> list[dict]:
    changes = []
    previous_sources = previous.get("sources", {}) if previous else {}
    for key, source in current["sources"].items():
        before = previous_sources.get(key, {})
        if before.get("sha256") != source.get("sha256"):
            changes.append({
                "key": key,
                "label": source["label"],
                "old": before.get("sha256", "(none)"),
                "new": source["sha256"],
            })
    return changes


def extract_gtfs_route(zip_bytes: bytes, rule: dict, exceptions=None) -> dict:
    exceptions = exceptions or {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        stops = {row["stop_id"]: row for row in read_csv_from_zip(archive, "stops.txt")}
        trips = read_csv_from_zip(archive, "trips.txt")
        stop_times = read_csv_from_zip(archive, "stop_times.txt")
        calendar = read_csv_from_zip(archive, "calendar.txt")
        calendar_dates = read_csv_from_zip(archive, "calendar_dates.txt")
    feed_info = read_feed_info(zip_bytes)
    start = parse_date(feed_info["feed_start_date"])
    end = parse_date(feed_info["feed_end_date"])
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date()
    if not start <= today <= end:
        raise ValueError(f"現在有効なGTFSではありません: {start}〜{end}")
    for ids, name in (("origin_stop_ids", "origin_name"), ("target_stop_ids", "target_name")):
        for stop_id in rule[ids]:
            if normalize("NFKC", stops.get(stop_id, {}).get("stop_name", "")) != normalize("NFKC", rule[name]):
                raise ValueError(f"停留所IDと名称が一致しません: {stop_id} {rule[name]}")

    stop_times_by_trip = defaultdict(list)
    for row in stop_times:
        stop_times_by_trip[row["trip_id"]].append(row)

    trips_by_route = [
        trip for trip in trips
        if trip["route_id"] in set(rule["route_ids"])
        and ("headsigns" not in rule or trip["trip_headsign"] in rule["headsigns"])
        and trip["trip_headsign"] not in rule.get("exclude_headsigns", [])
    ]

    result = {"timetables": {}, "travelTimeMinutes": None, "representativeDates": {},
              "travelByTime": {}, "exceptionTimes": {}}
    travel_minutes = []
    for day_type in DAY_TYPES:
        representative = regular_service_dates(day_type, today, end, exceptions)
        dates_and_rows = [(date, collect_departures_for_date(
            date, calendar, calendar_dates, trips_by_route, stop_times_by_trip, rule
        )) for date in representative]
        if not dates_and_rows:
            raise ValueError(f"GTFSの有効期間内に通常の{day_type}ダイヤがありません")
        signatures = [tuple(sorted((row["time"], row["travel"]) for row in rows)) for _, rows in dates_and_rows]
        signature = Counter(signatures).most_common(1)[0][0]
        date, rows = dates_and_rows[signatures.index(signature)]
        if not rows and day_type not in rule.get("allow_empty", []):
            raise ValueError(f"{date}の対象便を確認できません")
        result["representativeDates"][day_type] = date.isoformat()
        result["timetables"][day_type] = sorted({row["time"] for row in rows})
        result["travelByTime"][day_type] = {row["time"]: row["travel"] for row in rows}
        travel_minutes.extend(row["travel"] for row in rows if row["travel"] is not None)

    for key in exceptions:
        date = dt.date.fromisoformat(key)
        if start <= date <= end:
            rows = collect_departures_for_date(date, calendar, calendar_dates, trips_by_route, stop_times_by_trip, rule)
            result["exceptionTimes"][key] = sorted({row["time"] for row in rows})

    if travel_minutes:
        result["travelTimeMinutes"] = Counter(travel_minutes).most_common(1)[0][0]
    result["autoApply"] = bool(rule.get("auto_apply"))
    result["note"] = rule.get("note", "")
    return result


def read_csv_from_zip(archive: zipfile.ZipFile, name: str) -> list[dict]:
    with archive.open(name) as file:
        text = io.TextIOWrapper(file, encoding="utf-8-sig", newline="")
        return list(csv.DictReader(text))


def regular_service_dates(day_type, today, end, exceptions):
    # A single national holiday or event day must not replace a regular timetable.
    for offset in range(min(35, (end - today).days + 1)):
        date = today + dt.timedelta(days=offset)
        if matches_day_type(date, day_type) and date.isoformat() not in exceptions:
            yield date


def collect_departures_for_date(date, calendar, calendar_dates, trips, stop_times_by_trip, rule) -> list[dict]:
    if not date:
        return []
    active = active_services(calendar, calendar_dates, date)
    rows = []
    for trip in trips:
        if trip["service_id"] not in active:
            continue
        origin, target = find_origin_and_target(stop_times_by_trip[trip["trip_id"]], rule)
        if not origin or not target:
            continue
        origin_minutes = parse_gtfs_time(origin["departure_time"])
        target_minutes = parse_gtfs_time(target["arrival_time"] or target["departure_time"])
        if target_minutes <= origin_minutes:
            raise ValueError(f"降車時刻が発車時刻より前: {trip['trip_id']}")
        if origin_minutes >= 24 * 60:
            raise ValueError(f"日をまたぐ発車時刻は手動確認が必要: {trip['trip_id']}")
        rows.append({"time": format_minutes(origin_minutes), "travel": target_minutes - origin_minutes})
    return rows


def find_origin_and_target(stop_times: list[dict], rule: dict):
    ordered = sorted(stop_times, key=lambda row: int(row["stop_sequence"]))
    origin = None
    for row in ordered:
        if origin is None and row["stop_id"] in rule["origin_stop_ids"] and row.get("pickup_type") in (None, "", "0"):
            origin = row
            continue
        if origin is not None and row["stop_id"] in rule["target_stop_ids"] and row.get("drop_off_type") in (None, "", "0"):
            return origin, row
    return None, None


def active_services(calendar, calendar_dates, date: dt.date) -> set[str]:
    ymd = date.strftime("%Y%m%d")
    weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[date.weekday()]
    active = set()
    for row in calendar:
        if row["start_date"] <= ymd <= row["end_date"] and row.get(weekday) == "1":
            active.add(row["service_id"])
    for row in calendar_dates:
        if row["date"] != ymd:
            continue
        if row["exception_type"] == "1":
            active.add(row["service_id"])
        elif row["exception_type"] == "2":
            active.discard(row["service_id"])
    return active


def matches_day_type(date: dt.date, day_type: str) -> bool:
    if day_type == "weekday":
        return date.weekday() < 5
    if day_type == "saturday":
        return date.weekday() == 5
    if day_type == "holiday":
        return date.weekday() == 6
    raise ValueError(f"unknown day type: {day_type}")


def parse_date(value: str) -> dt.date:
    return dt.date(int(value[:4]), int(value[4:6]), int(value[6:8]))


def parse_gtfs_time(value: str) -> int:
    hours, minutes, _seconds = (int(part) for part in value.split(":"))
    return hours * 60 + minutes


def format_minutes(minutes: int) -> str:
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


def apply_safe_updates(timetable: dict, extracted: dict) -> list[dict]:
    changes = []
    routes_by_id = {route["id"]: route for route in timetable.get("routes", [])}
    for route_id, generated in extracted.items():
        if not generated.get("autoApply"):
            continue
        route = routes_by_id.get(route_id)
        if not route:
            continue
        before = {
            "timetables": route.get("timetables", {}),
            "travelTimeMinutes": route.get("travelTimeMinutes"),
        }
        next_travel_time = route.get("travelTimeMinutes")
        if generated.get("autoApplyTravelTime"):
            next_travel_time = generated["travelTimeMinutes"] or route.get("travelTimeMinutes")
        after = {
            "timetables": generated["timetables"],
            "travelTimeMinutes": next_travel_time,
        }
        if before != after:
            route["timetables"] = after["timetables"]
            route["travelTimeMinutes"] = after["travelTimeMinutes"]
            changes.append({
                "routeId": route_id,
                "beforeCounts": count_timetables(before["timetables"]),
                "afterCounts": count_timetables(after["timetables"]),
            })
    return changes


def count_timetables(timetables: dict) -> dict:
    return {day_type: len(timetables.get(day_type, [])) for day_type in DAY_TYPES}


def write_report(path: Path, source_changes, route_changes, extracted, extraction_notes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 時刻表自動チェック結果",
        "",
        f"- 実行日時: {dt.datetime.now().replace(microsecond=0).isoformat()}",
        "",
        "## 公式データの変更",
    ]
    if source_changes:
        for change in source_changes:
            lines.append(f"- {change['label']}: SHA256 changed `{change['old'][:12]}` -> `{change['new'][:12]}`")
    else:
        lines.append("- 変更なし")

    lines += ["", "## 自動反映した路線"]
    if route_changes:
        for change in route_changes:
            lines.append(f"- {change['routeId']}: {change['beforeCounts']} -> {change['afterCounts']}")
    else:
        lines.append("- なし")

    lines += ["", "## 抽出結果メモ"]
    for route_id, generated in extracted.items():
        counts = count_timetables(generated.get("timetables", {}))
        marker = "自動反映対象" if generated.get("autoApply") else "確認のみ"
        lines.append(f"- {route_id} ({marker}): {counts}, 所要 {generated.get('travelTimeMinutes')}分")
        if generated.get("note"):
            lines.append(f"  - {generated['note']}")
    if extraction_notes:
        lines += ["", "## 抽出エラー"]
        lines.extend(extraction_notes)

    lines += [
        "",
        "## 手動確認が必要なもの",
        "- JR北海道バスは発車・降車両方の公式停留所PDFを照合。差分があれば系統と行先を確認して更新してください。",
        "- 夕鉄バスと年末年始の特別ダイヤは確認のみです。",
        "- 照合に失敗した場合は、自動で時刻を差し替えず確認メモのみ作成します。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def print_summary(source_changes, route_changes, extracted, extraction_notes) -> None:
    print(f"source changes: {len(source_changes)}")
    print(f"route changes: {len(route_changes)}")
    for route_id, generated in extracted.items():
        print(route_id, count_timetables(generated.get("timetables", {})), "autoApply=", generated.get("autoApply"))
    for note in extraction_notes:
        print(note, file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
