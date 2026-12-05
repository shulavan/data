"""江戸川双六・江戸川イベントiCal 共通の場所マスタ（data/edogawa-places.json）を読み書きします。

・iCal生成の「会場辞書」（これまでの edogawa_venues.json と同じ形：別名 → {name, address, latitude, longitude, coordinate_quality}）を
  マスタから作ります。対象は、マスタの中で iCal の会場として登録されている場所（refs に src="venues" があるもの）です。
  位置はマスタの値（江戸川区オープンデータ・双六のデータを優先して確かめた位置）を使います。
・東京都オープンデータの会場CSVなどで見つかった新しい会場は、マスタに新しいID（ep_xxxxxxxx）で追加します。
  すでにある場所は、別名と「位置が無いときの位置」だけを足します（確かめた位置は上書きしません）。
・イベントの会場とマスタの場所を、名前（＋住所・距離）で結びつけ、場所IDを返します（match_place）。
"""
from __future__ import annotations

import difflib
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

# v3.2.36: マスタ内の「同じ施設の重複」。iCal生成が会場辞書から作った場所（左）を、
# 区オープンデータ等の場所（右）と同じ場所として扱う。ID は固定のまま残し、"same_as" で正規の場所を指す。
SAME_AS: dict[str, str] = {
    "ep_9eb82085": "ep_5d49f431",   # しのざき文化プラザ（住所 7-20-9 は誤記）→ 篠崎文化プラザ（7-20-19）
    "ep_81eb1d43": "ep_166c4e7c",   # 一之江抹香亭 → 一之江抹香亭(一之江境川親水公園)
    "ep_c9e06b0e": "ep_8e0c32e1",   # 子ども未来館 → 子ども未来館(篠崎子ども図書館)
    "ep_e7d5d4ab": "ep_8e0c32e1",   # 江戸川区立篠崎子ども図書館 → 同上（同じ建物）
    "ep_6f631e80": "ep_03b133f5",   # 松島コミュニティ会館（会場辞書）→ 松島コミュニティ会館
    "ep_733d0695": "ep_2e6b9be0",   # 就労移行支援事業所natura（会場辞書）→ 同（区オープンデータ）
    "ep_a8cc9c3e": "ep_be78a6b1",   # 江戸川区陸上競技場 → スピアーズえどりくフィールド(陸上競技場)
    "ep_baf0970a": "ep_be78a6b1",   # 陸上競技場 → 同上
    "ep_5fcc7647": "ep_2f46192d",   # 小岩健康サポートセンター → 江戸川保健所 生活衛生課・小岩健康サポートセンター（同じ住所）
    "ep_9d70ae20": "ep_01264ff8",   # 行船公園・平成庭園 → 行船公園（平成庭園は園内）
    "ep_617b8110": "ep_aab4480c",   # 江戸川区役所 → 区役所本庁舎
}

# 正規の場所に足す別名（イベントの会場表記の揺れ）
EXTRA_ALIASES: dict[str, list[str]] = {
    "ep_5d49f431": ["しのざき文化プラザ", "篠崎文化プラザ（しのざき文化プラザ）"],
    "ep_be78a6b1": ["江戸川区陸上競技場", "江戸川陸上競技場", "陸上競技場", "えどりく", "スピアーズえどりくフィールド"],
    "ep_8e0c32e1": ["子ども未来館", "江戸川区立篠崎子ども図書館", "篠崎子ども図書館"],
    "ep_aab4480c": ["江戸川区役所", "区役所前庭", "江戸川区役所前庭"],
    "ep_3dd87a60": ["はあとポート", "はあとポート児童相談所", "江戸川区児童相談所"],
    "ep_df1d26ac": ["地域活動支援センターはるえ野"],
    "ep_01264ff8": ["行船公園・平成庭園", "平成庭園"],
    "ep_2f46192d": ["小岩健康サポートセンター"],
}

