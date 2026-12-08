"""v3.2.39: 施設サイト（グリーンパレス・しのざき文化プラザ・ひらい圓藏亭・文化スポーツプラザ・タワーホール船堀主催公演）。

fixtures/ は 2026-12-08 に各サイトで確認した構造をそのまま縮めたもの。
"""
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app

F = Path(__file__).parent / "fixtures"
ROUTES = {"event-info": "gp_eventinfo.html", "wp-json": "gp_api.json", "/event/2026-12-01": "shinozaki_2026-12.html",
          "detail2105": "shinozaki_detail2105.html", "detail2102": "shinozaki_detail2102.html",
          "hirai_enzotei": "enzotei_event.html", "culture-sports": "csp_events.html", "eventlist": "towerhall_eventlist.html"}


def fake_fetch(url, params=None, timeout=15):
    for key, name in ROUTES.items():
        if key in url:
            return (F / name).read_text(encoding="utf-8"), {"http_status": 200}
    return None, {"http_status": 404, "error": "not found"}


class FacilityParserTests(unittest.TestCase):
    def run_parser(self, parser):
        with patch.object(app, "TODAY", date(2026, 12, 8)), patch.object(app, "fetch_text", fake_fetch):
            return parser()

    def rows(self, events):
        return [(str(e.start_date), str(e.end_date), e.start_time, e.end_time, e.title) for e in events]

    def test_date_and_time_notations(self):
        with patch.object(app, "TODAY", date(2026, 12, 8)):
            self.assertEqual(app._facility_dates("12月9日（水曜日）、10日（木曜日）、11日（金曜日）午後7時から"),
                             [date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)])
            self.assertEqual(app._facility_dates("第１日 ２０２６年１２月１２日（土）第２日 ２０２７年 １月 ９日（土）"),
                             [date(2026, 12, 12), date(2027, 1, 9)])          # 「第2日」は日付ではない
            self.assertEqual(app._facility_dates("(2027/1/15、2/19、3/19)"),
                             [date(2027, 1, 15), date(2027, 2, 19), date(2027, 3, 19)])
            self.assertEqual(app._facility_dates("1月17日（日曜日）"), [date(2027, 1, 17)])   # 年なしの1月は翌年
        self.assertEqual(app._facility_times("午後2時から午後3時30分までの90分"), ("14:00", "15:30"))
        self.assertEqual(app._facility_times("午後2時30分から"), ("14:30", None))
        self.assertEqual(app._facility_times("１７：００～１８：１５"), ("17:00", "18:15"))

    def test_green_palace_api_and_event_info(self):
        events, status = self.run_parser(app.parse_green_palace)
        titles = {e.title for e in events}
        self.assertIn("はじめてのヨガ", titles)
        self.assertNotIn("開館17:00まで", titles)                    # 休館カテゴリは載せない
        self.assertFalse(any("休館" in t for t in titles))
        bussan = next(e for e in events if "物産市" in e.title)
        self.assertEqual(bussan.venue, "グリーンパレス 本館1階ロビー")    # 催事案内の部屋名を補う
        self.assertTrue(bussan.image_url.endswith("/bussan.jpg"))
        tree = next(e for e in events if e.title.startswith("星に願いを"))   # 催事案内にだけある展示
        self.assertEqual((str(tree.start_date), str(tree.end_date)), ("2026-12-08", "2026-12-25"))
        self.assertNotIn("伝統工芸を楽しむ3日間", titles)              # 終了した催し
        self.assertEqual(status["rejected"].get("closed_day"), 2)

    def test_shinozaki_series_uses_all_course_days_and_exception_time(self):
        events, _ = self.run_parser(app.parse_shinozaki_bunka_plaza)
        art = [e for e in events if "西洋美術史" in e.title]
        self.assertEqual([str(e.start_date) for e in art], ["2026-12-12", "2027-01-09", "2027-01-23", "2027-02-13", "2027-03-06"])
        self.assertEqual((art[1].start_time, art[1].end_time), ("17:00", "18:15"))   # 第2日のみ時間が違う
        self.assertEqual((art[0].start_time, art[0].end_time), ("14:00", "15:15"))
        self.assertIn("3階講義室", art[0].venue)
        concert = next(e for e in events if e.title == "しのプラコンサート")
        self.assertEqual((concert.start_time, concert.end_time), ("13:00", "14:00"))
        self.assertFalse(any("休館" in e.title for e in events))

    def test_enzotei_blocks_keep_their_own_times(self):
        events, _ = self.run_parser(app.parse_hirai_enzotei)
        rows = self.rows(events)
        self.assertIn(("2026-12-09", "2026-12-09", "14:00", "15:30", "五代目円楽一門会若手落語会"), rows)
        self.assertIn(("2026-12-25", "2026-12-25", "19:00", "20:30", "五代目円楽一門会若手落語会"), rows)
        self.assertEqual(len([r for r in rows if "暮れの夜噺" in r[4]]), 3)
        self.assertIn(("2027-01-23", "2027-01-23", "14:30", None, "子どもむけおはなし会"), rows)
        self.assertFalse(any(r[0] == "2026-11-17" for r in rows))      # 申込開始日は催しの日ではない

    def test_culture_sports_plaza(self):
        events, status = self.run_parser(app.parse_culture_sports_plaza)
        rows = self.rows(events)
        self.assertIn(("2026-12-23", "2026-12-23", "14:30", "16:00", "こども向けおはなし会&カロムであそぼう♪"), rows)
        ehon = sorted(r[0] for r in rows if "えほんランド" in r[4])
        self.assertEqual(ehon, ["2026-12-18", "2027-01-15", "2027-02-19"])   # 毎月第三金曜の予定日も
        hula = {r[0]: (r[2], r[3]) for r in rows if "フラダンス" in r[4]}
        self.assertEqual(hula["2026-12-14"], ("15:30", "16:30"))
        self.assertEqual(hula["2027-01-20"], ("14:00", "15:00"))
        self.assertNotIn("2026-11-18", hula)
        self.assertFalse(any("ピックルボール" in r[4] for r in rows))      # 毎週の一般公開は載せない
        self.assertIn("サウンドルーム", next(e for e in events if "カロム" in e.title).venue)

    def test_towerhall_shusai(self):
        events, status = self.run_parser(app.parse_towerhall_shusai)
        titles = {e.title for e in events}
        self.assertIn("新春コンサート", titles)
        self.assertNotIn("LISA ONO Concert 2026", titles)
        self.assertEqual(next(e for e in events if e.title == "新春コンサート").start_time, "14:00")


