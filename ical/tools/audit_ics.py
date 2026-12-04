#!/usr/bin/env python3
"""生成した edogawa_events.ics を検査する（v3.2.25）。

使い方: python tools/audit_ics.py [edogawa_events.ics] [--today YYYY-MM-DD]
致命的な問題（UID重複・終了済みイベント・区外の座標）があれば終了コード1、それ以外の注意は表示のみ。
"""
from __future__ import annotations

import argparse
import collections
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def parse(path: Path) -> list[dict[str, str]]:
    text = re.sub(r"\r?\n[ \t]", "", path.read_text(encoding="utf-8"))
    events = []
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        def get(key: str) -> str:
            m = re.search(rf"^{key}[^:\n]*:(.*)$", block, re.M)
            return m.group(1).strip() if m else ""
        start = re.search(r"^DTSTART(;VALUE=DATE)?:(\d{8})(?:T(\d{6})Z)?", block, re.M)
        end = re.search(r"^DTEND(;VALUE=DATE)?:(\d{8})(?:T(\d{6})Z)?", block, re.M)
        events.append({"uid": get("UID"), "summary": get("SUMMARY"), "location": get("LOCATION"), "geo": get("GEO"),
                       "image": get("IMAGE"), "categories": get("CATEGORIES"),
                       "start": start.group(2) if start else "", "end": end.group(2) if end else "",
                       "end_time": end.group(3) or "" if end else "", "end_allday": bool(end and end.group(1))})
    return events


def audit(events: list[dict[str, str]], today: date) -> tuple[list[str], list[str]]:
    import edogawa_ical as app
    errors: list[str] = []
    notes: list[str] = []
    uids = collections.Counter(e["uid"] for e in events)
    errors += [f"UID重複: {u} x{n}" for u, n in uids.items() if n > 1]
    for e in events:
        if e["end"]:
            last = datetime.strptime(e["end"], "%Y%m%d").date()
            if e["end_allday"]:
                last -= timedelta(days=1)
            elif e["end_time"]:
                last = (datetime.strptime(e["end"] + e["end_time"], "%Y%m%d%H%M%S") + timedelta(hours=9)).date()
            if last < today:
                errors.append(f"終了済み: {e['start']} {e['summary'][:40]}")
        if e["geo"]:
            lat, lon = (float(x) for x in e["geo"].split(";"))
            if not (35.58 <= lat <= 35.80 and 139.80 <= lon <= 139.95):
                errors.append(f"座標が区外: {e['summary'][:40]} {e['geo']}")
    # 同じ住所なのに座標が大きく違う
    by_addr: dict[tuple, set[tuple[float, float]]] = collections.defaultdict(set)
    for e in events:
        key = app.address_key(e["location"])
        if key and e["geo"]:
            by_addr[key].add(tuple(float(x) for x in e["geo"].split(";")))
    for key, pts in by_addr.items():
        spread = max((app.haversine_km(*a, *b) for a in pts for b in pts), default=0)
        if spread > app.COORD_MISMATCH_KM:
            notes.append(f"同じ住所で座標が{spread:.2f}km離れている: {''.join(key)} ({len(pts)}点)")
    for e in events:
        if re.search(r"\(注\)|託児は|開館時間|休館日|問合せ|出演者", e["location"]):
            notes.append(f"位置表示に別項目が混入: {e['summary'][:30]} | {e['location'][:50]}")
        if re.search(r"(?:受付|申込み?|申し込み|応募|予約|募集|発売)開始", e["summary"]):
            notes.append(f"申込開始の案内がイベント化: {e['summary'][:50]}")
        if e["image"] and not re.search(r"/images/\d+/", e["image"]) and re.search(r"logo|/shared/site_rn|twitter|x_icon|sns_", e["image"], re.I):
            notes.append(f"共通画像の疑い: {e['summary'][:30]} {e['image'][:60]}")
        if "複数会場" in e["location"]:
            notes.append(f"複数会場表示: {e['start']} {e['summary'][:40]}")
    return errors, notes


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ics", nargs="?", default="edogawa_events.ics")
    parser.add_argument("--today", default=None)
    args = parser.parse_args()
    if args.today:
        os.environ["EDOGAWA_TODAY"] = args.today
    import edogawa_ical as app
    events = parse(Path(args.ics))
    errors, notes = audit(events, app.TODAY)
    with_geo = sum(1 for e in events if e["geo"])
    print(f"events={len(events)} with_geo={with_geo} categories={dict(collections.Counter(e['categories'] for e in events).most_common(8))}")
    for line in notes:
        print("注意:", line)
    for line in errors:
        print("エラー:", line)
    print(f"結果: エラー{len(errors)}件 / 注意{len(notes)}件")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