# イベントの会場として使われているが、マスタに無かった施設（位置は国土地理院の住所検索の結果）
ADD_PLACES: list[dict[str, Any]] = [
    {"id": "ep_v3236bb", "name": "BUSHBASH", "address": "東京都江戸川区南小岩7-28-11 ファーストセントラル101",
     "lat": 35.732319, "lng": 139.884003, "aliases": ["BUSHBASH（小岩）", "ブッシュバッシュ"]},
    {"id": "ep_v3236of", "name": "ライブシアターオルフェウス", "address": "東京都江戸川区西小岩1-27-16 オルフェウスビル2F",
     "lat": None, "lng": None, "aliases": ["オルフェウス", "Live Theater Orpheus"]},
    {"id": "ep_v3236s1", "name": "関口美術館 本館", "address": "東京都江戸川区中葛西6-7-12 アルトジャルダン1F",
     "lat": 35.659813, "lng": 139.866684, "aliases": ["関口美術館"]},
    {"id": "ep_v3236s2", "name": "関口美術館 東館", "address": "東京都江戸川区中葛西6-15-7",
     "lat": 35.659527, "lng": 139.868271, "aliases": []},
    {"id": "ep_v3236sh", "name": "清新町子育てひろば", "address": "東京都江戸川区清新町1-4-1-107",
     "lat": 35.662071, "lng": 139.85289, "aliases": ["清新町 子育てひろば"]},
    {"id": "ep_v3236ht", "name": "江戸川区発達相談・支援センター", "address": "東京都江戸川区平井4丁目1番29号",
     "lat": 35.703335, "lng": 139.848434, "aliases": ["発達相談・支援センター"]},
    {"id": "ep_v3236nn", "name": "一之江名主屋敷", "address": "東京都江戸川区春江町2丁目21番20号",
     "lat": 35.698105, "lng": 139.889923, "aliases": ["一之江名主屋敷（旧田島家住宅）", "名主屋敷"]},
    {"id": "ep_v3236ch", "name": "シャポー小岩", "address": "東京都江戸川区南小岩7-24-15",
     "lat": 35.732392, "lng": 139.880576, "aliases": []},
]

# 同じ住所に複数の場所があるとき、イベント会場として選ばない出どころ（店舗の一覧）
_SHOP_SRCS = {"conveni", "pachinko", "hotels"}


def apply_curation(master: dict[str, Any]) -> dict[str, int]:
    """SAME_AS・EXTRA_ALIASES・ADD_PLACES をマスタに反映する（何度実行しても同じ結果）。"""
    places = master.setdefault("places", [])
    by_id = {p["id"]: p for p in places}
    stat = {"same_as": 0, "aliases": 0, "added": 0}
    for pl in ADD_PLACES:
        if pl["id"] in by_id:
            continue
        p = {"id": pl["id"], "name": pl["name"], "address": pl["address"], "lat": pl["lat"], "lng": pl["lng"],
             "coord": "address_geocoded_gsi" if pl["lat"] is not None else "none",
             "cats": [VENUE_SRC + ":venue"], "refs": [{"src": VENUE_SRC, "c": "venue", "i": len(places), "name": pl["name"]}]}
        if pl.get("aliases"):
            p["aliases"] = list(pl["aliases"])
        places.append(p); by_id[p["id"]] = p
        stat["added"] += 1
    for dup, canon in SAME_AS.items():
        d, c = by_id.get(dup), by_id.get(canon)
        if not d or not c or dup == canon:
            continue
        if d.get("same_as") != canon:
            d["same_as"] = canon; stat["same_as"] += 1
        for n in [d["name"]] + list(d.get("aliases", [])):
            if n != c["name"] and n not in c.setdefault("aliases", []):
                c["aliases"].append(n); stat["aliases"] += 1
        # 会場辞書の記録（refs の src=venues）を正規の場所にも付け、iCal の会場辞書から引けるようにする
        for r in d.get("refs", []):
            if r.get("src") == VENUE_SRC and not any(x.get("src") == VENUE_SRC and x.get("name") == r.get("name") for x in c.get("refs", [])):
                c.setdefault("refs", []).append(dict(r))
    for pid, names in EXTRA_ALIASES.items():
        c = by_id.get(pid)
        if not c:
            continue
        for n in names:
            if n != c["name"] and n not in c.setdefault("aliases", []):
                c["aliases"].append(n); stat["aliases"] += 1
    for p in places:
        if "aliases" in p and not p["aliases"]:
            p.pop("aliases")
    return stat


