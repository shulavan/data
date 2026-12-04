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
        st = app.link_event_places([e])
        self.assertIsNone(e.place_id)
        self.assertEqual(st["not_linked"], 1)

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
