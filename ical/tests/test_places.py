"""置き場所（data/events・ical/cache）と、江戸川双六と共通の場所マスタ

元のファイル: test_v3_2_35.py（v3.2.35 で1つにまとめました。中身は同じです）
実行方法: python -m unittest discover -s tests -t . -v
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ======================================================================
# test_v3_2_35.py
# ======================================================================
"""v3.2.35: data リポジトリへの引っ越しと、江戸川双六と共通の場所マスタ（data/edogawa-places.json）。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import edogawa_ical as app
import edogawa_places as places

MASTER = {"version": "1.0", "updated": "2026-12-04", "sources": {}, "places": [
    {"id": "ep_police01", "name": "葛西警察署", "address": "東京都江戸川区東葛西6丁目39-1",
     "lat": 35.661526, "lng": 139.879452, "coord": "opendata",
     "cats": ["opendata:police", "venues:venue"],
     "refs": [{"src": "opendata", "name": "葛西警察署"},
              {"src": "venues", "name": "葛西警察署", "x": {"lat": 35.658281, "lng": 139.882695, "q": "tokyo_open_data"}}]},
    {"id": "ep_clinic01", "name": "東葛クリニック小岩", "address": "", "lat": 35.732245, "lng": 139.883882,
     "coord": "opendata", "cats": ["opendata:byoin"], "refs": [{"src": "opendata", "name": "東葛クリニック小岩"}]},
    {"id": "ep_kumin01", "name": "葛西区民館", "aliases": ["葛西区民館ホール"], "address": "東京都江戸川区中葛西3丁目10-1",
     "lat": 35.66455, "lng": 139.87283, "coord": "opendata", "cats": ["opendata:bunka", "venues:venue"],
     "refs": [{"src": "opendata", "name": "葛西区民館"}, {"src": "venues", "name": "葛西区民館"}]},
]}


def ev(venue, address, lat, lon, **kw):
    return app.Event(title="テスト", start_date="2026-12-10", end_date="2026-12-10", venue=venue, address=address,
                     url="https://example.com/e", latitude=lat, longitude=lon, **kw)


class PathTests(unittest.TestCase):
    def test_outputs_are_under_data_events(self):
        self.assertEqual(app.OUTPUT_ICS.parent.name, "events")
        self.assertEqual(app.OUTPUT_ICS.parent.parent, app.ROOT.parent)
        self.assertEqual(app.VENUES_FILE.name, "edogawa-places.json")
        self.assertEqual(app.VENUES_FILE.parent, app.ROOT.parent)
        self.assertEqual(app.GEOCODE_CACHE_FILE.parent.name, "cache")

    def test_real_master_loads(self):
        # リポジトリに置いた共通マスタから会場辞書が作れる
        if not app.VENUES_FILE.exists():
            self.skipTest("edogawa-places.json がありません")
        v = app.load_venues()
        self.assertGreater(len(v), 500)
        self.assertTrue(all("place_id" in x for x in v.values()))


