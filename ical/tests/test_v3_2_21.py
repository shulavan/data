"""v3.2.23: UID一意化・統合・拒否理由・FATAL判定・通信/解析切り分けの単体/結合/システムテスト。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app
import edogawa_stadium_gemini as stadium

T = date(2026, 12, 12)          # TODAY(2026-11-26固定)より未来
SPAN = (T, T)
TOWER = ("タワーホール船堀", "東京都江戸川区船堀4丁目1番1号")
CITYHALL = ("江戸川区役所", "東京都江戸川区中央四丁目24番19号")
OK_META = {"url": "x", "http_status": 200, "bytes": 100, "error": None}


def ev(title, url, st=None, et=None, venue=TOWER, source="区公式", span=SPAN):
    e = app.make_event(title, span, venue[0], venue[1], url, source, start_time=st, end_time=et)
    assert e is not None, title
    return e


# ---------------------------------------------------------------- 単体: UID / 統合
class UidAndMergeUnit(unittest.TestCase):
    def test_same_url_date_start_but_different_end_is_merged_not_duplicated(self):
        u = "https://www.city.edogawa.tokyo.jp/event/x1.html"
        merged = app.merge_events([ev("体験教室", u, "10:00", "11:00"), ev("体験教室", u, "10:00", "12:00")])
        self.assertEqual(len(merged), 1)

    def test_unmerged_uid_collision_is_detected_and_resolved(self):
        u = "https://www.city.edogawa.tokyo.jp/event/x2.html"
        a, b = ev("講座A", u, None, "11:00"), ev("講座A", u, None, "12:00")
        merged = app.merge_events([a, b])
        self.assertEqual(len(merged), 2)                       # 開始時刻不明で終了時刻が違う→別扱い
        self.assertEqual(len(app.uid_collision_groups(merged)), 1)
        uids = app.assign_uids(merged)
        self.assertEqual(len(set(uids)), 2)
        self.assertEqual(uids, app.assign_uids(list(merged)))  # 決定的
        ics = app.build_ics(merged)
        found = [x[4:] for x in ics.splitlines() if x.startswith("UID:")]
        self.assertEqual(len(found), len(set(found)))
        app.validate_outputs(ics, merged)                      # 例外にならない

    def test_single_event_keeps_base_uid(self):
        e = ev("単独", "https://www.city.edogawa.tokyo.jp/event/s.html", "10:00", "11:00")
        self.assertEqual(app.assign_uids([e]), [app.make_uid(e)])

    def test_csv_feed_url_rows_are_not_merged_across_venues(self):
        a = ev("催しX", app.TOKYO_EVENT_CSV, venue=TOWER, source="csv")
        b = ev("催しY", app.TOKYO_EVENT_CSV, venue=CITYHALL, source="csv")
        self.assertEqual(len(app.merge_events([a, b])), 2)
        self.assertNotEqual(app.make_uid(a), app.make_uid(b))

    def test_same_source_same_page_different_titles_are_separate_events(self):
        page = "https://www.edogawa-3field.jp/baseball/taikaiguid/2026-12/"
        a = ev("第1試合 A対B", page, source="球場"); b = ev("第2試合 C対D", page, source="球場")
        self.assertEqual(len(app.merge_events([a, b])), 2)

    def test_cross_source_same_url_is_still_merged(self):
        u = "https://www.city.edogawa.tokyo.jp/event/m.html"
        self.assertEqual(len(app.merge_events([ev("講演会", u, source="区公式"),
                                               ev("講演会", u, source="区公式オープンデータ")])), 1)


# ---------------------------------------------------------------- 単体: 拒否理由 / 診断
class RejectionAndDiagnosisUnit(unittest.TestCase):
    def test_diagnose_rejection_codes(self):
        past = (date(2026, 11, 1), date(2026, 11, 2))
        far = (date(2029, 1, 1), date(2029, 1, 1))
        self.assertEqual(app.diagnose_rejection("講座", past, *TOWER[:1], TOWER[1], "https://e.jp/1"), "past_event")
        self.assertEqual(app.diagnose_rejection("講座", far, TOWER[0], TOWER[1], "https://e.jp/1"), "date_too_far")
        self.assertTrue(app.diagnose_rejection("講座", SPAN, "不明な会場", "東京都千代田区1-1", "https://e.jp/1")
                        .startswith("location_unverified"))
        self.assertEqual(app.diagnose_rejection("お問い合わせ", SPAN, TOWER[0], TOWER[1], "https://e.jp/1"),
                         "non_event_page")

    def test_diagnose_source_separates_communication_parse_and_rules(self):
        d = app.diagnose_source
        self.assertEqual(d({"status": "failed", "error": "ConnectionError", "accepted": 0})["verdict"], "communication_failed")
        self.assertEqual(d({"status": "schema_unrecognized", "headers": ["a"]})["verdict"], "parse_failed")
        self.assertEqual(d({"status": "zero_valid_rows", "rejected": {"course_dates_not_found": 1},
                            "candidate_rows": 1})["verdict"], "parse_failed")
        self.assertEqual(d({"status": "zero_valid_events", "http_status": 200, "bytes": 5000,
                            "candidate_links": 0})["verdict"], "parse_zero_candidates")
        self.assertEqual(d({"status": "zero_valid_rows", "candidate_rows": 111,
                            "rejected": {"past_event": 100, "official_html_has_same_detail_url": 11}})["verdict"],
                         "no_upcoming_or_duplicate")
        r = d({"status": "zero_valid_rows", "candidate_rows": 27, "rejected": {"location_unverified:x": 20, "past_event": 7}})
        self.assertEqual(r["verdict"], "filtered_by_rules")
        self.assertEqual(d({"status": "ok", "accepted": 3})["verdict"], "ok")
        self.assertEqual(d({"status": "not_configured"})["verdict"], "not_configured")

    def test_detail_fetch_ok_ignores_http_status_of_error_pages(self):
        self.assertFalse(app.detail_fetch_ok({"http_status": 404, "error": "HTTPError"}))
        self.assertFalse(app.detail_fetch_ok({"http_status": 200, "bytes": 0}))
        self.assertTrue(app.detail_fetch_ok({"http_status": 200, "bytes": 900, "title": "x"}))


# ---------------------------------------------------------------- 結合: CSV会計・各ソース
CSV_HEAD = ("都道府県コード,都道府県,市区町村,イベント名,開催日,終了日,開始時間,終了時間,"
            "場所名称（おでかけスポット）,町名番地,緯度,経度,イベント画像のURL,ホームページURL,PR文\n")


def csv_row(title, d1, d2="", url="", city="江戸川区", st="10:00", et="11:00"):
    return f"13,東京都,{city},{title},{d1},{d2 or d1},{st},{et},タワーホール船堀,船堀4丁目1番1号,35.68,139.86,,{url},説明\n"


class SourceIntegration(unittest.TestCase):
    def run_csv(self, rows, suppress=None):
        text = CSV_HEAD + "".join(rows)
        with patch.object(app, "fetch_text", return_value=(text, OK_META)):
            return app.parse_csv_source("https://example.jp/e.csv", "テストCSV", suppress_urls=suppress)

    def test_csv_every_candidate_row_is_accounted_for(self):
        rows = [csv_row(f"過去{i}", "2026-10-0%d" % (i + 1)) for i in range(3)]
        rows += [csv_row("重複", "2026-12-12", url="https://www.city.edogawa.tokyo.jp/event/dup.html")]
        rows += [csv_row("他区", "2026-12-12", city="葛飾区")]
        rows += [csv_row("有効", "2026-12-12", url="https://example.jp/ok")]
        events, st = self.run_csv(rows, suppress={"https://www.city.edogawa.tokyo.jp/event/dup.html"})
        self.assertEqual((st["candidate_rows"], st["accepted"], len(events)), (6, 1, 1))
        self.assertEqual(st["rejected"], {"past_event": 3, "official_html_has_same_detail_url": 1,
                                          "municipality_not_edogawa": 1})
        self.assertEqual(st["accepted"] + sum(st["rejected"].values()), st["candidate_rows"])  # 取りこぼしゼロ
        self.assertEqual(app.diagnose_source(st)["verdict"], "ok")

    def test_csv_all_past_or_duplicate_is_benign_zero_not_unexpected(self):
        rows = [csv_row(f"過去{i}", "2026-10-1%d" % i) for i in range(4)]
        _, st = self.run_csv(rows)
        self.assertEqual(st["accepted"], 0)
        self.assertEqual(app.diagnose_source(st)["verdict"], "no_upcoming_or_duplicate")

    def test_csv_location_rule_rejection_is_reported_with_reason_not_lumped(self):
        bad = f"13,東京都,江戸川区,場所不明,2026-12-12,2026-12-12,10:00,11:00,謎の会場,,,,,https://example.jp/bad,説明\n"
        _, st = self.run_csv([bad])
        self.assertEqual(st["accepted"], 0)
        self.assertNotIn("outside_or_unverified_location", st["rejected"])
        self.assertTrue(any(k.startswith(("location_unverified", "geocode_failed")) for k in st["rejected"]), st["rejected"])
        self.assertEqual(app.diagnose_source(st)["verdict"], "filtered_by_rules")

    def test_library_communication_failure_vs_parse_failure(self):
        with patch.object(app, "fetch_text", return_value=(None, {"url": "u", "http_status": None, "bytes": 0, "error": "SSLError: handshake"})):
            _, st = app.parse_library_event_listing()
        self.assertEqual(st["status"], "failed")
        self.assertEqual(app.diagnose_source(st)["verdict"], "communication_failed")
        html = "<html><body><p>構造が変わりました</p></body></html>"
        with patch.object(app, "fetch_text", return_value=(html, OK_META)):
            _, st = app.parse_library_event_listing()
        self.assertEqual(app.diagnose_source(st)["verdict"], "parse_zero_candidates")

    def test_asahi_communication_failure_vs_parse_failure(self):
        with patch.object(app, "fetch_text", return_value=(None, {"url": "u", "http_status": 503, "bytes": 0, "error": "HTTPError: 503"})):
            _, st = app.parse_asahi_startup_course()
        self.assertEqual(app.diagnose_source(st)["verdict"], "communication_failed")
        with patch.object(app, "fetch_text", return_value=("<html><body><p>別の講座</p></body></html>", OK_META)):
            _, st = app.parse_asahi_startup_course()
        self.assertEqual(app.diagnose_source(st)["verdict"], "parse_failed")

    def test_athletics_rejections_have_reasons_samples_and_real_detail_success(self):
        listing = ("<html><body>" + "".join(
            f'<a href="/athletics/{n}/">{t}</a>' for n, t in
            (("guide", "施設のご案内"), ("news1", "秋季記録会のお知らせ"), ("news2", "2026年12月20日開催 ナイター記録会"),
             ("news3", "年末の閉場日について"))) + "</body></html>")
        details = {
            "guide": {"http_status": 200, "bytes": 900, "title": "施設のご案内", "spans": [], "text": ""},
            "news1": {"http_status": 404, "error": "HTTPError: 404"},
            "news2": {"http_status": 200, "bytes": 900, "title": "ナイター記録会", "spans": [(date(2026, 12, 20), date(2026, 12, 20))],
                      "text": "江戸川陸上競技場で開催", "start_time": "18:00", "end_time": "20:00"},
            "news3": {"http_status": 200, "bytes": 900, "title": "年末の閉場日", "spans": [(date(2026, 10, 1), date(2026, 10, 1))], "text": ""},
        }
        def fake_job(item):
            key = item["url"].rstrip("/").split("/")[-1]
            return item, details[key]
        with patch.object(app, "fetch_text", return_value=(listing, OK_META)), patch.object(app, "fetch_detail_job", side_effect=fake_job):
            events, st = app.parse_athletics_news_listing()
        self.assertEqual(st["candidate_links"], 4)
        self.assertEqual(st["detail_success"], 3)
        self.assertEqual(st.get("detail_failed"), 1)           # 404はもう「成功」に数えない
        self.assertEqual(len(events), 1)
        self.assertEqual(st["accepted"], 1)
        self.assertIn("past_event", st["rejected"])
        self.assertTrue(st.get("rejected_samples"))             # どの記事が除外されたか例が残る


class FacilityListingIntegration(unittest.TestCase):
    def test_kasai_kaihin_style_listing_reports_why_candidates_become_zero(self):
        """候補リンクはあるが詳細に開催日が無い→ no_event_date として理由と例が残り、要確認(filtered_by_rules)になる。"""
        listing = ('<html><body><main><ul><li><a href="/event/a/">冬のバードウォッチング観察会</a></li>'
                   '<li><a href="/event/b/">干潟の生きもの教室</a></li>'
                   '<li><a href="/event/c/">年間パスポートのご案内</a></li></ul></main></body></html>')
        cfg = {"name": "葛西海浜公園", "url": "https://kasaikaihinpark.com/event/", "default_venue": "葛西海浜公園",
               "category": "区内公共・公園", "priority": 2, "max_details": 80}
        undated = {"http_status": 200, "bytes": 800, "title": "観察会", "spans": [], "text": "開催のお知らせ"}
        with patch.object(app, "fetch_text", return_value=(listing, OK_META)), \
             patch.object(app, "fetch_detail_job", side_effect=lambda it: (it, undated)):
            events, st = app.parse_listing_source(cfg)
        self.assertEqual(events, [])
        self.assertEqual(st["candidate_links"], 2)
        self.assertEqual(st["rejected"], {"no_event_date": 2})
        self.assertEqual(st["skipped_without_event_word"], 1)          # 候補化されなかったリンクも数える
        self.assertIn("年間パスポートのご案内", st["skipped_samples"])
        self.assertEqual(len(st["rejected_samples"]["no_event_date"]), 2)
        diag = app.diagnose_source(st)
        self.assertEqual(diag["verdict"], "filtered_by_rules")
        self.assertIn("no_event_date", diag["reason"])


class RegistryDuplicateIntegration(unittest.TestCase):
    """本番台帳はオープンデータ施設一覧で拡張される。同一施設の二重登録で「複数会場」に誤判定しないこと。"""
    def prod_like(self):
        v = dict(app.VENUES)
        v["江戸川区球場"] = {"name": "江戸川区球場", "address": "東京都江戸川区西葛西7丁目2番1号", "latitude": 35.6587,
                         "longitude": 139.8610, "coordinate_quality": "tokyo_open_data"}
        v["江戸川球場"] = {"name": "オーエンススタジアム江戸川（江戸川区球場）", "address": "東京都江戸川区西葛西7丁目2番1号",
                        "coordinate_quality": "address_geocoding_required"}
        return v

    def test_same_facility_registered_twice_is_not_multi_venue(self):
        with patch.object(app, "VENUES", self.prod_like()):
            self.assertEqual(len(app.registered_venues_in_text("江戸川区球場")), 1)
            e = app.make_event("北小岩地区少年野球大会", SPAN, "江戸川区球場", "東京都江戸川区西葛西7丁目2番1号",
                               "https://www.edogawa-3field.jp/x/", "球場", category="区内スポーツ")
        self.assertFalse(e.multi_venue)
        self.assertIsNotNone(e.latitude)

    def test_genuinely_different_facilities_are_still_multi_venue(self):
        regs = app.registered_venues_in_text("中央図書館、小岩図書館、葛西図書館")
        self.assertEqual(len(regs), 3)
        d = app.detect_multi_venue_event("スタンプラリー", "中央図書館、小岩図書館", "", "")
        self.assertTrue(d[0])


class MultiVenueFalsePositiveIntegration(unittest.TestCase):
    """公開中の実イベント文面から再現: 問合せ先・主催者・関連リンクの施設名で「複数会場」に誤判定しない。"""
    def test_contact_facility_in_description_does_not_make_event_multi_venue(self):
        d = date(2026, 12, 4)
        e = app.make_event("「いつまでも動けるからだづくり」パネル展", (d, d), "グリーンパレス本館1階ロビー",
                           "江戸川区松島1丁目38番1号", "https://www.city.edogawa.tokyo.jp/event/08undopanelten.html", "区公式",
                           description="問合せ 鹿骨健康サポートセンター 電話:03-3678-8711 主催 江戸川区健康部健康サービス課")
        self.assertFalse(e.multi_venue)
        self.assertIsNotNone(e.latitude)
        self.assertTrue(e.address)

    def test_event_with_several_places_in_venue_field_is_still_multi_venue(self):
        d = date(2026, 12, 20)
        e = app.make_event("特産正月用花の展示即売会", (d, d), "区役所本庁舎前庭、船堀駅南口広場、JR小岩駅南口", "",
                           "https://example.invalid/e", "test", description="区内3会場で開催")
        self.assertTrue(e.multi_venue)
        self.assertIsNone(e.latitude)


class LocationCleaningUnit(unittest.TestCase):
    def test_trailing_fields_are_removed_from_location_text(self):
        self.assertEqual(app.clean_location_text("江戸川区臨海町2丁目地先 出演者(講師) NPO法人 社会動物環境整備協会 副理事長"),
                         "江戸川区臨海町2丁目地先")
        self.assertEqual(app.clean_location_text("〒133-0061 江戸川区篠崎町3丁目12番10号(篠崎ポニーランド隣) 開館時間 午前9時から午後5時 休館日 アカデミー"),
                         "〒133-0061 江戸川区篠崎町3丁目12番10号(篠崎ポニーランド隣)")
        self.assertEqual(app.clean_location_text("タワーホール船堀5階 小ホール"), "タワーホール船堀5階 小ホール")


def day_event(title, d, st, et, desc="", end=None):
    e = app.make_event(title, (d, end or d), *TOWER, "https://www.city.edogawa.tokyo.jp/event/x.html", "区公式",
                       start_time=st, end_time=et, description=desc)
    assert e is not None
    return e


class MultiDayTimedUnit(unittest.TestCase):
    """連日・複数回イベントの日別の時刻、休館日、最終日の早じまい、長期展示の扱い。"""

    def test_session_lines_keep_their_own_time_per_day(self):
        html = """<html><body><main><h1>外国人支援実践講座</h1>
        <h2>開催日時</h2>
        <p>2026年12月1日(火曜日)17時30分から19時30分</p>
        <p>2026年12月5日(土曜日)14時00分から16時00分</p>
        <p>2026年12月10日(木曜日)17時30分から19時30分</p>
        <h2>場所</h2><p>タワーホール船堀3階 産業振興センター</p></main></body></html>"""
        detail = app.extract_detail(html, "https://www.city.edogawa.tokyo.jp/event/x.html")
        times = {s["span"][0]: (s["start_time"], s["end_time"]) for s in detail["sessions"]}
        self.assertEqual(times[date(2026, 12, 1)], ("17:30", "19:30"))
        self.assertEqual(times[date(2026, 12, 5)], ("14:00", "16:00"))     # 公開中のicsでは17:30になっていた
        self.assertEqual(times[date(2026, 12, 10)], ("17:30", "19:30"))

    def test_each_day_time_note_fills_dateonly_session_lines(self):
        html = """<html><body><main><h1>初めてのパソコン教室</h1>
        <p>各日13時30分~16時30分に開催</p>
        <h2>開催日時</h2><p>2026年12月4日(金曜日)</p><p>2026年12月7日(月曜日)</p>
        <h2>場所</h2><p>中央くすのきカルチャーセンター</p></main></body></html>"""
        detail = app.extract_detail(html, "https://www.city.edogawa.tokyo.jp/event/pc.html")
        self.assertTrue(detail["sessions"])
        self.assertTrue(all((s["start_time"], s["end_time"]) == ("13:30", "16:30") for s in detail["sessions"]))

    def test_three_night_rakugo_with_different_times_stays_one_record_per_day(self):
        days = [(date(2026, 12, 9), "13:00", "15:00"), (date(2026, 12, 10), "10:00", "12:00"), (date(2026, 12, 11), "16:00", "18:00")]
        evs = [day_event("三夜連続落語会", d, a, b) for d, a, b in days]
        out = app.split_multiday_timed(evs)
        self.assertEqual([(e.start_date, e.start_time, e.end_time) for e in out],
                         [("2026-12-09", "13:00", "15:00"), ("2026-12-10", "10:00", "12:00"), ("2026-12-11", "16:00", "18:00")])
        self.assertEqual(len(set(app.assign_uids(app.merge_events(out)))), 3)

    def test_continuous_exhibition_is_split_per_day_with_last_day_early_close(self):
        e = day_event("書展", date(2026, 12, 11), "10:00", "17:00", "【日時】12月11日~13日10時~17時 ※13日は16時まで", end=date(2026, 12, 13))
        out = app.split_multiday_timed([e])
        self.assertEqual([(x.start_date, x.end_time) for x in out],
                         [("2026-12-11", "17:00"), ("2026-12-12", "17:00"), ("2026-12-13", "16:00")])

    def test_closed_weekday_is_skipped_and_holiday_exception_is_honored(self):
        # 2026-12-07 は月曜。祝日扱いは無いので休館。
        e = day_event("企画展", date(2026, 12, 5), "09:30", "17:00", "休館日:月曜日", end=date(2026, 12, 9))
        self.assertEqual([x.start_date for x in app.split_multiday_timed([e])],
                         ["2026-12-05", "2026-12-06", "2026-12-08", "2026-12-09"])
        # 2026-11-23(月)は祝日。「祝日の場合は開館」なら開館する。
        e2 = day_event("企画展", date(2026, 11, 28), "09:30", "17:00", "月曜休館（祝日の場合は開館）", end=date(2026, 11, 30))
        with patch.object(app, "TODAY", date(2026, 11, 20)):
            self.assertEqual(len(app.split_multiday_timed([e2])), 2)        # 11/28(土),11/29(日)。11/30(月)は休館
            e3 = day_event("企画展", date(2026, 11, 22), "09:30", "17:00", "月曜休館（祝日の場合は開館）", end=date(2026, 11, 24))
            self.assertIn("2026-11-23", [x.start_date for x in app.split_multiday_timed([e3])])

    def test_closure_date_range_is_skipped(self):
        e = day_event("春の七草展", date(2026, 12, 27), "09:00", "17:00", "【休館日】12月29日(火曜日)~1月3日(日曜日)", end=date(2026, 12, 31))
        with patch.object(app, "TODAY", date(2026, 12, 20)):
            self.assertEqual([x.start_date for x in app.split_multiday_timed([e])], ["2026-12-27", "2026-12-28"])

    def test_long_period_becomes_all_day_record_with_hours_in_description(self):
        e = day_event("企画展", date(2026, 12, 12), "09:30", "17:00", "休館日:月曜日", end=date(2027, 3, 14))
        out = app.split_multiday_timed([e])
        self.assertEqual(len(out), 1)
        self.assertIsNone(out[0].start_time)
        self.assertTrue(out[0].description.startswith("【開催時間】09:30〜17:00"))
        self.assertIn("毎週月曜日", out[0].description)
        self.assertIn("DTSTART;VALUE=DATE:20261212", app.build_ics(out))

    def test_single_day_early_close_note_is_applied(self):
        e = day_event("書展", date(2026, 12, 13), "10:00", "17:00", "※13日日は16時まで")
        self.assertEqual(app.split_multiday_timed([e])[0].end_time, "16:00")

    def test_past_days_are_dropped_from_expansion(self):
        e = day_event("企画展", date(2026, 11, 24), "10:00", "17:00", "", end=date(2026, 11, 28))
        self.assertEqual([x.start_date for x in app.split_multiday_timed([e])], ["2026-11-26", "2026-11-27", "2026-11-28"])


PAGE = """<html><head><meta property="og:image" content="https://www.city.edogawa.tokyo.jp/shared/site_rn/images/sns/logo.png"></head>
<body><main><h1>「いつまでも動けるからだづくり」パネル展</h1>
<img src="https://www.city.edogawa.tokyo.jp/shared/images/icon/sdgs3.png" alt="3.すべての人に健康と福祉を">
<p>元気に過ごすためのパネル展です。</p>
%s
<h2>開催日時</h2><p>2026年12月3日(木曜日)9時00分から16時00分</p>
<h2>場所</h2><p>グリーンパレス本館1階ロビー</p></main></body></html>"""


class ImageSelectionUnit(unittest.TestCase):
    URL = "https://www.city.edogawa.tokyo.jp/event/08undopanelten.html"

    def image(self, body_imgs):
        return app.extract_detail(PAGE % body_imgs, self.URL)["image_url"]

    def test_body_image_beats_site_logo_in_og_image(self):
        self.assertEqual(self.image('<img src="/images/75056/r7tenjifuukei.jpg" alt="令和7年度展示風景">'),
                         "https://www.city.edogawa.tokyo.jp/images/75056/r7tenjifuukei.jpg")

    def test_site_logo_is_never_used_when_page_has_no_own_image(self):
        self.assertIsNone(self.image(""))

    def test_qr_and_tiny_and_chrome_images_are_skipped_cms_image_is_preferred(self):
        body = ('<img src="/images/75056/qr.png" alt="QRコード"><img src="/images/75056/dot.png" width="20" height="20">'
                '<img src="/shared/site_rn/images/main/sns_line.png"><img src="/other/photo.jpg" alt="写真">'
                '<img src="/images/75056/flyer.jpg" alt="チラシ">')
        self.assertEqual(self.image(body), "https://www.city.edogawa.tokyo.jp/images/75056/flyer.jpg")

    def test_real_og_image_is_used_when_body_has_none(self):
        html = ('<html><head><meta property="og:image" content="https://example.jp/files/ev.jpg"></head>'
                '<body><main><h1>講座</h1><h2>開催日時</h2><p>2026年12月3日 10時00分から11時00分</p></main></body></html>')
        self.assertEqual(app.extract_detail(html, "https://example.jp/e/1")["image_url"], "https://example.jp/files/ev.jpg")

    def test_logo_never_reaches_ics_or_json(self):
        e = app.make_event("パネル展", SPAN, *TOWER, "https://www.city.edogawa.tokyo.jp/event/x.html", "区公式",
                           image_url="https://www.city.edogawa.tokyo.jp/shared/site_rn/images/sns/logo.png")
        self.assertIsNone(e.image_url)
        unfold = lambda ics: ics.replace("\r\n ", "")   # icsは75文字で折り返されるため展開して比較
        self.assertNotIn("logo.png", unfold(app.build_ics([e])))
        e2 = app.make_event("パネル展", SPAN, *TOWER, "https://www.city.edogawa.tokyo.jp/event/y.html", "区公式",
                            image_url="https://www.city.edogawa.tokyo.jp/images/75056/r7tenjifuukei.jpg")
        self.assertIn("IMAGE;VALUE=URI;DISPLAY=BADGE:https://www.city.edogawa.tokyo.jp/images/75056/r7tenjifuukei.jpg", unfold(app.build_ics([e2])))


ECO_PAGE = """<html><head><title>法大生と探検！自然の宝探し</title></head><body>
<header><a href="/"><img src="https://edogawa-ecocenter.jp/img/brand.png" alt="認定NPO法人 えどがわエコセンター"></a></header>
<div class="contents"><h2>法大生と探検！自然の宝探し</h2>
<img src="https://edogawa-ecocenter.jp/files/open/event/6af5753011g55t8p1wtti_image.jpg" alt="関連画像"><p>日付 2026年12月06日</p></div>
<div class="footer"><a href="/"><img src="https://edogawa-ecocenter.jp/img/brand.png"></a>
<a href="https://x.com/ecocenter00"><img src="https://edogawa-ecocenter.jp/img/banner_x.png" alt="X公式アカウント"></a>
<a href="https://lin.ee/x"><img src="https://scdn.line-apps.com/n/line_add_friends/btn/ja.png" alt="友だち追加"></a></div></body></html>"""


class ImageBackfillIntegration(unittest.TestCase):
    def test_ecocenter_detail_image_ignores_brand_banner_and_line_button(self):
        with patch.object(app, "fetch_text", return_value=(ECO_PAGE, OK_META)):
            self.assertEqual(app.fetch_image_for_page("https://edogawa-ecocenter.jp/event/detail/1391/"),
                             "https://edogawa-ecocenter.jp/files/open/event/6af5753011g55t8p1wtti_image.jpg")

    def test_backfill_fills_only_imageless_events_and_skips_feeds_and_pdfs(self):
        a = ev("自然の宝探し", "https://edogawa-ecocenter.jp/event/detail/1391/")
        b = ev("既に画像あり", "https://example.jp/b", source="x")
        b.image_url = "https://example.jp/b.jpg"
        c = ev("PDFのみ", "https://example.jp/flyer.pdf", source="y")
        d = ev("CSV配信", app.CITY_EVENT_CSV, source="z", venue=CITYHALL)
        calls = []

        def fake(url, timeout=15, **kw):
            calls.append(url)
            return ECO_PAGE, OK_META
        with patch.object(app, "fetch_text", side_effect=fake):
            stats = app.backfill_images([a, b, c, d])
        self.assertEqual(calls, ["https://edogawa-ecocenter.jp/event/detail/1391/"])
        self.assertEqual(stats, {"attempted": 1, "pages_with_image": 1, "events_filled": 1})
        self.assertTrue(a.image_url.endswith("6af5753011g55t8p1wtti_image.jpg"))
        self.assertEqual(b.image_url, "https://example.jp/b.jpg")
        self.assertIsNone(c.image_url)

    def test_backfill_failure_does_not_break_events(self):
        a = ev("自然の宝探し", "https://edogawa-ecocenter.jp/event/detail/1391/")
        with patch.object(app, "fetch_text", side_effect=RuntimeError("boom")):
            self.assertEqual(app.backfill_images([a])["events_filled"], 0)
        self.assertIsNone(a.image_url)

    def test_city_page_with_cms_image_matches_reported_cases(self):
        html = ('<html><head><meta property="og:image" content="https://www.city.edogawa.tokyo.jp/shared/site_rn/images/sns/logo.png"></head><body><main>'
                '<h1>個別のリハビリ・運動相談</h1><img src="/shared/images/icon/sdgs3.png" alt="3.すべての人に健康と福祉を">'
                '<img src="/images/68925/minnadekintore.jpg" alt="みんなで筋トレロゴマーク"></main></body></html>')
        self.assertEqual(app.extract_detail(html, "https://www.city.edogawa.tokyo.jp/event/08undosodan6.html")["image_url"],
                         "https://www.city.edogawa.tokyo.jp/images/68925/minnadekintore.jpg")


class PeriodWithSubEventTimesUnit(unittest.TestCase):
    """公開中のパネル展ページの構造: 期間行(12時〜15時は初日/最終日の端点)＋内容欄の別行事の時刻。"""
    HTML = """<html><body><main><h1>パネル展</h1><h2>開催日時</h2>
    <ul><li>2026年11月30日（月曜日）12時00分から2026年12月11日（金曜日）15時00分</li></ul>
    <h2>場所</h2><p>グリーンパレス本館1階ロビー</p><h2>住所</h2><p>江戸川区松島1丁目38番1号</p>
    <h2>内容</h2><p>2026年12月3日（木曜日）9時00分から16時00分</p></main></body></html>"""

    def test_period_row_has_no_daily_hours_and_is_not_expanded_with_subevent_times(self):
        d = app.extract_detail(self.HTML, "https://www.city.edogawa.tokyo.jp/event/08undopanelten.html")
        sessions = {x["span"]: x for x in d["sessions"]}
        period = sessions[(date(2026, 11, 30), date(2026, 12, 11))]
        self.assertEqual((period["start_time"], period["end_time"]), (None, None))
        sub = sessions[(date(2026, 12, 3), date(2026, 12, 3))]
        self.assertEqual((sub["start_time"], sub["end_time"]), ("09:00", "16:00"))

    def test_city_calendar_makes_one_all_day_period_event_not_twelve_timed_days(self):
        d = app.extract_detail(self.HTML, "https://www.city.edogawa.tokyo.jp/event/08undopanelten.html")
        cal = ('<html><body><table><tr><td><a href="/event/08undopanelten.html">パネル展</a></td></tr></table></body></html>')
        with patch.object(app, "fetch_text", return_value=(cal, OK_META)), \
             patch.object(app, "fetch_detail_job", side_effect=lambda it: (it, {**d, "http_status": 200, "bytes": 900})):
            events, _st = app.parse_city_calendar(months=1)
        by_start = {e.start_date: e for e in events}
        period = by_start["2026-11-30"]
        self.assertEqual((period.start_date, period.end_date, period.start_time, period.end_time),
                         ("2026-11-30", "2026-12-11", None, None))          # 終日の期間イベント
        self.assertEqual((by_start["2026-12-03"].start_time, by_start["2026-12-03"].end_time), ("09:00", "16:00"))


class StadiumIntegration(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(stadium, "CACHE_FILE", Path(tempfile.mkdtemp()) / "cache.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_without_api_key_is_not_configured(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            events, st = stadium.collect_stadium_events(app)
        self.assertEqual((events, st["status"]), ([], "not_configured"))
        self.assertEqual(app.diagnose_source(st)["verdict"], "not_configured")

    @staticmethod
    def venues_without_coordinates():
        """本番で更新される edogawa_venues.json に依存しないよう、球場だけの最小台帳（座標なし）で検証する。"""
        return {"球場": {"name": "オーエンススタジアム江戸川（江戸川区球場）", "address": "東京都江戸川区西葛西7丁目2番1号",
                      "coordinate_quality": "address_geocoding_required"}}

    def test_geocode_failure_is_reported_as_such_not_as_generic_validation_error(self):
        """球場は座標未登録(address_geocoding_required)のため、ジオコーディング失敗で全イベントが落ちる。"""
        page = {"title": "令和8年12月", "url": "https://www.edogawa-3field.jp/baseball/taikaiguid/2026-12/", "year": "2026", "month": "12"}
        rows = {"events": [{"date": "2026-12-05", "title": "第1試合 A対B", "kind": "event"}]}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client"), \
             patch.object(stadium, "_get", return_value=MagicMock(text="<html></html>")), \
             patch.object(stadium, "_discover_month_pages", return_value=[page]), \
             patch.object(stadium, "_assets_for_page", return_value=[("https://x/i.png", b"x", "image/png")]), \
             patch.object(stadium, "_gemini_extract", return_value=rows), \
             patch.object(app, "geocode_edogawa_location", return_value=(None, None, None)), \
             patch.object(app, "VENUES", self.venues_without_coordinates()), \
             patch.object(stadium, "RAW_OUTPUT", Path(tempfile.mkdtemp()) / "raw.json"):
            events, st = stadium.collect_stadium_events(app)
        self.assertEqual(events, [])
        self.assertEqual(st["months"][0]["rejected"], {"geocode_failed_or_out_of_bounds": 1})

    def test_same_day_multiple_games_survive_merge_and_rejections_have_reasons(self):
        page = {"title": "令和8年12月", "url": "https://www.edogawa-3field.jp/baseball/taikaiguid/2026-12/", "year": "2026", "month": "12"}
        rows = {"events": [
            {"date": "2026-12-05", "title": "第1試合 A対B", "kind": "event"},
            {"date": "2026-12-05", "title": "第2試合 C対D", "kind": "event"},
            {"date": "2026-12-06", "title": "施設点検", "kind": "maintenance"},
            {"date": "2026-12-07", "title": "曜日違い", "kind": "event", "weekday": "日"},   # 12/7は月曜
            {"date": "2026-12-08", "title": "低信頼", "kind": "event", "confidence": 0.5},
            {"date": "2026-11-30", "title": "対象月外の誤読", "kind": "event"},  # Geminiの誤読を想定
        ]}
        resp = MagicMock(text="<html></html>")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client"), \
             patch.object(stadium, "_get", return_value=resp), patch.object(stadium, "_discover_month_pages", return_value=[page]), \
             patch.object(stadium, "_assets_for_page", return_value=[("https://x/img.png", b"x", "image/png")]), \
             patch.object(stadium, "_gemini_extract", return_value=rows), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.656, 139.867, "test")), \
             patch.object(stadium, "RAW_OUTPUT", Path(tempfile.mkdtemp()) / "raw.json"):
            events, st = stadium.collect_stadium_events(app)
        self.assertEqual(len(events), 3)
        self.assertEqual(st["months"][0]["rejected"], {"date_outside_target_month": 1, "weekday_mismatch": 1, "low_confidence": 1})
        merged = app.merge_events(events)
        self.assertEqual(len(merged), 3)                                    # 同日2試合が1件に潰れない
        self.assertEqual(len(set(app.assign_uids(merged))), 3)


class StadiumHardeningIntegration(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(stadium, "CACHE_FILE", Path(tempfile.mkdtemp()) / "cache.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    PAGE = """<html><body><header><img src="/img/logo.png"></header><main>
    <a href="/reserve/"><img src="/images/btn_yoyaku.png"></a><img src="/images/menu_btn3.png">
    <img src="/upload/2026_12_schedule.png" alt="12月大会等予定表"><a href="/upload/2026_12_detail.pdf">詳細PDF</a>
    </main><footer><img src="/img/bnr_facebook.png"></footer></body></html>"""

    def test_decorative_images_are_not_sent_to_gemini(self):
        resp = MagicMock(content=b"x" * 200, headers={"Content-Type": "image/png"})
        with patch.object(stadium, "_get", return_value=resp):
            urls = [a[0] for a in stadium._assets_for_page(self.PAGE, "https://www.edogawa-3field.jp/baseball/taikaiguid/2026-12/")]
        self.assertEqual(urls, ["https://www.edogawa-3field.jp/upload/2026_12_schedule.png",
                                "https://www.edogawa-3field.jp/upload/2026_12_detail.pdf"])

    def test_asset_count_is_capped(self):
        imgs = "".join(f'<img src="/upload/p{i}.png">' for i in range(20))
        resp = MagicMock(content=b"x" * 200, headers={"Content-Type": "image/png"})
        with patch.object(stadium, "_get", return_value=resp):
            self.assertEqual(len(stadium._assets_for_page(f"<html><body><main>{imgs}</main></body></html>", "https://e.jp/")),
                             stadium.MAX_ASSETS_PER_PAGE)

    def test_schema_asks_for_weekday_and_confidence_so_the_validation_can_work(self):
        props = stadium.EVENT_SCHEMA["properties"]["events"]["items"]
        self.assertIn("weekday", props["properties"]); self.assertIn("confidence", props["properties"])
        self.assertIn("weekday", props["required"]); self.assertIn("confidence", props["required"])

    def test_raw_gemini_output_is_saved_for_inspection(self):
        page = {"title": "令和8年12月", "url": "https://www.edogawa-3field.jp/baseball/taikaiguid/2026-12/", "year": "2026", "month": "12"}
        rows = {"events": [{"date": "2026-12-05", "title": "第1試合 A対B", "kind": "event", "weekday": "土", "confidence": 0.95}]}
        raw = Path(tempfile.mkdtemp()) / "raw.json"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client"), \
             patch.object(stadium, "_get", return_value=MagicMock(text="<html></html>")), \
             patch.object(stadium, "_discover_month_pages", return_value=[page]), \
             patch.object(stadium, "_assets_for_page", return_value=[("https://x/i.png", b"x", "image/png")]), \
             patch.object(stadium, "_gemini_extract", return_value=rows), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.656, 139.867, "test")), \
             patch.object(stadium, "RAW_OUTPUT", raw):
            events, st = stadium.collect_stadium_events(app)
        self.assertEqual(len(events), 1)                                  # 2026-12-05は土曜日。曜日検証を通過
        saved = json.loads(raw.read_text(encoding="utf-8"))
        self.assertEqual(saved["2026-12"]["gemini"], rows)
        self.assertEqual(st["months"][0]["extracted"], 1)
        self.assertIn("2026-12-05 第1試合 A対B", st["months"][0]["sample"])


INDEX_NOV_ONLY = """<html><body><main>
<h1><a href="/baseball/taikaiguid/2026nov/">2026(令和8)年　11月　大会等予定表</a></h1><p>2026年10月3日 掲載記事</p>
<img src="/wp-content/uploads/2026/10/slide51.jpg">
<h1><a href="/baseball/taikaiguid/venus/">ヴィーナスリーグ公式戦・試合概要</a></h1><p>2026年6月1日 掲載記事</p><p>6月13日に5試合が行われます。</p>
</main></body></html>"""

INDEX_WITH_POST = """<html><body><main>
<h1><a href="/baseball/taikaiguid/2026nov/">2026(令和8)年　11月　大会等予定表</a></h1><p>2026年10月3日 掲載記事</p>
<h1><a href="/baseball/taikaiguid/cup/">冬季大会のお知らせ</a></h1><p>2026年11月20日 掲載記事</p>
<p>来週の日曜10時から冬季大会の決勝戦を行います。</p>
<h1><a href="/baseball/taikaiguid/old/">昔の告知</a></h1><p>2025年3月26日 掲載記事</p><p>4月1日に開催</p>
</main></body></html>"""


class StadiumScheduleStateIntegration(unittest.TestCase):
    """12/1時点の実サイト: 最新の月間予定表は11月分のみ（12月分は未公開）。"""
    def setUp(self):
        patcher = patch.object(stadium, "CACHE_FILE", Path(tempfile.mkdtemp()) / "cache.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_collect(self, index_html, today, client_text=None, extra=None):
        resp = MagicMock(text=index_html, content=b"x" * 200, headers={"Content-Type": "image/jpeg"})
        client = MagicMock()
        if client_text is not None:
            client.models.generate_content.return_value = MagicMock(text=client_text)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client", return_value=client), \
             patch.object(stadium, "_get", return_value=resp), patch.object(app, "TODAY", today), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.656, 139.867, "test")), \
             patch.object(stadium, "RAW_OUTPUT", Path(tempfile.mkdtemp()) / "raw.json"):
            events, st = stadium.collect_stadium_events(app)
        return events, st, client

    def test_no_current_or_future_month_page_is_reported_as_not_published_yet_not_as_error(self):
        index = INDEX_NOV_ONLY.replace("2026年6月1日", "2025年6月1日")      # 古い告知記事は対象外
        events, st, client = self.run_collect(index, date(2026, 12, 1))
        self.assertEqual(events, [])
        self.assertEqual(st["status"], "no_schedule_yet")
        self.assertEqual(st["latest_published_month"], "2026-11")
        self.assertIn("まだ公開されていません", st["note"])
        client.models.generate_content.assert_not_called()                # 無駄なAPI呼び出しをしない
        self.assertEqual(app.diagnose_source(st)["verdict"], "no_schedule_yet")

    def test_same_assets_are_not_sent_to_gemini_again(self):
        rows = json.dumps({"events": [{"date": "2026-11-28", "title": "決勝戦", "start_time": "10:00", "end_time": "",
                                       "kind": "event", "notes": "", "weekday": "土", "confidence": 0.9}]})
        e1, st1, c1 = self.run_collect(INDEX_NOV_ONLY, date(2026, 11, 26), rows)
        self.assertEqual(c1.models.generate_content.call_count, 1)
        self.assertEqual(st1["months"][0]["cache"], "miss")
        e2, st2, c2 = self.run_collect(INDEX_NOV_ONLY, date(2026, 11, 26), rows)
        self.assertEqual(c2.models.generate_content.call_count, 0)         # 2回目はキャッシュ
        self.assertEqual(st2["months"][0]["cache"], "hit")
        self.assertEqual(len(e2), 1)

    def test_recent_text_post_with_relative_date_is_resolved_by_gemini_and_validated(self):
        # 掲載日2026-11-20(金)の「来週の日曜」= 2026-11-29(日)。曜日と整合しない読取りは除外される。
        rows = json.dumps({"events": [
            {"date": "2026-11-29", "title": "冬季大会 決勝戦", "start_time": "10:00", "end_time": "", "kind": "event",
             "notes": "", "weekday": "日", "confidence": 0.9},
            {"date": "2026-11-28", "title": "誤読", "start_time": "", "end_time": "", "kind": "event",
             "notes": "", "weekday": "日", "confidence": 0.9}]})
        posts = stadium._discover_posts(INDEX_WITH_POST, type("A", (), {"TODAY": date(2026, 11, 26), "norm": staticmethod(app.norm)}))
        self.assertEqual([p["title"] for p in posts], ["冬季大会のお知らせ"])   # 月間予定表・古い記事は除く
        self.assertEqual(posts[0]["posted"], "2026-11-20")
        index = INDEX_WITH_POST.replace('<a href="/baseball/taikaiguid/2026nov/">2026(令和8)年　11月　大会等予定表</a>', "お知らせ一覧")
        events, st, client = self.run_collect(index, date(2026, 11, 26), rows)
        self.assertEqual([(e.start_date, e.start_time) for e in events], [("2026-11-29", "10:00")])
        self.assertEqual(st["posts"][0]["rejected"], {"weekday_mismatch": 1})
        prompt = client.models.generate_content.call_args.kwargs["contents"][0]
        self.assertIn("掲載日は2026-11-20", prompt)                         # 相対日付の基準日を渡している


class TsuruokaImageUnit(unittest.TestCase):
    def test_x_icon_from_og_image_is_not_used_for_tsuruoka_events(self):
        html = """<html><head><meta property="og:image" content="https://www.city.tsuruoka.lg.jp/shared/images/x_icon.png"></head>
        <body><h1>鶴岡市観光物産展</h1><p>2026年12月3日・12月4日 西葛西駅南口広場</p></body></html>"""
        with patch.object(app, "fetch_text", return_value=(html, {"http_status": 200})), \
             patch.object(app, "lookup_venue", return_value={"address": "東京都江戸川区西葛西6丁目", "latitude": 35.664, "longitude": 139.859}), \
             patch.object(app, "TODAY", date(2026, 11, 27)):
            events, _ = app.parse_tsuruoka_source()
        self.assertTrue(events)
        # v3.2.28: X(tw.gif)アイコンは使わず、利用者撮影の物産展写真を使う
        self.assertTrue(all(e.image_url == app.TSURUOKA_IMAGE_URL for e in events))

    def test_social_share_icons_are_site_chrome(self):
        for url in ("https://e.jp/img/icon_x.png", "https://e.jp/img/twitter.png", "https://e.jp/img/share_facebook.png",
                    "https://e.jp/img/x_icon.png"):
            self.assertTrue(app.is_site_chrome_image(url), url)
        self.assertFalse(app.is_site_chrome_image("https://e.jp/images/75056/shared-photo.jpg"))


class LogDrivenDiagnosticsUnit(unittest.TestCase):
    """本番ログ(2026-12-01)で見えた状況の診断: 東京都CSV111件が全て no_title_or_date、施設サイトが no_event_date。"""
    def test_csv_no_title_or_date_keeps_row_samples_and_column_mapping(self):
        text = CSV_HEAD + "13,東京都,江戸川区,,不明,,,,タワーホール船堀,船堀4丁目1番1号,35.68,139.86,,,説明\n"
        with patch.object(app, "fetch_text", return_value=(text, OK_META)):
            _, st = app.parse_csv_source("https://example.jp/e.csv", "テストCSV")
        self.assertEqual(st["rejected"], {"no_title_or_date": 1})
        sample = st["row_samples"]["no_title_or_date"][0]
        self.assertEqual((sample["title"], sample["start_raw"]), ("", "不明"))
        self.assertEqual(sample["title_col"], "イベント名")

    def test_year_less_dates_are_reported_separately_from_no_date(self):
        self.assertEqual(app.no_date_reason("12月5日(土)10時から開催"), "date_without_year")
        self.assertEqual(app.no_date_reason("12/5 開催"), "date_without_year")
        self.assertEqual(app.no_date_reason("開催のお知らせ"), "no_event_date")
        self.assertEqual(app.no_date_reason("2026年11月28日 掲載"), "no_event_date")      # 年付き(掲載日)は年なし扱いにしない

    def test_tls_fallback_tries_next_profile_and_reports_all_errors(self):
        import requests as rq
        calls = []

        def fake_get(self, url, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise rq.exceptions.SSLError("handshake failure")
            resp = MagicMock(content=b"abc", status_code=200, apparent_encoding="utf-8", text="ok")
            resp.raise_for_status = lambda: None
            return resp
        with patch.object(rq.Session, "get", fake_get):
            self.assertEqual(app.fetch_library_tls12("https://www.library.city.edogawa.tokyo.jp/x"), ("ok", 3, 200))
        self.assertEqual(app.fetch_library_tls12.last_profile, app.TLS_FALLBACK_PROFILES[1][0])
        with patch.object(rq.Session, "get", side_effect=rq.exceptions.SSLError("handshake failure")):
            with self.assertRaises(RuntimeError) as cm:
                app.fetch_library_tls12("https://www.library.city.edogawa.tokyo.jp/x")
        self.assertIn("TLS1.2/seclevel1", str(cm.exception)); self.assertIn("TLS1.0+/seclevel0/legacy", str(cm.exception))


# ---------------------------------------------------------------- 結合: FATAL判定
class PrimaryHealthIntegration(unittest.TestCase):
    CATALOG = {"東京都OpenData公共施設一覧CSV": {"status": "ok", "accepted": 500, "headers": ["a"], "candidate_rows": 500}}

    def health(self, sources, events):
        return app.evaluate_primary_health({"sources": {**self.CATALOG, **sources}}, events, 12)

    def test_venue_catalog_csv_does_not_count_as_primary_event_source(self):
        h = self.health({"江戸川区イベントカレンダーCSV": {"status": "failed", "error": "timeout", "accepted": 0},
                         "東京都OpenData江戸川区イベント一覧CSV": {"status": "zero_valid_rows", "candidate_rows": 111, "accepted": 0,
                                                       "headers": ["a"], "rejected": {"past_event": 111}},
                         "江戸川区公式イベントカレンダー": {"status": "calendar_fetch_failed", "accepted": 0,
                                                    "calendar_months_successful": 0, "calendar_months_requested": 12}},
                        [ev("x", "https://e.jp/a")])
        self.assertTrue(h["fatal"])
        self.assertFalse(h["recognized_event_csv"])          # 旧実装は会場カタログCSVで True になっていた
        self.assertIn("no_primary_event", h["failed_conditions"][0])
        self.assertEqual(h["per_source"]["江戸川区イベントカレンダーCSV"]["verdict"], "communication_failed")
        self.assertNotIn("東京都OpenData江戸川区イベント一覧CSV", h["per_source"])    # 日付が無いデータのため一次取得元から外した

    def test_any_one_primary_source_with_events_is_enough(self):
        h = self.health({"江戸川区公式イベントカレンダー": {"status": "ok", "accepted": 40,
                         "calendar_months_successful": 12, "calendar_months_requested": 12}}, [ev("x", "https://e.jp/a")])
        self.assertFalse(h["fatal"])
        self.assertTrue(h["calendar_healthy"])

    def test_no_events_is_fatal(self):
        self.assertIn("no_events", self.health({}, [])["failed_conditions"][0])


# ---------------------------------------------------------------- システム: main() をオフライン実行
class SystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.patches = [patch.object(app, n, self.tmp / f) for n, f in (
            ("OUTPUT_ICS", "edogawa_events.ics"), ("OUTPUT_JSON", "edogawa_events.json"),
            ("OUTPUT_STATUS", "source_status.json"), ("OUTPUT_FAILED_STATUS", "source_status_failed.json"),
            ("VENUES_FILE", "venues.json"), ("GEOCODE_CACHE_FILE", "geo.json"),
            ("MANUAL_EVENTS_FILE", "manual_events.json"))]   # v3.2.34: 手入力イベントは無い前提
        for p in self.patches: p.start()
        app._FETCH_CACHE.clear()
        self.offline = patch.object(app.SESSION, "get", side_effect=app.requests.exceptions.ConnectionError("offline"))
        self.offline.start()
        self.env = patch.dict(os.environ, {"GEMINI_API_KEY": ""}); self.env.start()

    def tearDown(self):
        for p in (*self.patches, self.offline, self.env): p.stop()

    def router(self, mapping):
        def fake(url, params=None, timeout=15):
            if url in mapping:
                body = mapping[url]
                return body, {**OK_META, "url": url, "bytes": len(body)}
            return None, {"url": url, "http_status": None, "bytes": 0, "error": "ConnectionError: offline", "attempts": 2}
        return fake

    def run_main(self, mapping):
        with patch.object(app, "fetch_text", side_effect=self.router(mapping)), patch.object(sys, "argv", ["x", "--months", "1"]):
            return app.main()

    def test_system_publish_with_one_healthy_primary_and_one_benign_zero(self):
        city = CSV_HEAD + csv_row("冬の講座", "2026-12-12", url="https://example.jp/e/1") \
                        + csv_row("冬の講座", "2026-12-12", url="https://example.jp/e/1", et="12:00") \
                        + csv_row("夜の講座", "2026-12-13", url="https://example.jp/e/2")
        tokyo = CSV_HEAD + "".join(csv_row(f"過去{i}", f"2026-10-0{i+1}") for i in range(4))
        self.assertEqual(self.run_main({app.CITY_EVENT_CSV: city, app.TOKYO_EVENT_CSV: tokyo}), 0)
        ics = (self.tmp / "edogawa_events.ics").read_text(encoding="utf-8")
        status = json.loads((self.tmp / "source_status.json").read_text(encoding="utf-8"))
        data = json.loads((self.tmp / "edogawa_events.json").read_text(encoding="utf-8"))
        uids = [x[4:] for x in ics.splitlines() if x.startswith("UID:")]
        self.assertEqual(ics.count("BEGIN:VEVENT"), 2)                      # 同URL・同開始は1件に統合
        self.assertEqual(len(uids), len(set(uids)))
        self.assertEqual(status["quality_audit"]["duplicate_uid_count"], 0)
        self.assertEqual(status["execution_id"], data["execution_id"])
        self.assertIn(f"X-EDOGAWA-EXECUTION-ID:{status['execution_id']}", ics)
        sources = status["sources"]
        self.assertEqual(sources["東京都OpenData江戸川区イベント一覧CSV"]["diagnosis"]["verdict"], "retired")
        self.assertEqual(sources["江戸川区公式イベントカレンダー"]["diagnosis"]["verdict"], "communication_failed")
        self.assertEqual(sources["江戸川区立図書館"]["diagnosis"]["verdict"], "communication_failed")
        self.assertFalse(status["primary_source_health"]["fatal"])
        self.assertFalse((self.tmp / "source_status_failed.json").exists())

    def test_system_fatal_when_every_primary_source_is_down_and_previous_output_is_kept(self):
        sentinel = self.tmp / "edogawa_events.ics"; sentinel.write_text("PREVIOUS", encoding="utf-8")
        with self.assertRaises(RuntimeError) as cm:
            self.run_main({})
        msg = str(cm.exception)
        self.assertIn("no_primary_event", msg); self.assertIn("no_events", msg)
        self.assertIn("江戸川区イベントカレンダーCSV=communication_failed", msg)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "PREVIOUS")     # 公開中の成果物は保持
        failed = json.loads((self.tmp / "source_status_failed.json").read_text(encoding="utf-8"))
        self.assertTrue(failed["primary_source_health"]["fatal"])

    def test_system_fatal_when_primary_csv_is_reachable_but_every_row_is_filtered(self):
        city = CSV_HEAD + "".join(csv_row(f"過去{i}", f"2026-10-0{i+1}") for i in range(3))
        with self.assertRaises(RuntimeError) as cm:
            self.run_main({app.CITY_EVENT_CSV: city})
        self.assertIn("江戸川区イベントカレンダーCSV=no_upcoming_or_duplicate", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