def canonical(by_id: dict[str, dict[str, Any]], place: dict[str, Any] | None) -> dict[str, Any] | None:
    """same_as をたどって正規の場所を返す（by_id は 場所ID → 場所）。"""
    seen: set[str] = set()
    while place is not None and place.get("same_as") and place["id"] not in seen:
        seen.add(place["id"])
        nxt = by_id.get(place["same_as"])
        if nxt is None:
            break
        place = nxt
    return place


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
            apply_curation(data)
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
    by_id = {x["id"]: x for x in master.get("places", [])}
    for p0 in master.get("places", []):
        refs = [r for r in p0.get("refs", []) if r.get("src") == VENUE_SRC]
        if not refs:
            continue
        p = canonical(by_id, p0) or p0          # 重複は正規の場所の位置・IDで引く
        info = {"name": refs[0].get("name") or p["name"], "address": p.get("address", ""),
                "latitude": p.get("lat"), "longitude": p.get("lng"),
                "coordinate_quality": _quality(p), "place_id": p["id"]}
        names = [r.get("name") for r in refs] + [p0["name"]] + list(p0.get("aliases", []))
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
        self.by_addr: dict[str, list[dict[str, Any]]] = {}
        for p in self.places:
            if p.get("same_as"):
                continue                      # 重複の場所は正規の場所の別名として引く（apply_curation で別名を移してある）
            ak = addr_key(p.get("address", ""))
            if ak and re.search(r"\d", ak):
                self.by_addr.setdefault(ak, []).append(p)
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
        hit = self._match_name(v, address, lat, lon)
        if hit:
            return hit
        # ④ 住所が同じ場所の中で、名前の共通部分が十分なもの
        #   「はあとポート児童相談所 3階」→江戸川区児童相談所(はあとポート)、「文化スポーツプラザ1階…」→江戸川区文化スポーツプラザ、
        #   「グリーパレス2階千歳・芙蓉」（誤記）→グリーンパレス。店舗（コンビニ等）は選ばない。
        ak = addr_key(address)
        same = [p for p in self.by_addr.get(ak, []) if not ({r.get("src") for r in p.get("refs", [])} <= _SHOP_SRCS)] if ak else []
        if same:
            nv = norm_name(v)
            scored = []
            for p in same:
                for n in [p["name"]] + list(p.get("aliases", [])):
                    nn = base_name(n)
                    sm = difflib.SequenceMatcher(None, nv, nn, autojunk=False)
                    common = sm.find_longest_match(0, len(nv), 0, len(nn)).size
                    if common >= 3 and (common >= 0.5 * min(len(nn), len(nv)) or sm.ratio() >= 0.5):
                        scored.append((common, sm.ratio(), p))
            if scored:
                scored.sort(key=lambda x: (-x[0], -x[1]))
                return scored[0][2]
            # 会場が「体育館」「大ホール」だけで、その住所の施設が1つしかない
            if len(same) == 1 and len(nv) <= 8:
                return same[0]
        # ⑤ 会場名・住所の文字の中に施設名（5文字以上）が入っている（「試験場所 … タワーホール船堀 307会議室」、
        #   住所が「東京都江戸川区タワーホール船堀(…)」の「大ホール」）。300m 以内か同じ住所に限る。
        # 住所からは「東京都江戸川区タワーホール船堀(…)」の形の施設名だけを使う（「(篠崎ポニーランド隣)」等の目印は使わない）
        m_fac = re.match(r"^\s*(?:〒?\d{3}-?\d{4}\s*)?(?:東京都)?(?:江戸川区)?([^\d(（]{3,})[（(]", _nfkc(address or ""))
        text = norm_name(v + " " + (m_fac.group(1) if m_fac else ""))
        cands = [p for k, ps in self.by_name.items() if len(k) >= 5 and k in text for p in ps]
        if cands:
            cands.sort(key=lambda p: -len(norm_name(p["name"])))
            return self._pick(cands, address, lat, lon, 300)
        return None

    def _match_name(self, v: str, address: str, lat: Any, lon: Any) -> dict[str, Any] | None:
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
        p = canonical(by_id, p) if p is not None else None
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