class MasterTests(unittest.TestCase):
    def test_venues_dict_uses_master_coordinates(self):
        v = places.venues_dict(MASTER)
        self.assertIn("葛西警察署", v)
        self.assertNotIn("東葛クリニック小岩", v)          # iCalの会場ではない場所は、文中の会場さがしに使わない
        self.assertAlmostEqual(v["葛西警察署"]["latitude"], 35.661526)   # 約460mずれた古い座標ではなく、確かめた位置
        self.assertEqual(v["葛西警察署"]["coordinate_quality"], "edogawa_places_verified")
        self.assertEqual(v["葛西区民館ホール"]["place_id"], "ep_kumin01")

    def test_save_venues_adds_new_and_keeps_ids(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "edogawa-places.json"
            path.write_text(json.dumps(MASTER, ensure_ascii=False), encoding="utf-8")
            v = places.venues_dict(MASTER)
            v["新しいホール"] = {"name": "新しいホール", "address": "東京都江戸川区船堀4-1-1", "latitude": 35.684, "longitude": 139.864,
                              "coordinate_quality": "tokyo_open_data"}
            v["葛西警察署 本署"] = dict(v["葛西警察署"])
            st = places.save_venues(v, path)
            self.assertEqual(st["added"], 1)
            m = json.loads(path.read_text(encoding="utf-8"))
            ids = {p["id"] for p in m["places"]}
            self.assertTrue({"ep_police01", "ep_clinic01", "ep_kumin01"} <= ids)
            new = next(p for p in m["places"] if p["name"] == "新しいホール")
            self.assertTrue(new["id"].startswith("ep_"))
            pol = next(p for p in m["places"] if p["id"] == "ep_police01")
            self.assertIn("葛西警察署 本署", pol["aliases"])
            self.assertAlmostEqual(pol["lat"], 35.661526)
            # 2回目は何も変わらない（IDも同じ）
            self.assertEqual(places.save_venues(places.venues_dict(m) | {"新しいホール": v["新しいホール"]}, path)["added"], 0)

    def test_save_creates_master_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "venues.json"
            places.save_venues({"会場A": {"name": "会場A", "address": "東京都江戸川区中央1-4-1", "latitude": 35.7, "longitude": 139.87}}, path)
            self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["places"]), 1)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = Path(self.td.name) / "edogawa-places.json"
        self.path.write_text(json.dumps(MASTER, ensure_ascii=False), encoding="utf-8")
        self.p = patch.object(app, "VENUES_FILE", self.path); self.p.start()

    def tearDown(self):
        self.p.stop(); self.td.cleanup()

    def test_nearby_but_different_name_is_not_linked(self):
        # BUSHBASH（ライブハウス）は、すぐ近くのクリニックに結びつけない
        e = ev("BUSHBASH", "東京都江戸川区西小岩1-30-11", 35.73224, 139.88389)
        app.link_event_places([e])
        # v3.2.36: BUSHBASH はマスタに追加した場所（ep_v3236bb）に結びつく。近くのクリニックには結びつけない
        self.assertNotEqual(e.place_id, "ep_clinic01")

    def test_same_name_is_linked_and_moved_to_verified_position(self):
        e = ev("葛西警察署", "東京都江戸川区東葛西6-39-1", 35.658281, 139.882695)
        app.link_event_places([e])
        self.assertEqual(e.place_id, "ep_police01")
        self.assertAlmostEqual(e.latitude, 35.661526)
        self.assertEqual(e.coordinate_quality, "edogawa_places_verified")

    def test_room_name_and_alias(self):
        a = ev("葛西区民館 第1集会室", "", 35.6646, 139.8729)
        b = ev("葛西区民館ホール", "", 35.6646, 139.8729)
        app.link_event_places([a, b])
        self.assertEqual((a.place_id, b.place_id), ("ep_kumin01", "ep_kumin01"))

    def test_far_same_name_with_other_address_is_not_linked(self):
        e = ev("葛西区民館", "東京都江戸川区南小岩1-1-1", 35.73, 139.88)
        app.link_event_places([e])
        self.assertIsNone(e.place_id)

    def test_multi_venue_has_no_place(self):
        e = ev("葛西区民館", "", None, None, multi_venue=True)
        app.link_event_places([e])
        self.assertIsNone(e.place_id)

    def test_ics_and_json_carry_place_id(self):
        e = ev("葛西警察署", "東京都江戸川区東葛西6-39-1", 35.658281, 139.882695)
        app.link_event_places([e])
        ics = app.build_ics([e])
        self.assertIn("X-EDOGAWA-PLACE-ID:ep_police01", ics)
        self.assertIn("GEO:35.661526;139.879452", ics)
        payload = app.to_map_json([e], {})
        self.assertEqual(payload["events"][0]["place_id"], "ep_police01")


class CatalogTests(unittest.TestCase):
    def test_catalog_does_not_overwrite_verified_position(self):
        v = places.venues_dict(MASTER)
        with patch.object(app, "VENUES", v):
            name = "葛西警察署"
            prev = app.VENUES.get(name)
            # parse_venue_catalog の中と同じ判定（CSVの古い座標で上書きしない）
            self.assertEqual(prev["coordinate_quality"], "edogawa_places_verified")
            src = Path(app.__file__).read_text(encoding="utf-8")
            self.assertIn('prev.get("coordinate_quality") == "edogawa_places_verified"', src)


if __name__ == "__main__":
    import unittest
    unittest.main()


# ======================================================================
# v3.2.36: 場所IDが付かなかったイベント（v3.2.35 の出力で59件）の対策
# ======================================================================
REAL_MASTER = Path(__file__).resolve().parents[2] / "edogawa-places.json"


