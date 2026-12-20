"""Cross-check the departure and arrival columns of JR's stop timetables."""

from collections import Counter
from io import BytesIO
import re
from unicodedata import normalize


ROUTES = {
    "jr-shin28-n9": ("jhb_n9_pdf", "jhb_jinja_pdf", "新札幌駅(のりば9)", "小野幌神社前", {"新28"}),
    "jr-ebetsu-n10": (
        "jhb_n10_pdf", "jhb_atsubetsu_pdf", "新札幌駅(のりば10)", "厚別東4条4丁目",
        {"新24", "新26", "新27", "新29", "循環新82", "循環新83"},
    ),
}


def read_stop_pdf(body, stop_name, route_codes):
    import pdfplumber

    with pdfplumber.open(BytesIO(body)) as pdf:
        (page,) = pdf.pages
        if stop_name not in normalize("NFKC", page.extract_text() or ""):
            raise ValueError(f"停留所名を確認できません: {stop_name}")
        table = page.extract_table()

    if not table or len(table) != 45 or table[1][0] != "系統" or table[2][0] != "行先":
        raise ValueError(f"時刻表の形式が変わりました: {stop_name}")
    columns = {}
    code = destination = None
    for col in range(2, len(table[1]) - 1):
        if table[1][col] is None and table[2][col] is None:
            continue
        if table[1][col] is not None:
            code = "".join(normalize("NFKC", table[1][col]).split())
        if table[2][col] is not None:
            name = normalize("NFKC", table[2][col])
            destination = "".join(re.split("[A-Za-z]", name, maxsplit=1)[0].split())
        if code not in route_codes:
            continue
        key = (code, destination)
        if not destination or key in columns:
            raise ValueError(f"系統・行先を識別できません: {stop_name} {key}")
        columns[key] = {
            "weekday": read_column(table[4:24], col),
            "holiday": read_column(table[25:45], col),
        }
    if {key[0] for key in columns} != route_codes:
        raise ValueError(f"対象系統が見つかりません: {stop_name}")
    return columns


def read_column(rows, col):
    trips = []
    if [int(row[1]) for row in rows] != list(range(5, 25)):
        raise ValueError("時刻表の時間帯を識別できません")
    for row in rows:
        for token in (row[col] or "").split():
            if not re.fullmatch(r"[◆▼]?[0-5][0-9]", token):
                raise ValueError(f"時刻・運休日の注記を識別できません: {token}")
            trips.append((int(row[1]) * 60 + int(token[-2:]), token[:-2]))
    return sorted(trips)


def match_stop_times(origin, target):
    if origin.keys() != target.keys():
        raise ValueError("発車と降車の系統・行先が一致しません")
    paired = {"weekday": [], "holiday": []}
    for key, day_types in origin.items():
        for day, starts in day_types.items():
            ends = target[key][day]
            if len(starts) != len(ends):
                raise ValueError(f"発車と降車の便数が一致しません: {key} {day}")
            for (departure, marker), (arrival, arrival_marker) in zip(starts, ends, strict=True):
                if not 0 < arrival - departure <= 15 or marker != arrival_marker:
                    raise ValueError(f"降車停留所まで照合できない便があります: {key} {day} {departure}")
                paired[day].append((f"{departure // 60:02}:{departure % 60:02}", marker))
    return {day: sorted(trips) for day, trips in paired.items()}


def extract_route(downloads, route_id):
    origin_key, target_key, origin_stop, target_stop, route_codes = ROUTES[route_id]
    origin = read_stop_pdf(downloads[origin_key]["bytes"], origin_stop, route_codes)
    target = read_stop_pdf(downloads[target_key]["bytes"], target_stop, route_codes)
    return match_stop_times(origin, target)


def check_route(timetable, route_id, route, trips, resolve_exception_times, today):
    _, _, _, target_stop, _ = ROUTES[route_id]
    if route.get("alightingStop") != target_stop:
        raise ValueError(f"降車停留所が一致しません: {target_stop}")

    checks = [(day, route["timetables"][day], trips["weekday" if day == "weekday" else "holiday"])
              for day in ("weekday", "saturday", "holiday")]
    for entry in timetable["serviceExceptions"]:
        if route_id not in entry["routes"]:
            continue
        for date in entry["dates"]:
            if date < today:
                continue
            # The 2026/27 notice assigns these cancellation marks to specific dates.
            markers = {
                "2026-12-29": "", "2026-12-30": "", "2026-12-31": "▼",
                "2027-01-01": "◆▼", "2027-01-02": "◆▼", "2027-01-03": "▼",
            }.get(date)
            if markers is None:
                raise ValueError(f"年末年始の運休注記の対象日を確認してください: {date}")
            checks.append((date, resolve_exception_times(route, entry["routes"][route_id]),
                           [(time, marker) for time, marker in trips["holiday"] if marker not in set(markers)]))

    return [(label, sorted((Counter(times) - expected).elements()), sorted((expected - Counter(times)).elements()))
            for label, times, rows in checks
            if (expected := Counter(time for time, _ in rows)) != Counter(times)]