class FacilityMergeTests(unittest.TestCase):
    def ev(self, title, day, t=None, source="ひらい圓藏亭", end=None, venue="ひらい圓藏亭"):
        return app.Event(title=title, start_date=day, end_date=end or day, start_time=t, venue=venue,
                         address="", url="https://example.jp/" + title, source=source,
                         category="区公式" if "区公式" in source else "区内公共・文化")

    def test_facility_and_official_with_different_names_merge(self):
        off = self.ev("第15回 桂小右治勉強会", "2026-12-10", "14:00", source="江戸川区公式イベントカレンダー")
        fac = self.ev("桂小右治の会", "2026-12-10", "14:00")
        merged = app.merge_events([fac, off])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "江戸川区公式イベントカレンダー")     # 区公式が優先

    def test_different_times_are_not_merged(self):
        a = self.ev("圓藏亭落語会", "2026-12-27", "14:00", source="江戸川区公式イベントカレンダー")
        b = self.ev("圓藏亭落語会 夜の部", "2026-12-27", "19:00")
        self.assertEqual(len(app.merge_events([a, b])), 2)

    def test_facility_day_inside_official_period_is_absorbed_without_time(self):
        off = self.ev("第46回物産市", "2026-12-15", None, source="江戸川区公式イベントカレンダー",
                      end="2026-12-16", venue="グリーンパレス 本館1階ロビー")
        fac = self.ev("第46回グリーンパレス物産市", "2026-12-16", "10:00", source="グリーンパレス",
                      venue="グリーンパレス 本館1階ロビー")
        merged = app.merge_events([off, fac])
        self.assertEqual(len(merged), 1)
        self.assertIsNone(merged[0].start_time)        # 会期の記録に1日分の時刻を入れない

    def test_unrelated_facility_events_same_day_stay_separate(self):
        a = self.ev("はじめてのヨガ", "2026-12-15", "09:30", source="グリーンパレス", venue="グリーンパレス")
        b = self.ev("冷凍食品講習会", "2026-12-15", "14:00", source="江戸川区公式イベントカレンダー", venue="グリーンパレス")
        self.assertEqual(len(app.merge_events([a, b])), 2)


if __name__ == "__main__":
    unittest.main()
