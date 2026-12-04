"""江戸川双六・江戸川イベントiCal 共通の場所マスタ（data/edogawa-places.json）を読み書きします。

・iCal生成の「会場辞書」（これまでの edogawa_venues.json と同じ形：別名 → {name, address, latitude, longitude, coordinate_quality}）を
  マスタから作ります。対象は、マスタの中で iCal の会場として登録されている場所（refs に src="venues" があるもの）です。
  位置はマスタの値（江戸川区オープンデータ・双六のデータを優先して確かめた位置）を使います。
・東京都オープンデータの会場CSVなどで見つかった新しい会場は、マスタに新しいID（ep_xxxxxxxx）で追加します。
  すでにある場所は、別名と「位置が無いときの位置」だけを足します（確かめた位置は上書きしません）。
・イベントの会場とマスタの場所を、名前（＋住所・距離）で結びつけ、場所IDを返します（match_place）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

VENUE_SRC = "venues"


def _nfkc(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def norm_name(s: Any) -> str:
    t = _nfkc(s).lower()
    t = re.sub(r"[\s・･\-‐―ー−–—_/、。,.「」『』\"'’]", "", t)
    return t.replace("ヶ", "ケ").replace("ヵ", "カ").replace("の", "")


def base_name(s: Any) -> str:
    return norm_name(re.sub(r"[（(\[［【].*?[）)\]］】]", "", _nfkc(s)))


_KN = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _kan2num(s: str) -> str:
    def conv(m: re.Match) -> str:
        n = cur = 0
        for ch in m.group(0):
            if ch == "十":
                n += (cur or 1) * 10; cur = 0
            else:
                cur = _KN[ch]
        return str(n + cur)
    return re.sub(r"[〇一二三四五六七八九十]+(?=丁目|番|号)", conv, s)


def addr_key(s: Any) -> str:
    t = _nfkc(s)
    t = re.sub(r"^.*?[（(](?=東京都|江戸川区)", "", t)   # 「施設名（東京都江戸川区…）」の形
    t = re.sub(r"^(東京都)?(江戸川区)?", "", t)
    t = _kan2num(t)
    t = re.sub(r"(\d+)丁目", r"\1-", t); t = re.sub(r"(\d+)番地?", r"\1-", t); t = re.sub(r"(\d+)号", r"\1", t)
    t = re.sub(r"\s", "", t); t = re.sub(r"-+", "-", t).strip("-")
    m = re.match(r"^([^\d]+?)(\d[\d-]*)", t)
    return (m.group(1) + m.group(2).strip("-")) if m else ""


def dist_m(lat1: Any, lon1: Any, lat2: Any, lon2: Any) -> float:
    try:
        a, b, c, d = float(lat1), float(lon1), float(lat2), float(lon2)
    except (TypeError, ValueError):
        return math.inf
    r = 6371000.0
    p1, p2 = math.radians(a), math.radians(c)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("places"), list):
            return data
    except Exception:
        pass
    return {"version": "1.0", "updated": date.today().isoformat(), "sources": {}, "places": []}


def _quality(place: dict[str, Any]) -> str | None:
    """マスタの位置の出どころを、これまでの coordinate_quality の言い方に合わせます。"""
    if place.get("lat") is None or place.get("lng") is None:
        return "address_verified_no_coordinate"
    c = str(place.get("coord") or "")
    if c in ("opendata", "game", "hotels", "conveni", "pachinko", "fishing", "sento"):
        return "edogawa_places_verified"   # 区オープンデータ・双六のデータで確かめた位置
    return c or "edogawa_places"


def venues_dict(master: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in master.get("places", []):
        refs = [r for r in p.get("refs", []) if r.get("src") == VENUE_SRC]
        if not refs:
            continue
        info = {"name": refs[0].get("name") or p["name"], "address": p.get("address", ""),
                "latitude": p.get("lat"), "longitude": p.get("lng"),
                "coordinate_quality": _quality(p), "place_id": p["id"]}
        names = [r.get("name") for r in refs] + [p["name"]] + list(p.get("aliases", []))
        for n in names:
            n = _nfkc(n)
            if n and n not in out:
                out[n] = dict(info)
    return out


class PlaceIndex:
    """イベントの会場 → マスタの場所ID。名前が一致するものだけを結びつけます（近いだけでは結びつけません）。"""

    def __init__(self, master: dict[str, Any]):
        self.places = master.get("places", [])
        self.by_id = {p["id"]: p for p in self.places}
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        self.by_base: dict[str, list[dict[str, Any]]] = {}
        for p in self.places:
            for n in [p["name"]] + list(p.get("aliases", [])) + [r.get("name") for r in p.get("refs", [])]:
                k = norm_name(n)
                if len(k) >= 2 and p not in self.by_name.setdefault(k, []):
                    self.by_name[k].append(p)
                b = base_name(n)
                if len(b) >= 3 and p not in self.by_base.setdefault(b, []):
                    self.by_base[b].append(p)

    def _pick(self, cands: list[dict[str, Any]], address: str, lat: Any, lon: Any, max_m: float) -> dict[str, Any] | None:
        ak = addr_key(address)
        best, bd = None, math.inf
        for p in cands:
            d = dist_m(lat, lon, p.get("lat"), p.get("lng"))
            same_addr = bool(ak) and ak == addr_key(p.get("address", "")) and bool(re.search(r"\d", ak))
            if same_addr:
                d = min(d, 0.0)
            if d <= max_m and d < bd:
                best, bd = p, d
        if best is None and len(cands) == 1 and (lat is None or lon is None or cands[0].get("lat") is None):
            best = cands[0]   # 同じ名前の場所が1つだけで、どちらかに位置が無いとき
        return best

    PREFIX = re.compile(r"^(江戸川区立|東京都立|都立|区立|江戸川区|東京都)\s*|^\S{1,8}?(宗|派)\s+")

    def match(self, venue: str, address: str = "", lat: Any = None, lon: Any = None) -> dict[str, Any] | None:
        v = _nfkc(venue)
        if not v:
            return None
        hit = self._match(v, address, lat, lon)
        v2 = self.PREFIX.sub("", v)   # 「江戸川区立滝野公園」「真言宗豊山派 圓勝院」など
        if not hit and v2 and v2 != v:
            hit = self._match(v2, address, lat, lon)
        return hit

    def _match(self, v: str, address: str, lat: Any, lon: Any) -> dict[str, Any] | None:
        # ① 会場名がそのまま一致（約460mずれた古い座標の会場もあるので 700m まで。住所が同じなら距離は問いません）
        hit = self._pick(self.by_name.get(norm_name(v), []), address, lat, lon, 700)
        if hit:
            return hit
        # ② かっこ（部屋名・支店名など）を除いた名前が一致し、500m 以内
        b = base_name(v)
        if len(b) >= 3:
            hit = self._pick(self.by_name.get(b, []) + self.by_base.get(b, []), address, lat, lon, 500)
            if hit:
                return hit
        # ③ 「葛西区民館 ホール」のように、場所の名前で始まる会場名（4文字以上の名前・300m 以内）
        nv = norm_name(v)
        cands = [p for k, ps in self.by_name.items() if len(k) >= 4 and nv.startswith(k) for p in ps]
        if cands:
            cands.sort(key=lambda p: -len(norm_name(p["name"])))
            return self._pick(cands, address, lat, lon, 300)
        return None


def new_id(master: dict[str, Any], name: str, lat: Any, lon: Any, address: str) -> str:
    used = {p["id"] for p in master.get("places", [])}
    seed = norm_name(name) + "|" + (f"{float(lat):.4f},{float(lon):.4f}" if lat is not None and lon is not None else addr_key(address))
    h = hashlib.sha1(seed.encode("utf-8")).hexdigest()
    k = 8
    while "ep_" + h[:k] in used:
        k += 1
    return "ep_" + h[:k]


def save_venues(venues: dict[str, dict[str, Any]], path: Path) -> dict[str, int]:
    """会場辞書（別名 → 会場）の内容をマスタへ反映して保存します。戻り値は件数のまとめ。"""
    master = load(path)
    places = master["places"]
    by_id = {p["id"]: p for p in places}
    by_vname: dict[str, dict[str, Any]] = {}
    for p in places:
        for r in p.get("refs", []):
            if r.get("src") == VENUE_SRC:
                by_vname.setdefault(_nfkc(r.get("name")), p)
    stat = {"added": 0, "alias_added": 0, "coords_filled": 0}
    for alias, v in venues.items():
        name = _nfkc(v.get("name") or alias)
        alias = _nfkc(alias)
        p = by_id.get(v.get("place_id") or "") or by_vname.get(name)
        lat, lon = v.get("latitude"), v.get("longitude")
        if p is None:
            pid = new_id(master, name, lat, lon, v.get("address", ""))
            p = {"id": pid, "name": name, "address": _nfkc(v.get("address", "")),
                 "lat": round(float(lat), 6) if lat is not None else None,
                 "lng": round(float(lon), 6) if lon is not None else None,
                 "coord": (v.get("coordinate_quality") or "venues") if lat is not None else "none",
                 "cats": [VENUE_SRC + ":venue"], "refs": [{"src": VENUE_SRC, "c": "venue", "i": len(places), "name": name}]}
            places.append(p); by_id[pid] = p; by_vname[name] = p
            stat["added"] += 1
        if alias != p["name"] and alias not in p.setdefault("aliases", []):
            p["aliases"].append(alias); stat["alias_added"] += 1
        if (p.get("lat") is None or p.get("lng") is None) and lat is not None and lon is not None:
            p["lat"], p["lng"] = round(float(lat), 6), round(float(lon), 6)
            p["coord"] = v.get("coordinate_quality") or "venues"
            stat["coords_filled"] += 1
        if not p.get("address") and v.get("address"):
            p["address"] = _nfkc(v["address"])
        if not p.get("aliases"):
            p.pop("aliases", None)
    if any(stat.values()):
        master["updated"] = date.today().isoformat()
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(master, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    return stat