class V3236PlaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REAL_MASTER.exists():
            raise unittest.SkipTest("edogawa-places.json がありません")
        cls.master = places.load(REAL_MASTER)
        cls.index = places.PlaceIndex(cls.master)

    def m(self, venue, address="", lat=None, lon=None):
        p = self.index.match(venue, address, lat, lon)
        return p and p["id"]

    def test_duplicate_entries_resolve_to_one_place(self):
        self.assertEqual(self.m("しのざき文化プラザ", "東京都江戸川区篠崎町7丁目20番9号"), "ep_5d49f431")
        self.assertEqual(self.m("篠崎文化プラザ", "東京都江戸川区篠崎町7丁目20番19号"), "ep_5d49f431")
        self.assertEqual(self.m("江戸川区陸上競技場", "", 35.655076, 139.85257), "ep_be78a6b1")
        self.assertEqual(self.m("陸上競技場", "東京都江戸川区清新町2丁目1-1"), "ep_be78a6b1")
        self.assertEqual(self.m("子ども未来館", "東京都江戸川区篠崎町3丁目12番10号"), "ep_8e0c32e1")
        self.assertEqual(self.m("行船公園・平成庭園", "", 35.671312, 139.858724), "ep_01264ff8")

    def test_room_names_and_typos_at_the_same_address(self):
        self.assertEqual(self.m("はあとポート児童相談所 3階", "江戸川区中央三丁目4番18号"), "ep_3dd87a60")
        self.assertEqual(self.m("文化スポーツプラザ1階パラスポーツルーム1", "江戸川区松島二丁目16番20号"), "ep_e095ccc2")
        self.assertEqual(self.m("グリーパレス2階千歳・芙蓉", "江戸川区松島1丁目38番1号"), "ep_33318264")
        self.assertEqual(self.m("地域活動支援センターはるえ野", "江戸川区春江町2丁目41番8号"), "ep_df1d26ac")
        self.assertEqual(self.m("区役所前庭", "江戸川区中央1-4-1"), "ep_aab4480c")        # 同じ住所のコンビニは選ばない
        self.assertEqual(self.m("体育館", "東京都江戸川区東篠崎1丁目10番1号"), "ep_4456b06e")

    def test_facility_name_inside_venue_or_address(self):
        self.assertEqual(self.m("大ホール", "東京都江戸川区タワーホール船堀(東京都江戸川区船堀4-1-1)"), "ep_3a7e2a0b")
        self.assertEqual(self.m("試験場所 2027年1月16日(土曜日) タワーホール船堀 307会議室", "東京都江戸川区船堀4丁目1番地1号"), "ep_3a7e2a0b")
        # 「(篠崎ポニーランド隣)」のような目印の施設には付けない
        self.assertNotEqual(self.m("共育プラザ平井", "〒133-0061 江戸川区篠崎町3丁目12番10号(篠崎ポニーランド隣)"), "ep_0f744d31")

    def test_new_places_for_live_houses_and_museums(self):
        self.assertEqual(self.m("BUSHBASH", "東京都江戸川区南小岩7-28-11 ファーストセントラル101", 35.732319, 139.884003), "ep_v3236bb")
        self.assertEqual(self.m("関口美術館 東館", "東京都江戸川区中葛西6-15-7"), "ep_v3236s2")
        self.assertEqual(self.m("関口美術館 本館", "東京都江戸川区中葛西6-7-12"), "ep_v3236s1")
        self.assertEqual(self.m("清新町子育てひろば", "江戸川区清新町1-4-1-107"), "ep_v3236sh")

    def test_curation_is_idempotent_and_keeps_ids(self):
        import copy
        m2 = copy.deepcopy(self.master)
        self.assertEqual(places.apply_curation(m2), {"same_as": 0, "aliases": 0, "added": 0})
        ids = {p["id"] for p in m2["places"]}
        self.assertTrue({"ep_9eb82085", "ep_5d49f431"} <= ids)          # 重複側のIDも消さない（双六の参照を壊さない）
        dup = next(p for p in m2["places"] if p["id"] == "ep_9eb82085")
        self.assertEqual(dup["same_as"], "ep_5d49f431")

    def test_venue_dictionary_gives_canonical_place_id(self):
        vd = places.venues_dict(self.master)
        self.assertEqual(vd["しのざき文化プラザ"]["place_id"], "ep_5d49f431")
        self.assertEqual(vd["江戸川区陸上競技場"]["place_id"], "ep_be78a6b1")


class V3236EventTests(unittest.TestCase):
    def test_garbled_venue_text_falls_back_to_facility(self):
        with patch.object(app, "geocode_edogawa_location", return_value=(35.64, 139.86, "test")):
            e = app.make_event("新年イベント「水族園のお正月2027」", (app.date(2027, 1, 2), app.date(2027, 1, 2)),
                               "本館3階 空の広場 ※カメラは各自ご持参ください。 園長とフーちゃん&オーちゃん 「おめでたい生き物」観察シート配布",
                               "東京都江戸川区臨海町6丁目2番3号", "https://www.tokyo-zoo.net/topics/x", "葛西臨海水族園",
                               default_venue="葛西臨海水族園")
        self.assertTrue(e.venue.startswith("葛西臨海水族園"))
        self.assertLessEqual(len(e.venue), 30)

    def test_same_exhibition_from_two_pages_is_one(self):
        a = app.Event(title="印象派の夜明け前 バルビゾン派", start_date="2026-11-14", end_date="2027-03-14",
                      venue="関口美術館 東館", address="東京都江戸川区中葛西6-15-7", url="http://www.bbcc.co.jp/",
                      source="AI告知文: 関口美術館", latitude=35.659527, longitude=139.868271)
        b = app.Event(title="印象派の夜明け前 バルビゾン派 Barbizon", start_date="2026-11-14", end_date="2027-03-14",
                      venue="関口美術館 東館", address="東京都江戸川区中葛西6-15-7", url="https://artscape.jp/exhibitions/83203/",
                      source="AI告知文: 関口美術館", latitude=35.659527, longitude=139.868271,
                      image_url="https://artscape.jp/wp-content/uploads/2026/11/barbizon.jpg")
        merged = app.merge_events([a, b])
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0].image_url)

    def test_sponsor_banner_and_team_logo_are_not_event_images(self):
        self.assertTrue(app.is_site_chrome_image("https://www.kubota-spears.com/lib/cmn_img/bnr_partner55.png"))
        self.assertTrue(app.is_site_chrome_image("https://www.kubota-spears.com/lib/cmn_img/teamIcon/team_ml/bluerevs.png"))
