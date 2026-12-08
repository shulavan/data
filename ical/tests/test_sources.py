"""取得元ごとの読み取り（区公式・各施設サイト・Gemini・AI資料など）

元のファイル: test_v3_2_19_sources.py, test_v3_2_21.py, test_v3_2_22.py, test_v3_2_25.py, test_v3_2_28.py, test_edogawa_stadium_gemini.py（v3.2.35 で1つにまとめました。中身は同じです）
実行方法: python -m unittest discover -s tests -t . -v
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ======================================================================
# test_v3_2_19_sources.py
# ======================================================================
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app


class FakeResponse:
    def __init__(self, content):
        self.content = content
        self.status_code = 200
        self.headers = {"Content-Type": "application/pdf"}
    def raise_for_status(self):
        return None


class V3219SourceRegressionTests(unittest.TestCase):
    def test_version_and_prodid(self):
        self.assertRegex(app.APP_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"PRODID:-//Edogawa Ward Events//JP v{app.APP_VERSION}//EN", app.build_ics([]))

    def test_annual_page_monitor_does_not_invent_exact_dates(self):
        html = '''<html><body><main><h1>区内の主なイベント</h1>
        <a href="/event/flower.html">花の祭典（5月上旬）</a>
        <a href="/event/fireworks.html">江戸川区花火大会（8月上旬）</a>
        </main></body></html>'''
        with patch.object(app, "fetch_text", return_value=(html, {"http_status": 200, "bytes": len(html)})):
            status = app.monitor_annual_events_page()
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["accepted"], 0)
        self.assertEqual(status["seasonal_only_links"], 2)

    def test_bulletin_pdf_accepts_only_explicit_registered_venue_block(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_textbox((40, 40, 560, 220),
            "第56回松島土曜寄席\n【日時】2026年12月19日土14時から16時30分\n【場所】タワーホール船堀\n【定員】30人（申込順）",
            fontname="japan", fontsize=11)
        payload = doc.tobytes()
        doc.close()
        with patch.object(app, "SESSION") as session:
            session.get.return_value = FakeResponse(payload)
            events, status = app.parse_bulletin_pdf()
        self.assertEqual(status["status"], "ok")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].title, "第56回松島土曜寄席")
        self.assertEqual(events[0].venue, "タワーホール船堀")

    def test_bulletin_pdf_does_not_accept_unknown_venue(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_textbox((40, 40, 560, 220),
            "地域イベント体験会\n【日時】2026年12月19日土14時から16時\n【場所】住所不明の特設会場\n【定員】30人",
            fontname="japan", fontsize=11)
        payload = doc.tobytes()
        doc.close()
        with patch.object(app, "SESSION") as session:
            session.get.return_value = FakeResponse(payload)
            events, status = app.parse_bulletin_pdf()
        self.assertEqual(events, [])
        self.assertGreater(status["rejected"].get("pdf_venue_unregistered_or_ambiguous", 0), 0)

    def test_pdf_year_era_normalization_for_reiwa_nine(self):
        import re
        text = "令和8年12月号 9年1月23日"
        text = app.era_to_western(text)
        text = re.sub(r"(?<!\d)([1-9])年(?=\s*\d{1,2}月)",
                      lambda m: f"{2018 + int(m.group(1))}年", text)
        self.assertIn("2027年1月23日", text)

    def test_bulletin_pdf_groups_separate_title_and_body_blocks_by_card(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        # The real PDF draws each event as a card. Its title strip and body are
        # separate PDF text blocks, unlike the old one-textbox fixture.
        page.draw_rect(fitz.Rect(25, 25, 285, 205), color=(0, 0.6, 0.9), width=1)
        page.insert_textbox(fitz.Rect(35, 35, 275, 65),
            "第23回 師 鈴木春朝先生とともに歩む 一心会書展", fontname="japan", fontsize=10)
        page.insert_textbox(fitz.Rect(35, 75, 275, 195),
            "臨書の大作と『旅』をテーマにした作品を展示します。\n"
            "【日時】12月11日金～13日日10時～17時\n"
            "【場所】タワーホール船堀1階展示ホール1・2\n"
            "【後援主管部署】文化振興係", fontname="japan", fontsize=10)
        payload = doc.tobytes(); doc.close()
        with patch.object(app, "SESSION") as session:
            session.get.return_value = FakeResponse(payload)
            events, status = app.parse_bulletin_pdf()
        self.assertEqual(len(events), 1)
        self.assertIn("一心会書展", events[0].title)
        self.assertEqual(events[0].start_date, "2026-12-11")
        self.assertEqual(status["cards_seen"], 1)
        self.assertEqual(status["date_place_cards"], 1)

    def test_multi_venue_event_has_no_single_map_coordinate(self):
        from datetime import date
        ev = app.make_event(
            "第50回江戸川区特産正月用花の展示即売会",
            (date(2026, 12, 20), date(2026, 12, 20)),
            "区役所本庁舎前庭、船堀駅南口広場、JR小岩駅南口、瑞江駅南口広場、篠崎駅南口広場",
            "", "https://example.invalid/event", "test",
            description="区内5会場で開催"
        )
        self.assertIsNotNone(ev)
        self.assertTrue(ev.multi_venue)
        self.assertIsNone(ev.latitude)
        self.assertIsNone(ev.longitude)
        self.assertEqual(ev.coordinate_quality, "multi_venue_no_single_point")

    def test_bulletin_pdf_collects_all_three_previously_missing_december_events(self):
        import fitz
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        cards = [
            (fitz.Rect(20, 20, 285, 210), "第23回 師 鈴木春朝先生とともに歩む\n一心会書展",
             "【日時】12月11日金～13日日10時～17時\n※13日日は16時まで。\n【場所】タワーホール船堀1階展示ホール1・2"),
            (fitz.Rect(305, 20, 575, 210), "第11回ハギュットフェス2026",
             "【日時】12月13日日10時～15時\n【場所】グリーンパレス新館3・4階/本館4階"),
            (fitz.Rect(20, 230, 285, 420), "第56回松島土曜寄席",
             "【日時】12月19日土14時～16時30分\n【場所】松島コミュニティ会館"),
        ]
        for rect, title, body in cards:
            page.draw_rect(rect, color=(0, 0.6, 0.9), width=1)
            page.insert_textbox(fitz.Rect(rect.x0+8, rect.y0+8, rect.x1-8, rect.y0+42),
                                title, fontname="japan", fontsize=9)
            page.insert_textbox(fitz.Rect(rect.x0+8, rect.y0+50, rect.x1-8, rect.y1-8),
                                body, fontname="japan", fontsize=9)
        payload = doc.tobytes(); doc.close()
        with patch.object(app, "SESSION") as session, patch.object(
                app, "geocode_edogawa_location", return_value=(35.6980, 139.8640, "test")):
            session.get.return_value = FakeResponse(payload)
            events, status = app.parse_bulletin_pdf()
        titles = [x.title for x in events]
        self.assertEqual(len(events), 5, (titles, status))
        self.assertTrue(any("一心会書展" in x for x in titles), titles)
        self.assertTrue(any("ハギュットフェス" in x for x in titles), titles)
        self.assertTrue(any("松島土曜寄席" in x for x in titles), titles)
        exhibit = sorted((x for x in events if "一心会書展" in x.title), key=lambda x: x.start_date)
        self.assertEqual([x.start_date for x in exhibit], ["2026-12-11", "2026-12-12", "2026-12-13"])
        self.assertEqual([x.end_time for x in exhibit], ["17:00", "17:00", "16:00"])

    def test_stamp_rally_with_many_libraries_is_unmapped_not_single_pin(self):
        from datetime import date
        ev = app.make_event(
            "本でつながる えどがわ探検スタンプラリー",
            (date(2026, 12, 3), date(2026, 12, 9)),
            "西葛西図書館", "", "https://example.invalid/stamp", "test",
            description="江戸川区立図書館12館と加盟書店6店で開催"
        )
        self.assertIsNotNone(ev)
        self.assertTrue(ev.multi_venue)
        self.assertIsNone(ev.latitude)

    def test_disability_week_with_multiple_program_venues_is_unmapped(self):
        from datetime import date
        ev = app.make_event(
            "障害者週間", (date(2026, 12, 3), date(2026, 12, 9)),
            "ダイヤと花の大観覧車", "東京都江戸川区葛西臨海・海浜公園",
            "https://example.invalid/disability-week", "test",
            description="区内図書館の展示、タワーホール船堀と観覧車のライトアップを実施"
        )
        self.assertIsNotNone(ev)
        self.assertTrue(ev.multi_venue)
        self.assertIsNone(ev.latitude)

    def test_merge_never_restores_single_pin_for_multi_venue_duplicate(self):
        from datetime import date
        url = "https://example.invalid/shared-event"
        with patch.object(app, "geocode_edogawa_location", return_value=(35.6838, 139.8619, "test")):
            single = app.make_event(
                "障害者週間", (date(2026, 12, 3), date(2026, 12, 9)),
                "ダイヤと花の大観覧車", "東京都江戸川区葛西臨海・海浜公園",
                url, "区公式", description="障害者週間"
            )
        multi = app.make_event(
            "障害者週間", (date(2026, 12, 3), date(2026, 12, 9)),
            "ダイヤと花の大観覧車", "東京都江戸川区葛西臨海・海浜公園",
            url, "区内施設", description="区内図書館展示、タワーホール船堀と観覧車ライトアップ"
        )
        self.assertIsNotNone(single); self.assertIsNotNone(multi)
        merged = app.merge_events([single, multi])
        self.assertEqual(len(merged), 1)
        self.assertTrue(merged[0].multi_venue)
        self.assertIsNone(merged[0].latitude)
        self.assertIsNone(merged[0].longitude)

    def test_pdf_shorthand_date_range_with_weekdays_is_parsed_as_range(self):
        spans = app.parse_date_spans("12月11日金～13日日10時～17時", include_past=True)
        self.assertEqual([(a.isoformat(), b.isoformat()) for a, b in spans],
                         [("2026-12-11", "2026-12-13")])

    def test_matsushima_community_hall_is_registered(self):
        reg = app.lookup_venue("松島コミュニティ会館和室")
        self.assertIsNotNone(reg)
        import edogawa_places   # v3.2.36: 正規の場所（区オープンデータ）の表記「松島4丁目25番6号」でも同じ住所
        self.assertEqual(edogawa_places.addr_key(reg["address"]), "松島4-25-6")


# ======================================================================
# test_v3_2_21.py
# ======================================================================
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


# ======================================================================
# test_v3_2_22.py
# ======================================================================
"""v3.2.23: AI(Gemini)による資料PDF・告知文の解釈、東京都CSVの廃止、候補の受け渡し。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app
import edogawa_ai_sources as ai

OK_META = {"url": "x", "http_status": 200, "bytes": 100, "error": None}
SRC = {"name": "共育プラザ一之江 子育てひろば", "venue": "共育プラザ一之江", "address": "江戸川区一之江3-13-7",
       "templates": ["https://example.invalid/documents/7183/kyoupuraichinoe{m}.pdf"],
       "category": "子育て・親子", "priority": 3, "hint": "親子向けプログラム"}
LIB = {"name": "図書館イベント", "venue": "", "address": "", "templates": ["https://example.invalid/1328/{ym}.pdf"],
       "category": "図書館", "priority": 3, "hint": "おはなし会"}


SRC1 = {**SRC, "templates": ["https://example.invalid/a.pdf"]}      # 月に依らない1URL（抽出ロジックの検証用）
LIB1 = {**LIB, "templates": ["https://example.invalid/b.pdf"]}


def row(d, title, **kw):
    base = {"date": d, "title": title, "start_time": "10:30", "end_time": "11:00", "venue": "", "address": "", "kind": "event",
            "notes": "", "weekday": "", "confidence": 0.95, "evidence": title}
    base.update(kw)
    return base


class AiBase(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        for name, value in (("CACHE_FILE", tmp / "cache.json"), ("RAW_OUTPUT", tmp / "raw.json")):
            p = patch.object(ai, name, value); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}); p.start(); self.addCleanup(p.stop)
        p = patch.object(app, "geocode_edogawa_location", return_value=(35.69, 139.88, "test")); p.start(); self.addCleanup(p.stop)
        self.client = MagicMock()
        p = patch("google.genai.Client", return_value=self.client); p.start(); self.addCleanup(p.stop)

    def reply(self, rows):
        self.client.models.generate_content.return_value = MagicMock(text=json.dumps({"events": rows}))

    def run_docs(self, sources, pdf=b"%PDF-1.4 x", state="ok", candidates=None):
        with patch.object(ai, "_fetch_bytes", return_value=(pdf if state == "ok" else None, state)):
            return ai.collect_ai_events(app, candidates or [], sources, [])


class DocSourcesUnit(AiBase):
    def test_candidate_urls_cover_this_and_next_month_including_year_rollover(self):
        urls = ai.candidate_urls(LIB, date(2026, 12, 15))
        self.assertEqual(urls, ["https://example.invalid/1328/202612.pdf", "https://example.invalid/1328/202701.pdf"])
        self.assertEqual(ai.candidate_urls(SRC, date(2026, 12, 15)),
                         ["https://example.invalid/documents/7183/kyoupuraichinoe12.pdf",
                          "https://example.invalid/documents/7183/kyoupuraichinoe1.pdf"])

    def test_configured_sources_use_real_city_pdf_names(self):
        names = {s["name"] for s in ai.DOC_SOURCES}
        self.assertIn("江戸川区立図書館 イベント情報", names)
        self.assertEqual(len([n for n in names if "子育てひろば" in n]), 7)
        self.assertTrue(all(t.startswith("https://www.city.edogawa.tokyo.jp/documents/") for s in ai.DOC_SOURCES for t in s["templates"]))

    def test_valid_rows_become_events_and_invalid_rows_are_rejected_with_reasons(self):
        self.reply([
            row("2026-12-04", "産後ピラティス", weekday="金", start_time="10:30"),          # 12/4は金曜日 → 採用
            row("2026-12-05", "曜日違い", weekday="日"),                                       # 12/5は土曜日
            row("2026-12-06", "低信頼", confidence=0.4),
            row("2026-12-07", "自由ひろば", kind="regular_service"),
            row("2026-11-20", "過去のイベント"),
            row("2027-03-01", "遠い先のイベント"),
            row("2026-12-08", "おはなし会", start_time="09:00", end_time="08:00"),            # 終了<開始 → 終了時刻だけ捨てる
        ])
        events, st = self.run_docs([SRC1])
        self.assertEqual(sorted((e.start_date, e.title) for e in events), [("2026-12-04", "産後ピラティス"), ("2026-12-08", "おはなし会")])
        self.assertEqual(next(e for e in events if e.title == "おはなし会").end_time, None)
        self.assertEqual(st["rejected"], {"weekday_mismatch": 1, "low_confidence": 1, "regular_service": 1,
                                          "past_event": 1, "date_too_far": 1})
        self.assertEqual(events[0].category, "子育て・親子")
        self.assertIn("一之江", events[0].venue)

    def test_library_rows_use_the_venue_printed_in_the_pdf(self):
        self.reply([row("2026-12-09", "乳幼児向けおはなし会", venue="タワーホール船堀 5階 小ホール", weekday="水")])
        events, st = self.run_docs([LIB1])
        self.assertEqual(len(events), 1)
        self.assertIn("タワーホール", events[0].venue)

    def test_unregistered_venue_from_a_city_document_is_located_by_name_and_otherwise_reported(self):
        self.reply([row("2026-12-09", "おはなし会", venue="架空区民プラザ 2階集会室", weekday="水")])
        events, st = self.run_docs([{**LIB1, "ward_confirmed": True}])
        self.assertEqual(len(events), 1)                                    # 区の資料の会場は区内として扱う（位置は名称から検索）
        self.assertIn("架空区民プラザ", events[0].venue)
        events, st = self.run_docs([{**LIB1, "ward_confirmed": False}])     # 区内確認なしなら除外し、理由と会場名を残す
        self.assertEqual(events, [])
        self.assertTrue(any(k.startswith("location_unverified") for k in st["rejected"]), st["rejected"])
        self.assertEqual(st["unresolved_venues"], ["架空区民プラザ 2階集会室"])

    def test_row_without_any_venue_is_rejected(self):
        self.reply([row("2026-12-09", "場所不明のおはなし会")])
        events, st = self.run_docs([LIB1])
        self.assertEqual((events, st["rejected"]), ([], {"no_venue": 1}))

    def test_missing_pdf_is_reported_and_costs_no_api_call(self):
        events, st = self.run_docs([SRC1], state="not_found")
        self.assertEqual(events, [])
        self.assertEqual({d["fetch"] for d in st["documents"]}, {"not_found"})
        self.client.models.generate_content.assert_not_called()

    def test_same_pdf_is_not_sent_again_and_budget_is_enforced(self):
        self.reply([row("2026-12-04", "産後ピラティス", weekday="金")])
        self.run_docs([SRC1])
        first_calls = self.client.models.generate_content.call_count
        events, st = self.run_docs([SRC1])
        self.assertEqual(self.client.models.generate_content.call_count, first_calls)        # 2回目はキャッシュ
        self.assertEqual(st["cache_hits"], first_calls)
        self.assertEqual(len(events), 1)
        with patch.object(ai, "MAX_CALLS_PER_RUN", 0), patch.object(ai, "CACHE_FILE", Path(tempfile.mkdtemp()) / "c.json"):
            events, st = self.run_docs([LIB1])
        self.assertEqual(events, [])
        self.assertGreater(st["skipped_budget"], 0)

    def test_without_api_key_the_source_is_not_configured_and_visible(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            events, st = ai.collect_ai_events(app, [], [SRC1], [])
        self.assertEqual((events, st["status"]), ([], "not_configured"))
        self.assertEqual(app.diagnose_source(st)["verdict"], "not_configured")

    def test_failed_api_call_is_recorded_per_document_not_fatal(self):
        self.client.models.generate_content.side_effect = RuntimeError("429 quota")
        events, st = self.run_docs([SRC1])
        self.assertEqual(events, [])
        self.assertTrue(any("429 quota" in d.get("error", "") for d in st["documents"]))


class PageCandidatesUnit(AiBase):
    CAND = {"source": "葛西臨海公園", "title": "冬のバードウォッチング", "venue": "葛西臨海公園", "category": "区内公共・公園",
            "priority": 2, "url": "https://example.invalid/news/1",
            "text": "冬の野鳥観察会を開催します。日時: 12月13日(日) 10:00〜12:00 集合: 鳥類園ウォッチングセンター前。"}

    def test_explicit_date_with_evidence_in_text_is_accepted(self):
        self.reply([row("2026-12-13", "冬のバードウォッチング", weekday="日", evidence="12月13日(日) 10:00〜12:00")])
        events, st = self.run_docs([], candidates=[self.CAND])
        self.assertEqual([(e.start_date, e.venue) for e in events], [("2026-12-13", "葛西臨海公園")])

    def test_invented_date_without_evidence_in_text_is_rejected(self):
        self.reply([row("2026-12-20", "冬のバードウォッチング", weekday="日", evidence="12月20日(日) 10:00〜12:00")])
        events, st = self.run_docs([], candidates=[self.CAND])
        self.assertEqual((events, st["rejected"]), ([], {"evidence_not_in_text": 1}))

    def test_prompt_contains_today_and_the_page_text(self):
        self.reply([])
        self.run_docs([], candidates=[self.CAND])
        prompt = self.client.models.generate_content.call_args.kwargs["contents"][0]
        self.assertIn("基準日（今日）: 2026-11-26", prompt)
        self.assertIn("12月13日(日)", prompt)


class WiringUnit(unittest.TestCase):
    def test_undated_facility_pages_are_queued_for_ai_with_text_and_venue(self):
        listing = ('<html><body><main><ul><li><a href="/news/a/">冬のバードウォッチング観察会</a></li></ul></main></body></html>')
        cfg = {"name": "葛西臨海公園", "url": "https://example.invalid/news/", "default_venue": "葛西臨海公園",
               "category": "区内公共・公園", "priority": 2, "max_details": 80}
        undated = {"http_status": 200, "bytes": 800, "title": "観察会", "spans": [], "text": "12月13日(日) 10時から開催します"}
        with patch.object(app, "fetch_text", return_value=(listing, OK_META)), \
             patch.object(app, "fetch_detail_job", side_effect=lambda it: (it, undated)):
            events, st = app.parse_listing_source(cfg)
        self.assertEqual(events, [])
        self.assertEqual(st["rejected"], {"date_without_year": 1})
        cand = st["ai_candidates"][0]
        self.assertEqual((cand["source"], cand["venue"], cand["category"]), ("葛西臨海公園", "葛西臨海公園", "区内公共・公園"))
        self.assertIn("12月13日(日)", cand["text"])

    def test_non_listed_sources_are_not_queued(self):
        st = {}
        app._queue_ai_candidate(st, {"name": "都立葛西南高校"}, "お知らせ", "https://e.jp/1", "12月1日")
        self.assertNotIn("ai_candidates", st)

    def test_tokyo_event_csv_is_retired_and_not_a_primary_source(self):
        self.assertEqual(app.EVENT_CSV_SOURCES, ("江戸川区イベントカレンダーCSV",))
        self.assertEqual(app.diagnose_source({"status": "retired", "note": "x"})["verdict"], "retired")


class IcsReviewFixesUnit(unittest.TestCase):
    """公開中のv3.2.23 icsの確認で見つかった不備の回帰テスト。"""
    def test_year_less_followup_dates_keep_their_own_times(self):
        html = """<html><body><main><h1>パネル展</h1><h2>開催日時</h2>
        <ul><li>2026年11月30日（月曜日）12時00分から2026年12月11日（金曜日）15時00分</li></ul>
        <h2>場所</h2><p>グリーンパレス本館1階ロビー</p><h2>内容</h2>
        <p>2026年12月3日（木曜日）9時00分から16時00分、12月9日（水曜日）13時00分から16時00分、12月11日（金曜日）13時00分から15時00分</p>
        </main></body></html>"""
        d = app.extract_detail(html, "https://www.city.edogawa.tokyo.jp/event/08undopanelten.html")
        times = {s["span"][0]: (s["start_time"], s["end_time"]) for s in d["sessions"]}
        self.assertEqual(times[date(2026, 12, 3)], ("09:00", "16:00"))
        self.assertEqual(times[date(2026, 12, 9)], ("13:00", "16:00"))     # 公開中のicsでは9:00〜16:00になっていた
        self.assertEqual(times[date(2026, 12, 11)], ("13:00", "15:00"))
        self.assertEqual(times[(date(2026, 11, 30))], (None, None)) if date(2026, 11, 30) in times else None

    def test_fragments_require_year_in_first_and_time_in_each(self):
        self.assertEqual(app.expand_yearless_date_fragments("12月3日 9時00分から10時00分、12月9日 13時00分から14時00分"), [])
        self.assertEqual(app.expand_yearless_date_fragments("2026年12月3日 9時00分から10時00分、12月9日"), [])
        out = app.expand_yearless_date_fragments("2026年12月28日 10時00分から11時00分、1月4日 10時00分から11時00分")
        self.assertTrue(out[1].startswith("2027年1月4日"))                 # 年またぎ

    def test_sentences_in_the_venue_field_do_not_make_a_single_hall_event_multi_venue(self):
        d = date(2026, 12, 4)
        e = app.make_event("【ライブ配信/アーカイブ配信】人権週間行事", (d, d),
                           "タワーホール船堀 5階 小ホール\n託児は別室にて行います。申し込まれた方は、当日受付にてお声掛けください。",
                           "江戸川区船堀4丁目1番1号", "https://www.city.edogawa.tokyo.jp/event/261204jinken.html", "区公式",
                           description="対象 区内在住・在勤・在学の方優先")
        self.assertFalse(e.multi_venue)
        self.assertIsNotNone(e.latitude)
        self.assertNotIn("託児", e.venue)

    def test_comma_separated_places_with_ward_wide_note_are_still_multi_venue(self):
        d = date(2026, 12, 20)
        e = app.make_event("特産正月用花の展示即売会", (d, d), "区役所本庁舎前庭、船堀駅南口広場、JR小岩駅南口", "",
                           "https://example.invalid/e", "test", description="区内3会場で開催")
        self.assertTrue(e.multi_venue)


class AddressAnchoredVenueUnit(unittest.TestCase):
    """「タワーホール船堀3階 えどがわエコセンター多目的ルーム」: 会場欄に別施設名（入居・主催）が含まれる場合。"""
    VENUE = "タワーホール船堀3階 えどがわエコセンター多目的ルーム"
    ADDR = "江戸川区船堀四丁目1番1号"

    def test_address_key_treats_kanji_and_hyphen_formats_as_the_same_address(self):
        self.assertEqual(app.address_key("江戸川区船堀四丁目1番1号"), ("船堀", "4", "1"))
        self.assertEqual(app.address_key("タワーホール船堀（東京都江戸川区船堀4-1-1）"), ("船堀", "4", "1"))
        self.assertEqual(app.address_key("江戸川区鹿骨一丁目54番2号"), ("鹿骨", "1", "54"))
        self.assertIsNone(app.address_key("江戸川区内複数会場"))

    def test_event_is_pinned_to_the_facility_whose_address_matches_not_the_longest_alias(self):
        d = date(2026, 12, 12)
        e = app.make_event("えどがわエコセンターおもちゃの病院", (d, d), self.VENUE, self.ADDR,
                           "https://www.city.edogawa.tokyo.jp/event/omocha.html", "区公式")
        self.assertFalse(e.multi_venue)                              # 公開中のicsでは「江戸川区内複数会場」+座標なし
        tower = app.lookup_venue("タワーホール船堀")
        self.assertEqual((e.latitude, e.longitude), (tower["latitude"], tower["longitude"]))   # 春江町のエコセンターではない
        self.assertEqual(app.lookup_venue_for(self.VENUE, self.ADDR)["name"], "タワーホール船堀")
        self.assertEqual(app.lookup_venue_for(self.VENUE, "")["name"], "えどがわエコセンター")   # 住所が無ければ従来どおり

    def test_two_facilities_listed_as_places_are_still_multi_venue(self):
        d = date(2026, 12, 12)
        e = app.make_event("連携イベント", (d, d), "タワーホール船堀、えどがわエコセンター", self.ADDR,
                           "https://example.invalid/e", "test", description="区内2会場で開催")
        self.assertTrue(e.multi_venue)

    def test_pin_matches_the_stated_address_for_other_inner_facility_names(self):
        d = date(2026, 12, 13)
        e = app.make_event("省エネのコツ講座", (d, d), "タワーホール船堀3階えどがわエコセンター多目的ルーム", self.ADDR,
                           "https://www.city.edogawa.tokyo.jp/event/shoene.html", "区公式")
        self.assertIsNotNone(e.latitude)
        self.assertLess(abs(e.longitude - app.lookup_venue("タワーホール船堀")["longitude"]), 0.001)


# ======================================================================
# test_v3_2_25.py
# ======================================================================
"""v3.2.25: 住所と座標の突き合わせ、複数会場の誤判定(部屋の列挙)、位置表示の整形、申込開始日の除外、前年版PDF検出。"""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_ics
import edogawa_ical as app
import edogawa_ai_sources as ai

D = date(2026, 12, 5)
OK_META = {"url": "x", "http_status": 200, "bytes": 100, "error": None}
URL = "https://www.city.edogawa.tokyo.jp/event/x.html"


def event(title="テスト", venue="アリオ葛西1階ウエストコート", address="江戸川区東葛西9丁目3番地3号", lat=35.656214, lon=139.872518, multi=False):
    e = app.make_event(title, (D, D), venue, address, URL, "区公式")
    assert e is not None
    e.latitude, e.longitude, e.multi_venue = lat, lon, multi
    return e


class CoordinateValidationUnit(unittest.TestCase):
    def test_address_query_formats(self):
        self.assertEqual(app.address_query("江戸川区東葛西9丁目3番地3号"), "東京都江戸川区東葛西9-3-3")
        self.assertEqual(app.address_query("アリオ葛西（東京都江戸川区東葛西9-3-3）"), "東京都江戸川区東葛西9-3-3")
        self.assertEqual(app.address_query("江戸川区船堀四丁目1番1号"), "東京都江戸川区船堀4-1-1")
        self.assertIsNone(app.address_query("江戸川区内複数会場"))
        self.assertIsNone(app.address_query("江戸川区東葛西9丁目"))        # 番まで特定できない住所は照合しない

    def test_event_far_from_its_address_is_corrected_to_the_address_position(self):
        wrong = event(lat=35.600000, lon=139.900000)                         # 住所の位置から数km離れた座標
        geocode = MagicMock(return_value=(35.663, 139.869, "GSI"))
        report = app.validate_event_coordinates([wrong], geocode)
        self.assertEqual((wrong.latitude, wrong.longitude), (35.663, 139.869))
        self.assertEqual(wrong.coordinate_quality, "address_geocoded_gsi")
        self.assertEqual(report["corrected"], 1)
        self.assertGreater(report["samples"][0]["km"], 5)
        geocode.assert_called_once_with("東京都江戸川区東葛西9-3-3")

    def test_small_difference_keeps_the_facility_level_coordinate(self):
        e = event(lat=35.6632, lon=139.8692)
        report = app.validate_event_coordinates([e], MagicMock(return_value=(35.6630, 139.8690, "GSI")))
        self.assertEqual((e.latitude, e.longitude, report["corrected"]), (35.6632, 139.8692, 0))

    def test_unverifiable_multi_venue_and_unaddressed_events_are_left_alone(self):
        no_result = event(lat=35.6, lon=139.9)
        multi = event(lat=35.6, lon=139.9, multi=True)
        coarse = event(address="江戸川区東葛西9丁目", lat=35.6, lon=139.9)
        report = app.validate_event_coordinates([no_result, multi, coarse], MagicMock(return_value=(None, None, None)))
        self.assertEqual((report["corrected"], report["unverifiable_addresses"]), (0, 1))
        self.assertTrue(all((e.latitude, e.longitude) == (35.6, 139.9) for e in (no_result, multi, coarse)))

    def test_each_address_is_queried_once_and_the_budget_is_respected(self):
        events = [event(title=f"e{i}") for i in range(5)] + [event(title="x", address="江戸川区船堀4丁目1番1号", lat=35.6, lon=139.9)]
        geocode = MagicMock(return_value=(35.6639, 139.8690, "GSI"))
        app.validate_event_coordinates(events, geocode)
        self.assertEqual(geocode.call_count, 2)                              # 同じ住所は1回だけ照会
        geocode.reset_mock()
        report = app.validate_event_coordinates([event(title="a"), event(title="b", address="江戸川区船堀4丁目1番1号")], geocode, max_queries=1)
        self.assertEqual(geocode.call_count, 1)

    def test_legacy_registry_coordinate_is_replaced_by_the_address_position(self):
        """台帳の概算座標(legacy_approximate)が誤っていても、住所に合わせて直る（アリオ葛西の事例）。"""
        legacy = {"name": "アリオ葛西", "address": "アリオ葛西（東京都江戸川区東葛西9-3-3）", "latitude": 35.70, "longitude": 139.90,
                  "coordinate_quality": "legacy_approximate"}
        with patch.object(app, "VENUES", {"アリオ葛西": legacy}):
            e = app.make_event("ふれあいフェスタ", (D, D), "アリオ葛西1階ウエストコート", "江戸川区東葛西9丁目3番地3号", URL, "区公式")
            self.assertEqual((e.latitude, e.longitude), (35.70, 139.90))      # 補正前は台帳の誤った値
            app.validate_event_coordinates([e], MagicMock(return_value=(35.664, 139.868, "GSI")))
        self.assertEqual((e.latitude, e.longitude), (35.664, 139.868))


class LocationAndNoticeFixesUnit(unittest.TestCase):
    def test_rooms_of_one_facility_listed_with_commas_are_a_single_venue(self):
        d = date(2026, 12, 15)
        e = app.make_event("冷凍食品講習会", (d, d), "グリーンパレス本館4階集会室401、料理講習室", "江戸川区松島一丁目38番1号", URL, "区公式",
                           description="対象 江戸川区内在住者、在勤者、在学者")
        self.assertFalse(e.multi_venue)                                    # 公開中のicsでは「江戸川区内複数会場」
        self.assertIsNotNone(e.latitude)

    def test_genuine_multi_place_lists_are_still_multi_venue(self):
        d = date(2026, 12, 20)
        e = app.make_event("特産正月用花の展示即売会", (d, d), "区役所本庁舎前庭、船堀駅南口広場、JR小岩駅南口", "", URL, "test", description="区内3会場で開催")
        self.assertTrue(e.multi_venue)

    def test_trailing_note_is_cut_from_the_displayed_location(self):
        self.assertEqual(app.clean_location_text("タワーホール船堀3階 産業振興センター (注)12月5日(土曜日)のみタワーホール船堀4階 研修室"),
                         "タワーホール船堀3階 産業振興センター")

    def test_application_start_notices_are_not_events(self):
        self.assertTrue(app.is_non_event_page("主催共催公演 1月10日より出品申込受付開始 第6回 えどがわBOXART展 <作品募集> 展示"))
        self.assertTrue(app.is_non_event_page("チケット発売開始のお知らせ"))
        self.assertFalse(app.is_non_event_page("ファミリーサポート会員を募集します"))      # 説明会などの実イベントは除外しない
        self.assertFalse(app.is_non_event_page("手話講習会 受講生募集"))


class StalePdfUnit(unittest.TestCase):
    def test_a_previous_years_pdf_is_flagged_instead_of_silently_producing_zero(self):
        tmp = Path(tempfile.mkdtemp())
        rows = [{"date": f"2026-12-{d:02d}", "title": f"おはなし{d}", "start_time": "10:00", "end_time": "", "venue": "", "address": "",
                 "kind": "event", "notes": "", "weekday": w, "confidence": 0.95, "evidence": ""}
                for d, w in ((7, "日"), (8, "月"), (9, "火"))]               # 2026-12-07は月曜日。曜日が全て合わない（前年版のPDF）
        client = MagicMock()
        client.models.generate_content.return_value = MagicMock(text=json.dumps({"events": rows}))
        src = {"name": "共育プラザ小岩 子育てひろば", "venue": "共育プラザ小岩", "address": "江戸川区一之江3-13-7",
               "templates": ["https://example.invalid/a.pdf"], "category": "子育て・親子", "priority": 3, "hint": "親子向け"}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client", return_value=client), \
             patch.object(ai, "CACHE_FILE", tmp / "c.json"), patch.object(ai, "RAW_OUTPUT", tmp / "r.json"), \
             patch.object(ai, "_fetch_bytes", return_value=(b"%PDF-1.4 x", "ok")):
            events, st = ai.collect_ai_events(app, [], [src], [])
        self.assertEqual(events, [])
        self.assertEqual(st["documents"][0]["verdict"], "stale_or_wrong_year")
        self.assertEqual(st["stale_documents"], ["https://example.invalid/a.pdf"])


class AuditToolUnit(unittest.TestCase):
    def build(self, events):
        path = Path(tempfile.mkdtemp()) / "e.ics"
        path.write_text(app.build_ics(events), encoding="utf-8")
        return path

    def test_audit_passes_a_clean_calendar_and_reports_nothing(self):
        path = self.build([event(title="a"), event(title="b", venue="タワーホール船堀", address="江戸川区船堀4丁目1番1号", lat=35.6838, lon=139.8619)])
        errors, notes = audit_ics.audit(audit_ics.parse(path), app.TODAY)
        self.assertEqual((errors, notes), ([], []))

    def test_audit_flags_inconsistent_coordinates_pollution_and_notices(self):
        a = event(title="a", lat=35.656214, lon=139.872518)
        b = event(title="b", lat=35.690000, lon=139.900000)                         # 同じ住所なのに数km離れている
        c = event(title="c", lat=35.656214, lon=139.872518)
        c.title = "主催共催公演 1月10日より出品申込受付開始 展"                      # make_eventはこの種の題名を弾くため、後から設定
        c.venue = "タワーホール船堀3階 (注)12月5日のみ4階"
        errors, notes = audit_ics.audit(audit_ics.parse(self.build([a, b, c])), app.TODAY)
        self.assertEqual(errors, [])
        joined = "\n".join(notes)
        self.assertIn("同じ住所で座標が", joined)
        self.assertIn("申込開始の案内がイベント化", joined)
        location_line = next(x for x in app.build_ics([c]).replace("\r\n ", "").split("\r\n") if x.startswith("LOCATION:"))
        self.assertNotIn("(注)", location_line)                                    # 位置表示からは除かれる（DESCRIPTIONには残る）
        polluted = [{"uid": "u@e", "summary": "x", "location": "タワーホール船堀3階 (注)12月5日のみ4階", "geo": "", "image": "",
                     "categories": "", "start": "20261210", "end": "20261211", "end_time": "", "end_allday": True}]
        self.assertTrue(any("位置表示に別項目が混入" in n for n in audit_ics.audit(polluted, app.TODAY)[1]))   # 検査側も検出できる

    def test_audit_reports_hard_errors_for_duplicate_uid_past_events_and_out_of_ward_geo(self):
        events = [{"uid": "x@e", "summary": "過去", "location": "", "geo": "", "image": "", "categories": "", "start": "20260101",
                   "end": "20260102", "end_time": "", "end_allday": True},
                  {"uid": "x@e", "summary": "区外", "location": "", "geo": "35.9;139.5", "image": "", "categories": "", "start": "20261210",
                   "end": "20261211", "end_time": "", "end_allday": True}]
        errors, _ = audit_ics.audit(events, app.TODAY)
        self.assertTrue(any("UID重複" in e for e in errors))
        self.assertTrue(any("終了済み" in e for e in errors))
        self.assertTrue(any("座標が区外" in e for e in errors))


LISTING = """<html><body><main><ul>
<li><a href='/event/detail/1396/'>2026年12月6日 樹と友達になろう</a></li>
<li><a href='/event/detail/1391/'>2026年12月6日 法大生と探検！自然の宝探し</a></li></ul></main></body></html>"""
DETAIL_KIYOSUMI = """<html><body><h2>樹と友達になろう</h2><img src="/files/open/event/x_image.jpg" alt="関連画像">
<h3>日付</h3><p>2026年12月06日（日）<br>9時50分から12時（小雨実施）</p><h3>募集人数</h3><p>20名</p>
<h3>会場</h3><p>清澄庭園（江東区清澄3-3-9）<br>集合：清澄白河駅　A3出口</p><h3>地図</h3></body></html>"""
DETAIL_TOWERHALL = """<html><body><h2>法大生と探検！自然の宝探し</h2><h3>日付</h3><p>2026年12月06日（日）<br>13時00分から17時00分</p>
<h3>会場</h3><p>タワーホール船堀3階 産業振興センター（江戸川区船堀4-1-1）</p></body></html>"""


class EcocenterDetailUnit(unittest.TestCase):
    def test_detail_fields_are_read(self):
        info = app.parse_ecocenter_detail(DETAIL_KIYOSUMI)
        self.assertEqual((info["venue"], info["address"]), ("清澄庭園", "江東区清澄3-3-9"))
        self.assertIn("9時50分から12時", info["date_text"])

    def test_event_held_outside_the_ward_is_rejected_and_in_ward_event_gets_venue_and_time(self):
        pages = {"/event/detail/1396/": DETAIL_KIYOSUMI, "/event/detail/1391/": DETAIL_TOWERHALL}

        def route(url, **kw):
            if url.rstrip("/").endswith("/event/all"):
                return LISTING, OK_META
            return next(v for k, v in pages.items() if url.endswith(k)), OK_META
        with patch.object(app, "fetch_text", side_effect=route):
            events, st = app.parse_ecocenter_listing()
        self.assertEqual([e.title for e in events], [app.clean_title("法大生と探検！自然の宝探し")])   # 清澄庭園(江東区)の「樹と友達になろう」は除外
        self.assertEqual((events[0].start_time, events[0].end_time), ("13:00", "17:00"))
        self.assertIn("タワーホール船堀", events[0].venue)
        self.assertEqual(sum(v for k, v in st["rejected"].items() if k.startswith("outside")), 1)

    def test_unavailable_detail_page_does_not_fall_back_to_a_ward_venue(self):
        with patch.object(app, "fetch_text", side_effect=lambda url, **kw: (LISTING, OK_META) if url.rstrip("/").endswith("/event/all") else (None, {"error": "x"})):
            events, st = app.parse_ecocenter_listing()
        self.assertEqual(events, [])
        self.assertEqual(st["rejected"].get("venue_unknown_detail_unavailable"), 2)


class MembersOnlyUnit(unittest.TestCase):
    def test_member_meetings_are_excluded(self):
        for title in ("江戸川区退職教職員の会", "令和8年度 定時総会", "〇〇協会 理事会", "第5回 同窓会", "OB会 新年会"):
            self.assertTrue(app.is_members_only_event(title), title)

    def test_explicit_member_only_wording_in_title_or_lead_is_excluded(self):
        self.assertTrue(app.is_members_only_event("新春の集い（会員限定）"))
        self.assertTrue(app.is_members_only_event("講演会", "対象：会員のみ。一般の方のご参加はできません。"))

    def test_booking_calendar_organization_names_are_excluded_but_public_events_are_kept(self):
        self.assertTrue(app.is_members_only_event("江戸川区退職教職員の会", "", "タワーホール船堀"))
        self.assertTrue(app.is_members_only_event("江戸川区医師会", "", "総合文化センター・月間カレンダー"))
        self.assertFalse(app.is_members_only_event("江戸川区医師会 市民公開講座", "", "タワーホール船堀"))
        self.assertFalse(app.is_members_only_event("江戸川区音楽協会 コンサート", "", "タワーホール船堀"))
        self.assertFalse(app.is_members_only_event("退職後の暮らしセミナー", "", "区公式"))

    def test_public_events_that_merely_mention_members_are_kept(self):
        for title in ("ファミリーサポート会員を募集します", "手話講習会 受講生募集", "おはなし会", "えどがわ朝日創業塾"):
            self.assertFalse(app.is_members_only_event(title, "会員登録は不要です。どなたでも参加できます。", "区公式"), title)

    def test_make_event_drops_member_only_events_and_diagnose_reports_the_reason(self):
        d = date(2026, 12, 17)
        args = ("江戸川区退職教職員の会", (d, d), "展示ホール1", "江戸川区船堀4丁目1番1号", "https://www.towerhall.jp/event/x/", "タワーホール船堀")
        self.assertIsNone(app.make_event(*args))
        self.assertEqual(app.diagnose_rejection(args[0], args[1], args[2], args[3], args[4], "", None, args[5]), "members_only")


class ImageAndLocationDisplayUnit(unittest.TestCase):
    def test_loading_spinner_images_are_site_chrome(self):
        self.assertTrue(app.is_site_chrome_image("https://www.towerhall.jp/plugins/the-events-calendar/images/tribe-loading.gif"))
        self.assertTrue(app.is_site_chrome_image("https://e.jp/img/spinner.gif"))
        self.assertFalse(app.is_site_chrome_image("https://www.city.edogawa.tokyo.jp/images/75399/edokoilogo_3.png"))

    def test_ward_wide_event_with_one_listed_place_shows_generic_location_not_that_single_place(self):
        d = date(2026, 12, 3)
        e = app.make_event("障害者週間", (d, d), "ダイヤと花の大観覧車", "", "https://www.city.edogawa.tokyo.jp/event/r8shogaishashukan.html", "区公式",
                           description="タワーホール船堀と葛西臨海公園の観覧車をライトアップ。区内の図書館では展示コーナーを設置します。")
        self.assertTrue(e.multi_venue)
        self.assertIn("複数会場", e.venue)


TSURUOKA_ROWS = [("4月16日(木)～17日(金)", "鶴岡の観光物産展", "西葛西駅 南口広場"), ("4月21日(火)～23日(木)", "グリーンパレス物産市", "グリーンパレス"),
                 ("8月6日(木)～7日(金)", "鶴岡の観光物産展<br>だだちゃ豆とメロンの直売会", "西葛西駅 南口広場"),
                 ("11月19日(木)～20日(金)", "鶴岡の観光物産展", "船堀駅 北口広場"), ("12月3日(木)～4日(金)", "鶴岡の観光物産展", "西葛西駅 南口広場"),
                 ("12月15日(火)～17日(木)", "グリーンパレス物産市", "グリーンパレス"), ("2月14日(日)", "鶴岡寒鱈まつり", "船堀駅 TOKIビル前広場"),
                 ("2月18日(木)～19日(金)", "鶴岡の観光物産展", "西葛西駅 南口広場")]
TSURUOKA_HTML = ("<html><body><h1>鶴岡市東京事務所からのお知らせ</h1><h2>令和8年度 イベント開催日のお知らせ</h2><table>"
                 "<tr><th>開催日</th><th>イベント名</th><th>場所</th></tr>"
                 + "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in TSURUOKA_ROWS) + "</table></body></html>")


class TsuruokaTableUnit(unittest.TestCase):
    def run_parse(self, today):
        with patch.object(app, "fetch_text", return_value=(TSURUOKA_HTML, OK_META)), patch.object(app, "TODAY", today):
            return app.parse_tsuruoka_source()

    def test_year_less_dates_use_the_fiscal_year_and_weekday(self):
        self.assertEqual(app.tsuruoka_row_span("12月15日(火)～17日(木)", 2026), (date(2026, 12, 15), date(2026, 12, 17)))
        self.assertEqual(app.tsuruoka_row_span("2月14日(日)", 2026), (date(2027, 2, 14), date(2027, 2, 14)))     # 1〜3月は翌年
        self.assertEqual(app.tsuruoka_row_span("3月4日(木)～5日(金)", 2026), (date(2027, 3, 4), date(2027, 3, 5)))
        self.assertEqual(app.tsuruoka_row_span("12月3日(木)", 2025), date(2026, 12, 3) and (date(2026, 12, 3), date(2026, 12, 3)))  # 年度を読み違えても曜日で補正
        self.assertIsNone(app.tsuruoka_row_span("12月3日(月)～4日(火)", 2026))                                  # どの年とも曜日が合わなければ採用しない

    def test_events_in_the_window_are_listed_including_the_one_that_starts_today_and_the_green_palace_market(self):
        events, st = self.run_parse(date(2026, 12, 3))
        with patch.object(app, "TODAY", date(2026, 12, 3)):
            events, _removed = app.filter_events_by_lookahead(events)          # 開始日が60日より先の催し(2月分)は出力しない
        got = sorted((e.start_date, e.end_date, e.title) for e in events)
        self.assertEqual([(a, b) for a, b, _ in got], [("2026-12-03", "2026-12-04"), ("2026-12-15", "2026-12-17")])
        self.assertIn("観光物産展(西葛西駅 南口広場)", got[0][2])
        self.assertIn("グリーンパレス物産市", got[1][2])
        self.assertTrue(all(e.category == "友好都市・物産展" and e.image_url == app.TSURUOKA_IMAGE_URL for e in events))
        self.assertEqual(st["status"], "ok")

    def test_station_square_variants_fall_back_to_the_station_pin_and_keep_the_real_place_name_in_the_title(self):
        events, _ = self.run_parse(date(2027, 2, 1))
        kantara = next(e for e in events if "寒鱈" in e.title)
        self.assertIn("TOKIビル前広場", kantara.title)
        self.assertIsNotNone(kantara.latitude)
        market = next(e for e in events if e.start_date == "2027-02-18")
        self.assertEqual(market.end_date, "2027-02-19")

    def test_multi_line_event_names_are_combined(self):
        events, _ = self.run_parse(date(2026, 7, 30))
        self.assertTrue(any("だだちゃ豆とメロンの直売会" in e.title and "観光物産展" in e.title for e in events))


POLICE_INDEX = """<html><body><main><ul>
<li><a href="/about_mpd/shokai/ichiran/kankatsu/kasai/about_ps/festa.html">かさいやさしいまちづくりふぇすた</a></li>
<li><a href="/about_mpd/shokai/ichiran/kankatsu/kasai/about_ps/gaiyo.html">署の概要</a></li>
<li><a href="/about_mpd/shokai/ichiran/kankatsu/kasai/about_ps/index.html">トップ</a></li>
<li><a href="/about_mpd/shokai/ichiran/kankatsu/koiwa/about_ps/event00.html">他署のページ</a></li></ul></main></body></html>"""
POLICE_FESTA = """<html><body><h1>かさいやさしいまちづくりふぇすた（12月）</h1><main>
<h2>日時</h2><p>令和8年12月19日（土曜）<br>午前10時00分から午後3時00分</p>
<h2>場所</h2><p>東京都江戸川区東葛西9丁目3番3号 アリオ葛西店ウエストコート</p>
<h2>内容</h2><p>白バイ・パトカー展示、防犯体験コーナー、交通安全クイズ、キッズ制服撮影会など。参加無料。</p></main></body></html>"""
POLICE_GAIYO = "<html><body><h1>署の概要</h1><main><p>葛西警察署の管轄区域は江戸川区の南部です。庁舎の所在地と電話番号。</p></main></body></html>"


class PageSourcesUnit(unittest.TestCase):
    SRC = {"name": "葛西警察署", "index": "https://www.keishicho.metro.tokyo.lg.jp/about_mpd/shokai/ichiran/kankatsu/kasai/about_ps/index.html",
           "link_prefix": "https://www.keishicho.metro.tokyo.lg.jp/about_mpd/shokai/ichiran/kankatsu/kasai/about_ps/",
           "category": "防犯・防災", "priority": 3, "hint": "区民参加の催し", "max_pages": 10}

    def route(self, url, **kw):
        pages = {self.SRC["index"]: POLICE_INDEX,
                 self.SRC["link_prefix"] + "festa.html": POLICE_FESTA, self.SRC["link_prefix"] + "gaiyo.html": POLICE_GAIYO}
        return (pages[url], OK_META) if url in pages else (None, {"http_status": 404, "error": "404"})

    def test_only_event_like_pages_under_the_station_prefix_become_candidates(self):
        status = {"page_sources": []}
        with patch.object(app, "fetch_text", side_effect=self.route):
            cands = ai.discover_page_candidates(app, [self.SRC], status)
        self.assertEqual([c["url"].rsplit("/", 1)[-1] for c in cands], ["festa.html"])           # 概要ページ・他署・トップは読まない
        self.assertEqual(status["page_sources"][0]["candidates"], 1)
        self.assertIn("日時", cands[0]["text"])

    def test_police_event_is_extracted_with_venue_and_address_from_the_page(self):
        tmp = Path(tempfile.mkdtemp())
        rows = {"events": [{"date": "2026-12-19", "title": "かさいやさしいまちづくりふぇすた", "start_time": "10:00", "end_time": "15:00",
                            "venue": "アリオ葛西店ウエストコート", "address": "東京都江戸川区東葛西9丁目3番3号", "kind": "event",
                            "notes": "参加無料", "weekday": "土", "confidence": 0.97, "evidence": "令和8年12月19日（土曜）"}]}
        client = MagicMock(); client.models.generate_content.return_value = MagicMock(text=json.dumps(rows))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}), patch("google.genai.Client", return_value=client), \
             patch.object(ai, "CACHE_FILE", tmp / "c.json"), patch.object(ai, "RAW_OUTPUT", tmp / "r.json"), \
             patch.object(app, "fetch_text", side_effect=self.route), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.653, 139.880, "GSI")), \
             patch.object(app, "TODAY", date(2026, 12, 3)):
            events, st = ai.collect_ai_events(app, [], [], [self.SRC])
        self.assertEqual([(e.start_date, e.start_time, e.end_time, e.category) for e in events], [("2026-12-19", "10:00", "15:00", "防犯・防災")])
        self.assertIn("アリオ葛西", events[0].venue)
        self.assertIn("葛西警察署", events[0].source)
        prompt = client.models.generate_content.call_args.kwargs["contents"][0]
        self.assertIn("区民参加の催し", prompt); self.assertIn("令和8年12月19日(土曜)", prompt)

    def test_ario_kasai_and_fire_and_police_sources_are_configured(self):
        names = {s["name"] for s in ai.PAGE_SOURCES}
        self.assertTrue({"葛西警察署", "小岩警察署", "小松川警察署", "江戸川消防署", "アリオ葛西"} <= names)
        ario = next(s for s in ai.PAGE_SOURCES if s["name"] == "アリオ葛西")
        self.assertTrue(ario["ward_confirmed"]); self.assertEqual(ario["venue"], "アリオ葛西")


class EcocenterLayoutVariantsUnit(unittest.TestCase):
    def test_label_and_value_on_the_same_line_are_read(self):
        html = """<html><body><main><p>日付 2026年12月06日（日） 13時00分から17時00分 募集人数 20名 会場 タワーホール船堀3階 産業振興センター（江戸川区船堀4-1-1） 地図</p></main></body></html>"""
        info = app.parse_ecocenter_detail(html)
        self.assertEqual((info["venue"], info["address"]), ("タワーホール船堀3階 産業振興センター", "江戸川区船堀4-1-1"))
        self.assertIn("13時00分から17時00分", info["date_text"])

    def test_definition_list_layout_is_read(self):
        html = "<html><body><dl><dt>日付</dt><dd>2026年12月06日（日）9時50分から12時</dd><dt>会場</dt><dd>葛西海浜公園 西なぎさ（江戸川区臨海町6丁目地先）</dd></dl></body></html>"
        info = app.parse_ecocenter_detail(html)
        self.assertEqual(info["venue"], "葛西海浜公園 西なぎさ")


# ======================================================================
# test_v3_2_28.py
# ======================================================================
"""v3.2.28: 0件だった取得元の修正と、アリオ葛西・鶴岡市の画像/リンク修正。

HTMLは 2026-12-04 に実サイトで確認した構造を縮めたもの。
"""
import json
import unittest
from datetime import date
from unittest.mock import patch

import edogawa_ical as app

DEC4 = date(2026, 12, 4)

ARIO_LIST = """<html><body><div class="bigbanner"><a href="https://kasai.ario.jp/event/1600006278">
<img src="https://kasai.ario.jp/app/16/img/bigbanner/1600006282/img_x.jpg" alt="バナー"></a></div><ul>
<li class="col-sm-6 even category-buy"><a class="link-block" href="https://kasai.ario.jp/event/1600006278">
 <p class="heading">買う・キャンペーン</p><p class="img"><img src="https://kasai.ario.jp/app/16/img/event/1600006278/a.jpg"></p>
 <p class="date">12/05(土) 〜 12/06(日)</p><p class="title">12月5日・6日はおトクな請求時5%OFF</p></a></li>
<li class="col-sm-6 odd category-play"><a class="link-block" href="https://kasai.ario.jp/event/1600006280">
 <p class="heading">キャンペーン</p><p class="date">毎月8日・18日・28日</p><p class="title">８のつく日はnanacoポイント4倍！</p></a></li>
<li class="col-sm-6 odd category-see"><a class="link-block" href="https://kasai.ario.jp/event/1600006276">
 <p class="heading">見る・作る・買う</p><p class="img"><img src="https://kasai.ario.jp/app/16/img/event/1600006276/img_3sgbq72j64aow.jpg"></p>
 <p class="date">12/05(土)</p><p class="title">ふれあいフェスタ</p></a></li>
<li class="col-sm-6 odd category-play"><a class="link-block" href="https://kasai.ario.jp/event/1600006251">
 <p class="heading">遊ぶ・体験する</p><p class="date">12/05(土) 〜 12/06(日) 12/12(土) 〜 12/13(日)</p>
 <p class="title">クリスマスだんぼーるめいろ＆ダイナソーふわふわ</p></a></li>
<li class="col-sm-6 odd"><a class="link-block" href="https://kasai.ario.jp/event/1600006222">
 <p class="heading">見る・買う</p><p class="date">12/09(水)</p><p class="title">利生みすず 新曲「私の花」 ミニステージ＆特典会</p></a></li>
</ul></body></html>"""


def ario_detail(event_id, title, schedule, time_text, place, image):
    return f"""<html><head><title>{title}｜イベント情報｜アリオ葛西</title>
<meta property="og:image" content="https://kasai.ario.jp/app/16/img/event/{event_id}/{image}"></head><body>
<div class="float-sm-left titles"><p class="heading">見る</p><p class="title">{title}</p></div>
<div class="text-block"><p>障害者週間イベント</p><p>【時間】10:00～17:00</p></div>
<div class="schedule-block"><div class="schedule">
<div><p class="heading">日程</p><p class="text">{schedule}</p></div>
<div><p class="heading">時間</p><p class="text">{time_text}</p></div>
<div><p class="heading">場所</p><p class="text">{place}</p></div>
<div><p class="heading">備考欄</p><p class="text"></p></div></div></div></body></html>"""


ARIO_PAGES = {
    "https://kasai.ario.jp/event/": ARIO_LIST,
    "https://kasai.ario.jp/event/1600006276/": ario_detail(
        "1600006276", "ふれあいフェスタ", "2026/12/05(土)", "10:00～17:00 ※販売コーナーは16:00まで",
        "1階 正面入口ウエストコート，1階 GU前", "img_3sgbq72j64aow.jpg"),
    "https://kasai.ario.jp/event/1600006251/": ario_detail(
        "1600006251", "クリスマスだんぼーるめいろ＆ダイナソーふわふわ",
        "2026/12/05(土) 〜 2026/12/06(日) 2026/12/12(土) 〜 2026/12/13(日)", "10:00～17:00（16:30受付終了）",
        "3階 イベントスペース", "img_3se5jatxgy04k.jpg"),
    "https://kasai.ario.jp/event/1600006222/": ario_detail(
        "1600006222", "利生みすず　新曲「私の花」　ミニステージ＆特典会", "2026/12/09(水)", "①11:00～ ➁14:00～",
        "１階正面入口ウエストコート", "img_3sd7rfff70sgo.jpg"),
}


def fake_fetch(pages):
    def _fetch(url, params=None, timeout=15):
        html = pages.get(url)
        return (html, {"http_status": 200}) if html else (None, {"http_status": 404, "error": "not found"})
    return _fetch


class ArioKasaiTests(unittest.TestCase):
    def run_parser(self):
        with patch.object(app, "fetch_text", side_effect=fake_fetch(ARIO_PAGES)), patch.object(app, "TODAY", DEC4):
            return app.parse_ario_kasai()

    def test_fureai_festa_links_to_its_own_page_and_uses_its_poster(self):
        events, status = self.run_parser()
        fes = [e for e in events if e.title == "ふれあいフェスタ"]
        self.assertEqual(len(fes), 1)
        self.assertEqual(fes[0].url, "https://kasai.ario.jp/event/1600006276/")
        self.assertEqual(fes[0].image_url, "https://kasai.ario.jp/app/16/img/event/1600006276/img_3sgbq72j64aow.jpg")
        self.assertEqual((fes[0].start_date, fes[0].start_time, fes[0].end_time), ("2026-12-05", "10:00", "17:00"))
        self.assertIn("ウエストコート", fes[0].venue)
        self.assertIn("東葛西9-3-3", fes[0].address)

    def test_campaigns_and_banners_are_not_events(self):
        events, status = self.run_parser()
        self.assertFalse(any("OFF" in e.title or "nanaco" in e.title for e in events))
        self.assertFalse(any("bigbanner" in (e.image_url or "") for e in events))
        self.assertEqual(status["candidate_links"], 3)

    def test_multiple_periods_and_first_session_time(self):
        events, _ = self.run_parser()
        maze = sorted((e.start_date, e.end_date) for e in events if "だんぼーる" in e.title)
        self.assertEqual(maze, [("2026-12-05", "2026-12-06"), ("2026-12-12", "2026-12-13")])
        stage = [e for e in events if "利生みすず" in e.title][0]
        self.assertEqual((stage.start_date, stage.start_time), ("2026-12-09", "11:00"))

    def test_listing_banner_images_are_site_chrome(self):
        self.assertTrue(app.is_site_chrome_image("https://kasai.ario.jp/app/16/img/bigbanner/1600006266/img_3sfk2eakzycks.jpg"))
        self.assertFalse(app.is_site_chrome_image("https://kasai.ario.jp/app/16/img/event/1600006276/img_3sgbq72j64aow.jpg"))


class TsuruokaImageTests(unittest.TestCase):
    def test_tsuruoka_uses_the_users_photo_not_the_x_icon(self):
        self.assertTrue(app.TSURUOKA_IMAGE_URL.startswith("https://shulavan.github.io/img/tsuruokabussan.jpg"))
        self.assertTrue(app.is_site_chrome_image("https://www.city.tsuruoka.lg.jp/images/tw.gif"))
        self.assertFalse(app.is_site_chrome_image(app.TSURUOKA_IMAGE_URL))


class DateNotationTests(unittest.TestCase):
    def test_yearless_date_with_weekday_is_resolved_by_weekday(self):
        with patch.object(app, "TODAY", DEC4):
            self.assertEqual(app.parse_date_spans("12月26日(土)", require_year=True), [(date(2026, 12, 26),) * 2])
            self.assertEqual(app.parse_date_spans("12/20（日）", require_year=True), [(date(2026, 12, 20),) * 2])
            self.assertEqual(app.parse_date_spans("1月13日(水)", require_year=True), [(date(2027, 1, 13),) * 2])
            # 曜日が合わない・曜日なしは、年の根拠が無いので従来どおり採用しない
            self.assertEqual(app.parse_date_spans("12月26日(日)", require_year=True), [])
            self.assertEqual(app.parse_date_spans("12月26日", require_year=True), [])

    def test_weekday_overrides_publication_year_for_next_january(self):
        with patch.object(app, "TODAY", DEC4):
            self.assertEqual(app.parse_date_spans("1月10日(日)", base_year=2026, require_year=True),
                             [(date(2027, 1, 10),) * 2])

    def test_apostrophe_two_digit_year(self):
        with patch.object(app, "TODAY", DEC4):
            self.assertEqual(app.parse_date_spans("'26.12.20", require_year=True), [(date(2026, 12, 20),) * 2])

    def test_slash_without_weekday_is_not_a_date(self):
        with patch.object(app, "TODAY", DEC4):
            self.assertEqual(app.parse_date_spans("定員1/2まで", require_year=True), [])


MYPL_DETAIL = """<html><head><title>さくらパークカフェ | まいぷれ[江戸川区]</title>
<meta property="og:image" content="https://img2.mypl.net/image.php?id=365906&p=bti&s=1000_1000&op="></head><body>
<div id="sb-site"><div class="full_inner clearfix"><div class="co_main">
<p>まいぷれ[江戸川区]トップ でかけるイベント 地域のみんなで楽しむクリスマス！第5回さくらパークカフェ｜フリマ＆ワークショップ出店者も募集中！</p>
<p>掲載ご希望の方はこちら</p>
<h1>地域のみんなで楽しむクリスマス！第5回さくらパークカフェ｜フリマ＆ワークショップ出店者も募集中！</h1>
<img src="https://img2.mypl.net/image.php?id=365906&p=bti&s=375_250&op=" width="375" height="250">
<p>どなたでも入場無料のクリスマスイベントです。</p>
<table class="table01 table_gray w-full mb10"><tbody>
<tr><th class="w_20per">カテゴリ</th><td>季節のイベント、行事</td></tr>
<tr><th>開催日</th><td>2026年12月13日(日)<br>10:00～15:00<br> ※雨天・悪天候時は中止・順延（順延日：2026年12月20日(日)）</td></tr>
<tr><th>開催場所</th><td>江戸川区立東葛西さくら公園<br>東京都江戸川区東葛西4-10-1<br>東京メトロ東西線「葛西駅」より徒歩約10～13分</td></tr>
<tr><th>料金</th><td>入場は無料</td></tr></tbody></table>
<p>シェア</p><p>人気のキーワード</p><p>グルメ</p></div></div></div></body></html>"""


class MyplDetailTests(unittest.TestCase):
    def test_table_date_is_read_even_with_posting_link_above_title(self):
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(MYPL_DETAIL, "https://edogawa.mypl.net/event/00000481707/")
        self.assertEqual(d["spans"], [(date(2026, 12, 13), date(2026, 12, 13))])   # 順延日(12/20)は含めない
        self.assertEqual((d["start_time"], d["end_time"]), ("10:00", "15:00"))
        self.assertIn("東葛西4-10-1", d["address"] + d["venue"] + d["text"])


RECREATION_DETAIL = """<html><body><main><h1>12/20（日）「かけっこ教室」開催のお知らせ</h1>
<p>開催日：'26.12.20</p><p>第3日曜日 12月20日（日）の開催となります。</p>
<p>2025年度から毎月最終日曜日にファミリースポーツ広場トラックレーンエリアで開催しています。</p>
<img src="https://edogawa-recreation.com/wp-content/uploads/f70302cb68a6e084faf7b93753e9d86b.png"></main></body></html>"""

TOWERHALL_DETAIL = """<html><head><script type="application/ld+json">[{"@context":"http://schema.org","@type":"Event",
"name":"\\u7b2c70\\u56de\\u5927\\u59bb\\u5973\\u5b50\\u5927\\u5b66\\u5408\\u5531\\u56e3\\u5b9a\\u671f\\u6f14\\u594f\\u4f1a",
"startDate":"2026-12-06T13:30:00+09:00","endDate":"2026-12-06T16:00:00+09:00"}]</script></head>
<body><h1>第70回大妻女子大学合唱団定期演奏会</h1><p>12月6日13:30 - 16:00</p><p>施設名：大ホール</p>
<p>開催期日：2026年12月6日（日）</p><p>開場：13時00分</p><p>開演：13時30分</p><p>終演：16時00分</p>
<p>〒134-0091 東京都江戸川区船堀4-1-1</p></body></html>"""

TOWERHALL_JSONLD_ONLY = """<html><head><script type="application/ld+json">{"@type":"Event","name":"X",
"startDate":"2026-12-13T13:00:00+09:00","endDate":"2026-12-13T16:30:00+09:00"}</script></head>
<body><h1>第47回 江戸川区音楽祭</h1><p>入場料無料</p></body></html>"""


class OtherDetailFormatTests(unittest.TestCase):
    def test_recreation_park_apostrophe_year(self):
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(RECREATION_DETAIL, "https://edogawa-recreation.com/event/12-20/",
                                   default_venue="総合レクリエーション公園サービスセンター")
        self.assertEqual(d["spans"], [(date(2026, 12, 20), date(2026, 12, 20))])

    def test_towerhall_date_label_and_stage_times(self):
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(TOWERHALL_DETAIL, "https://www.towerhall.jp/event/tribe_events-7433/",
                                   default_venue="タワーホール船堀")
        self.assertEqual(d["spans"], [(date(2026, 12, 6), date(2026, 12, 6))])
        self.assertEqual(d["start_time"], "13:30")

    def test_towerhall_jsonld_fallback(self):
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(TOWERHALL_JSONLD_ONLY, "https://www.towerhall.jp/event/tribe_events-7346/",
                                   default_venue="タワーホール船堀")
        self.assertEqual(d["spans"], [(date(2026, 12, 13), date(2026, 12, 13))])
        self.assertEqual((d["start_time"], d["end_time"]), ("13:00", "16:30"))

    def test_towerhall_listing_reads_all_event_links(self):
        cfg = next(c for c in app.LISTING_SOURCES if c["name"] == "タワーホール船堀")
        self.assertTrue(cfg.get("accept_all_detail_links"))
        self.assertNotIn("アリオ葛西", [c["name"] for c in app.LISTING_SOURCES])


CULTURE_MONTH = """<html><body><table><tbody>
<tr><td> 27 </td><td> 土 </td><td><a href="https://edogawa-bunkacenter.jp/calendar/2027/01/999/">主催共催公演 江戸川区総合文化センター 休館中特別公演 新春コンサート</a></td><td>14:00開演（13:30開場）</td><td>有料</td><td>TEL</td></tr>
<tr><td> 10 </td><td> 日 </td><td><a href="https://edogawa-bunkacenter.jp/calendar/2027/01/998/">主催共催公演 1月10日より出品申込受付開始 第6回 えどがわ BOXART展 ＜作品募集＞</a></td><td>～1月31日（日）</td><td>無料</td><td>TEL</td></tr>
</tbody></table></body></html>"""
CULTURE_DETAIL = """<html><body><p>2026年4月から2027年11月まで江戸川区総合文化センターは休館中のため、小松川さくらホールにて開催します！</p>
<p>会場</p><p>小松川さくらホール（東大島駅より徒歩約10分）</p></body></html>"""


class CulturalCenterTests(unittest.TestCase):
    def test_offsite_special_performance_uses_detail_venue(self):
        pages = {"https://edogawa-bunkacenter.jp/calendar/2027/01/": CULTURE_MONTH,
                 "https://edogawa-bunkacenter.jp/calendar/2027/01/999/": CULTURE_DETAIL}
        seen = []

        def fake_append(events, status, **kw):
            seen.append((kw["title"], kw["venue"], kw["spans"]))
        with patch.object(app, "fetch_text", side_effect=fake_fetch(pages)), patch.object(app, "TODAY", DEC4), \
             patch.object(app, "_append_direct_event", side_effect=fake_append):
            app.parse_cultural_center_calendar(months=3)
        self.assertEqual(len(seen), 1)                      # 作品募集は催しとして扱わない
        self.assertIn("休館中特別公演", seen[0][0])
        self.assertEqual(seen[0][1], "小松川さくらホール")
        self.assertEqual(seen[0][2], [(date(2027, 1, 27), date(2027, 1, 27))])


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertRegex(app.APP_VERSION, r"^3\.2\.(3[4-9]|[4-9]\d)$")   # v3.2.35 以降も通るように


if __name__ == "__main__":
    unittest.main()


# ---------------- 区公式優先の重複統合 ----------------
def _ev(title, source, category, **kw):
    base = dict(title=title, start_date="2026-12-05", end_date="2026-12-05", venue="", address="", url="",
                category=category, source=source)
    base.update(kw)
    return app.Event(**base)


class OfficialFirstMergeTests(unittest.TestCase):
    def test_fureai_festa_merges_into_the_ward_record_and_fills_blanks(self):
        official = _ev("江戸川区障害者週間イベント みんなで楽しむふれあいフェスタ2026inアリオ葛西",
                       "江戸川区公式イベントカレンダー", "区公式", venue="アリオ葛西1階ウエストコート",
                       address="東京都江戸川区東葛西9-3-3", url="https://www.city.edogawa.tokyo.jp/event/1205ario.html",
                       image_url="https://www.city.edogawa.tokyo.jp/images/75127/1205ario1.jpg", priority=1)
        ario = _ev("ふれあいフェスタ", "アリオ葛西", "商業施設", venue="アリオ葛西 1階 正面入口ウエストコート，1階 GU前",
                   address="東京都江戸川区東葛西9-3-3", url="https://kasai.ario.jp/event/1600006276/",
                   start_time="10:00", end_time="17:00", description="ステージプログラム・体験コーナー",
                   image_url="https://kasai.ario.jp/app/16/img/event/1600006276/img_3sgbq72j64aow.jpg", priority=8)
        merged = app.merge_events([ario, official])
        self.assertEqual(len(merged), 1)
        ev = merged[0]
        self.assertEqual(ev.title, official.title)                       # 区公式の題名・リンク・画像を優先
        self.assertEqual(ev.url, "https://www.city.edogawa.tokyo.jp/event/1205ario.html")
        self.assertEqual(ev.image_url, "https://www.city.edogawa.tokyo.jp/images/75127/1205ario1.jpg")
        self.assertEqual(ev.category, "区公式")
        self.assertEqual((ev.start_time, ev.end_time), ("10:00", "17:00"))   # 区公式に無い時刻はアリオから補完
        self.assertIn("ステージ", ev.description)
        self.assertIn("https://kasai.ario.jp/event/1600006276/", ev.source_urls)

    def test_official_empty_image_is_filled_from_duplicate(self):
        official = _ev("みんなで楽しむふれあいフェスタ2026inアリオ葛西", "江戸川区公式イベントカレンダー", "区公式",
                       venue="アリオ葛西", address="東京都江戸川区東葛西9-3-3", url="https://www.city.edogawa.tokyo.jp/event/x.html")
        ario = _ev("ふれあいフェスタ", "アリオ葛西", "商業施設", venue="アリオ葛西", address="東京都江戸川区東葛西9-3-3",
                   url="https://kasai.ario.jp/event/1600006276/", image_url="https://kasai.ario.jp/app/16/img/event/1600006276/a.jpg")
        ev = app.merge_events([official, ario])[0]
        self.assertEqual(ev.url, "https://www.city.edogawa.tokyo.jp/event/x.html")
        self.assertEqual(ev.image_url, "https://kasai.ario.jp/app/16/img/event/1600006276/a.jpg")

    def test_short_title_alone_does_not_merge_different_places_or_two_private_sources(self):
        official = _ev("みんなで楽しむふれあいフェスタ2026", "江戸川区公式イベントカレンダー", "区公式",
                       venue="グリーンパレス", address="東京都江戸川区松島1-38-1")
        ario = _ev("ふれあいフェスタ", "アリオ葛西", "商業施設", venue="アリオ葛西", address="東京都江戸川区東葛西9-3-3")
        self.assertEqual(len(app.merge_events([official, ario])), 2)
        a = _ev("クリスマスコンサート", "タワーホール船堀", "区内公共・文化", venue="タワーホール船堀", address="江戸川区船堀4-1-1")
        b = _ev("Xマスクリスマスコンサートとオペラ", "江戸川まいぷれ", "地域・まいぷれ", venue="タワーホール船堀", address="江戸川区船堀4-1-1")
        self.assertFalse(app.official_covers(a, b))


# ---------------- クボタスピアーズ（えどりく開催のみ） ----------------
SPEARS = """<html><body><main>
<div class="match"><p class="date"><span>2026</span><span>12.13</span></p><p>Sun / 14:30</p>
 <table><tr><td><img alt="クボタスピアーズ船橋・東京ベイ"></td><td>-<br>VS<br>-</td><td><img alt="ヤマハ静岡ブルーレヴズ"></td></tr></table>
 <p><a href="https://league-one.jp/stadium/8">東京 秩父宮ラグビー場</a></p></div>
<div class="match"><p class="date"><span>2027</span><span>01.16</span></p><p>Sat / 14:30</p>
 <table><tr><td><img alt="クボタスピアーズ船橋・東京ベイ"></td><td>-<br>VS<br>-</td><td><img alt="三菱重工相模原ダイナボアーズ"></td></tr></table>
 <p>NTT ジャパンラグビー リーグワン 2026-27</p><p><a href="https://league-one.jp/stadium/4">東京 スピアーズえどりくフィールド</a></p></div>
<div class="match"><p class="date"><span>2027</span><span>03.13</span></p><p>Sat / 00:00 試合時間未定</p>
 <table><tr><td><img alt="クボタスピアーズ船橋・東京ベイ"></td><td>-</td><td><img alt="リコーブラックラムズ東京"></td></tr></table>
 <p><a href="https://league-one.jp/stadium/4">東京 スピアーズえどりくフィールド</a></p></div>
</main></body></html>"""


class SpearsTests(unittest.TestCase):
    def test_only_edoriku_games(self):
        with patch.object(app, "fetch_text", side_effect=fake_fetch({"https://www.kubota-spears.com/calendar/2026/": SPEARS})), \
             patch.object(app, "TODAY", DEC4):
            events, status = app.parse_spears_edoriku()
        got = [(e.start_date, e.start_time, e.title) for e in events]
        self.assertEqual(got[0], ("2027-01-16", "14:30", "クボタスピアーズ船橋・東京ベイ vs 三菱重工相模原ダイナボアーズ"))
        self.assertEqual(got[1][:2], ("2027-03-13", None))       # 「00:00 試合時間未定」は時刻なし
        self.assertNotIn("2026-12-13", [x[0] for x in got])       # 秩父宮開催は対象外
        self.assertTrue(all("清新町" in e.address for e in events))


# ---------------- 船堀シネパル ----------------
CINEPAL = """<html><body><main><h2>上映中の作品</h2>
<h4>わたしの知らない子どもたち</h4><img src="/tower/wp-content/uploads/2024/02/main-1.jpg"><p>上映中</p>
<p><strong>【 12月4日(金)～12月24日(木) 】</strong></p><p>① 10時30分</p><p><strong>12月24日(木)終了 150分</strong></p>
<p><a href="https://k2pic.com/film/wsk">公式HP</a></p>
<h4>ゴジラ-0.0</h4><img src="/tower/wp-content/uploads/2024/12/godzilla.jpg"><p>上映中</p>
<p><strong>【 11月3日(火)～12月24日(木) 】</strong></p><p>① 10時00分　② 12時50分　③ 15時40分　④ 18時30分</p>
<h4>SUKIYAKI 上を向いて歩こう</h4><img src="/tower/wp-content/uploads/2025/09/sukiyaki.jpg"><p><strong>2026年12月25日(金)よりロードショー</strong></p>
</main></body></html>"""


class CinepalTests(unittest.TestCase):
    def test_films_become_period_events_with_showtimes(self):
        with patch.object(app, "fetch_text", side_effect=fake_fetch({app.CINEPAL_URL: CINEPAL})), patch.object(app, "TODAY", DEC4):
            events, status = app.parse_cinepal()
        by = {e.title: e for e in events}
        self.assertEqual(set(by), {"わたしの知らない子どもたち", "ゴジラ-0.0"})   # v3.2.37: 分類「映画」は末尾の [映画] だけ
        w = by["わたしの知らない子どもたち"]
        self.assertEqual((w.start_date, w.end_date), ("2026-12-04", "2026-12-24"))
        self.assertIn("10:30", w.description)
        self.assertEqual(w.image_url, "https://www.towerhall.jp/tower/wp-content/uploads/2024/02/main-1.jpg")
        g = by["ゴジラ-0.0"]
        self.assertEqual(g.start_date, "2026-11-03")
        self.assertIn("10:00 / 12:50 / 15:40 / 18:30", g.description)
        self.assertIsNone(g.start_time)                          # 期間は終日扱い（回ごと・日ごとに分けない）


# ---------------- AI取得元（ライブハウス・劇団・東京23FC） ----------------
class AiPageSourceTests(unittest.TestCase):
    def test_new_sources_are_registered(self):
        import edogawa_ai_sources as ai
        names = {x["name"] for x in ai.PAGE_SOURCES}
        self.assertTrue({"ライブシアターオルフェウス", "BUSHBASH", "劇団フーダニット", "東京23FC（えどりく開催）"} <= names)

    def test_23fc_keeps_only_edoriku_games(self):
        import edogawa_ai_sources as ai
        src = next(x for x in ai.PAGE_SOURCES if x["name"].startswith("東京23FC"))
        parsed = {"events": [
            {"date": "2027-01-17", "title": "東京23FC vs A", "start_time": "13:00", "end_time": "", "venue": "スピアーズえどりくフィールド",
             "address": "", "kind": "event", "notes": "", "weekday": "日", "confidence": 0.95, "evidence": "スピアーズえどりくフィールド"},
            {"date": "2027-01-24", "title": "東京23FC vs B", "start_time": "13:00", "end_time": "", "venue": "味の素フィールド西が丘",
             "address": "", "kind": "event", "notes": "", "weekday": "日", "confidence": 0.95, "evidence": "味の素フィールド西が丘"}]}
        status, events = {"accepted": 0, "rejected": {}}, []
        with patch.object(app, "TODAY", DEC4):
            ai._accept_rows(app, parsed, source_name="AI告知文: 東京23FC", url="https://tokyo23fc.jp/result/", venue_default="",
                            address_default="", category="スポーツ観戦", priority=4, grounding_text=None, status=status,
                            events=events, seen=set(), venue_filter=src["venue_filter"], venue_override=src["venue_override"])
        self.assertEqual([e.title for e in events], ["東京23FC vs A"])
        self.assertIn("清新町", events[0].address)
        self.assertEqual(status["rejected"].get("outside_target_venue"), 1)

    def test_bushbash_month_pages(self):
        import edogawa_ai_sources as ai
        src = next(x for x in ai.PAGE_SOURCES if x["name"] == "BUSHBASH")
        fetched = []

        class Fake:
            TODAY = DEC4
            norm = staticmethod(app.norm)

            @staticmethod
            def fetch_text(url, timeout=15):
                fetched.append(url)
                return None, {"http_status": 404}
        ai.discover_page_candidates(Fake, [src], {"page_sources": []})
        self.assertEqual(fetched, ["https://bushbash.org/schedule/2026/12/", "https://bushbash.org/schedule/2027/01/"])


# ---------------- 地下鉄博物館・関口美術館（期間の催し） ----------------
def _row(**kw):
    base = {"date": "", "end_date": "", "title": "", "start_time": "", "end_time": "", "venue": "", "address": "",
            "kind": "event", "notes": "", "weekday": "", "confidence": 0.95, "evidence": ""}
    base.update(kw)
    return base


class MuseumPeriodTests(unittest.TestCase):
    def run_rows(self, src_name, rows):
        import edogawa_ai_sources as ai
        src = next(x for x in ai.PAGE_SOURCES if x["name"] == src_name)
        status, events = {"accepted": 0, "rejected": {}}, []
        with patch.object(app, "TODAY", DEC4), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.66, 139.87, "test")):
            ai._accept_rows(app, {"events": rows}, source_name=f"AI告知文: {src_name}", url=src["pages"][0],
                            venue_default=src.get("venue", ""), address_default=src.get("address", ""),
                            category=src["category"], priority=src["priority"], grounding_text=None, status=status,
                            events=events, seen=set(), ward_confirmed=True, venue_address_map=src.get("venue_address_map"))
        return events, status

    def test_subway_museum_special_exhibition_is_one_period_event(self):
        events, _ = self.run_rows("地下鉄博物館", [_row(
            date="2026-12-15", end_date="2027-03-14", weekday="火",
            title="特別展「東京メトロ東西線とJR線 相互直通運転60年のあゆみ展 東西線を走ったパープルライン」")])
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0].start_date, events[0].end_date), ("2026-12-15", "2027-03-14"))
        self.assertIn("東葛西6-3-1", events[0].address)

    def test_ongoing_exhibition_is_kept_and_buildings_get_their_own_address(self):
        events, status = self.run_rows("関口美術館", [
            _row(date="2026-11-14", end_date="2027-03-14", weekday="土", venue="関口美術館 東館",
                 title="印象派の夜明け前 バルビゾン派 Barbizon"),
            _row(date="2026-10-31", end_date="2027-03-14", weekday="土", venue="関口美術館",
                 title="柳原義達の世界・人体"),
            _row(date="2026-05-16", end_date="2026-08-11", weekday="土", venue="関口美術館 東館", title="終了した展覧会")])
        by = {e.title: e for e in events}
        self.assertIn("中葛西6-15-7", by["印象派の夜明け前 バルビゾン派 Barbizon"].address)
        self.assertIn("中葛西6-7-12", by["柳原義達の世界・人体"].address)
        self.assertEqual(by["柳原義達の世界・人体"].start_date, "2026-10-31")     # 開催中なので残す
        self.assertEqual(status["rejected"].get("past_event"), 1)


# ---------------- v3.2.31: v3.2.30 の実データ（ics 357件）で見つかった問題 ----------------
class V3231RealDataTests(unittest.TestCase):
    def test_page_top_buttons_are_not_event_images(self):
        self.assertTrue(app.is_site_chrome_image("https://static.mypl.net/common/base/images/co_gotop.png"))
        self.assertTrue(app.is_site_chrome_image("https://www.towerhall.jp/tower/wp-content/themes/twp/img/pagetop.png"))

    def test_mypl_uses_og_image(self):
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(MYPL_DETAIL.replace("<p>シェア</p>", '<img src="https://static.mypl.net/common/base/images/co_gotop.png"><p>シェア</p>'),
                                   "https://edogawa.mypl.net/event/00000481707/")
        self.assertIn("image.php?id=365906", d["image_url"])

    def test_listing_url_shared_by_several_events_is_not_backfilled(self):
        evs = [_ev("eyelet", "AI告知文: BUSHBASH", "ライブ・音楽", url="https://bushbash.org/schedule/2026/12/"),
               _ev("芋煮会", "AI告知文: BUSHBASH", "ライブ・音楽", url="https://bushbash.org/schedule/2026/12/")]
        with patch.object(app, "fetch_image_for_page", return_value="https://bushbash.org/wp-content/uploads/2026/12/261204.jpeg") as f:
            app.backfill_images(evs)
        f.assert_not_called()
        self.assertTrue(all(e.image_url is None for e in evs))

    def test_ai_title_cleanup(self):
        import edogawa_ai_sources as ai
        self.assertEqual(ai.clean_ai_title("芋煮会 (芋煮会)"), "芋煮会")
        self.assertEqual(ai.clean_ai_title("EXPLOSION GUT presents (tba)"), "EXPLOSION GUT presents")
        self.assertEqual(ai.clean_ai_title("eyelet (eyelet / FIXED / SESTEAR)"), "eyelet (FIXED / SESTEAR)")
        self.assertEqual(ai.clean_ai_title("tba", "AI告知文: BUSHBASH"), "BUSHBASH 公演（内容未定）")

    def test_location_arrows_removed(self):
        self.assertEqual(app.clean_location_text("大ホール < < < < < 江戸川区船堀4丁目1番1号"), "大ホール 江戸川区船堀4丁目1番1号")

    def test_music_festival_official_and_hall_records_merge(self):
        official = _ev("第2回江戸川区文化芸術祭 音楽祭", "江戸川区公式イベントカレンダー", "区公式", start_date="2026-12-13",
                       end_date="2026-12-13", venue="タワーホール船堀 大ホール(5階)", address="江戸川区船堀四丁目1番1号",
                       url="https://www.city.edogawa.tokyo.jp/event/261213grandart_ongakusai.html")
        hall = _ev("第47回 江戸川区音楽祭", "タワーホール船堀", "区内文化", start_date="2026-12-13", end_date="2026-12-13",
                   venue="大ホール", address="江戸川区船堀4丁目1番1号", start_time="13:00", end_time="16:30",
                   url="https://www.towerhall.jp/event/tribe_events-7346/")
        merged = app.merge_events([hall, official])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].title, "第2回江戸川区文化芸術祭 音楽祭")
        self.assertEqual((merged[0].start_time, merged[0].end_time), ("13:00", "16:30"))

    def test_closed_application_page_keeps_its_title_not_a_field_heading(self):
        html = """<html><body><main><h1>【申込は終了しました】活き活きけんこう塾 東部区民館</h1>
        <h2>開催日時</h2><p>2027年2月2日(火曜日)10時00分から11時15分</p><h2>持ち物</h2><p>タオル</p></main></body></html>"""
        with patch.object(app, "TODAY", DEC4):
            d = app.extract_detail(html, "https://www.city.edogawa.tokyo.jp/event/261006ikiiki.html")
        self.assertNotEqual(d["title"], "持ち物")
        self.assertTrue(app.is_non_event_page("持ち物"))

    def test_cultural_center_badges_are_removed_from_titles(self):
        month = CULTURE_MONTH.replace("主催共催公演 江戸川区総合文化センター 休館中特別公演 新春コンサート",
                                      "主催共催公演 1月10日より先行発売開始 江戸川区総合文化センター 休館中特別公演 新春コンサート")
        pages = {"https://edogawa-bunkacenter.jp/calendar/2027/01/": month,
                 "https://edogawa-bunkacenter.jp/calendar/2027/01/999/": CULTURE_DETAIL}
        seen = []
        with patch.object(app, "fetch_text", side_effect=fake_fetch(pages)), patch.object(app, "TODAY", DEC4), \
             patch.object(app, "_append_direct_event", side_effect=lambda ev, st, **kw: seen.append(kw["title"])):
            app.parse_cultural_center_calendar(months=3)
        self.assertEqual(seen, ["江戸川区総合文化センター 休館中特別公演 新春コンサート"])

    def test_spears_opponent_from_logo_file_name_and_time_before_date(self):
        html = """<html><body><div class="m"><p>Sat / 14:30</p><p><span>2027</span><span>01.16</span></p>
        <img src="/lib/cmn_img/teamIcon/team_ml/spears.png"><img src="/lib/cmn_img/teamIcon/team_ml/dynaboars.png">
        <a href="https://league-one.jp/stadium/4">東京 スピアーズえどりくフィールド</a></div></body></html>"""
        with patch.object(app, "fetch_text", side_effect=fake_fetch({"https://www.kubota-spears.com/calendar/2026/": html})), \
             patch.object(app, "TODAY", DEC4):
            events, _ = app.parse_spears_edoriku()
        self.assertEqual((events[0].title, events[0].start_time),
                         ("クボタスピアーズ船橋・東京ベイ vs 三菱重工相模原ダイナボアーズ", "14:30"))

    def test_cinepal_reads_every_film_even_when_poster_precedes_title(self):
        html = """<html><body><main><h2>上映作品</h2>
        <img src="/up/a.jpg"><h4>わたしの知らない子どもたち</h4><p>上映中</p><p>【 12月4日(金)～12月24日(木) 】</p><p>① 10時30分</p>
        <img src="/up/b.jpg"><h4>太陽を盗んだ男／4Kデジタルリマスター</h4><p>上映中</p><p><b>【 12月4日(金)～12月24日(木) 】</b></p><p>① 13時40分 ② 18時00分</p>
        <img src="/up/c.jpg"><h4>ゴジラ-0.0</h4><p>【 11月3日(火)～12月24日(木) 】</p><p>① 10時00分</p></main></body></html>"""
        with patch.object(app, "fetch_text", side_effect=fake_fetch({app.CINEPAL_URL: html})), patch.object(app, "TODAY", DEC4):
            events, status = app.parse_cinepal()
        self.assertEqual(len(events), 3, status)
        taiyo = next(e for e in events if "太陽を盗んだ男" in e.title)
        self.assertIn("13:40 / 18:00", taiyo.description)
        self.assertIn("/up/b.jpg", taiyo.image_url)


# ---------------- v3.2.32: v3.2.31 の ics（373件）で残っていた重複 ----------------
class V3232DuplicateTests(unittest.TestCase):
    def _pair(self, t_official, t_other, other_source, **kw):
        official = _ev(t_official, "江戸川区公式イベントカレンダー", "区公式", latitude=35.653355, longitude=139.880692,
                       venue=kw.get("v1", "アリオ葛西1階ウエストコート"), address=kw.get("a1", "江戸川区東葛西9丁目3番地3号"),
                       start_time=kw.get("t1"), url="https://www.city.edogawa.tokyo.jp/event/x.html")
        other = _ev(t_other, other_source, kw.get("cat2", "区公式"), latitude=35.653355, longitude=139.880692,
                    venue=kw.get("v2", "アリオ葛西ウエストコート"), address=kw.get("a2", "アリオ葛西(東京都江戸川区東葛西9-3-3)"),
                    start_time=kw.get("t2"), url="https://www.city.edogawa.tokyo.jp/documents/71775/hp1112.pdf")
        return app.merge_events([other, official])

    def test_sdgs_pdf_copy_of_fureai_festa_merges_into_ward_calendar(self):
        merged = self._pair("江戸川区障害者週間イベント みんなで楽しむふれあいフェスタ2026inアリオ葛西",
                            "江戸川区障害者週間イベント ふれあいフェスタ2026", "AI資料: SDGsシーズン 事業・イベント一覧", t1="10:00")
        self.assertEqual([e.title for e in merged], ["江戸川区障害者週間イベント みんなで楽しむふれあいフェスタ2026inアリオ葛西"])
        self.assertEqual(merged[0].source, "江戸川区公式イベントカレンダー")

    def test_same_title_from_sdgs_pdf_merges(self):
        merged = self._pair("2026えどがわボランティアフェスティバル", "2026えどがわボランティアフェスティバル",
                            "AI資料: SDGsシーズン 事業・イベント一覧")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "江戸川区公式イベントカレンダー")

    def test_modifier_in_title_still_merges_same_place(self):
        merged = self._pair("新川さくら館 いきいきひろば健康講座", "100歳になってもしっかり歩く「いきいきひろば健康講座」",
                            "AI告知文: 新川さくら館", cat2="区内文化", v1="新川さくら館", a1="江戸川区船堀7丁目15番12号",
                            v2="新川さくら館", a2="江戸川区船堀7丁目15番12号")
        self.assertEqual([e.title for e in merged], ["新川さくら館 いきいきひろば健康講座"])

    def test_different_festivals_on_same_day_stay_separate(self):
        a = _ev("江戸川区障害者週間イベント みんなで楽しむふれあいフェスタ2026inアリオ葛西", "江戸川区公式イベントカレンダー", "区公式",
                venue="アリオ葛西", address="江戸川区東葛西9丁目3番地3号", latitude=35.653355, longitude=139.880692)
        b = _ev("葛西臨海公園パークアウトドアフェスタ2026 ~みんなで楽しむスポーツ体験~", "江戸川まいぷれ", "地域・まいぷれ",
                venue="葛西臨海公園", address="江戸川区臨海町6丁目", latitude=35.642514, longitude=139.859812)
        self.assertEqual(len(app.merge_events([a, b])), 2)

    def test_ai_documents_rank_below_ward_calendar(self):
        doc = _ev("x", "AI資料: SDGsシーズン 事業・イベント一覧", "区公式")
        self.assertEqual(app._source_rank(doc), 1)

    def test_events_from_the_same_pdf_are_not_merged_by_url(self):
        pdf = "https://www.city.edogawa.tokyo.jp/documents/71775/hp1112.pdf"
        official = _ev("2026えどがわボランティアフェスティバル", "江戸川区公式イベントカレンダー", "区公式",
                       venue="タワーホール船堀", address="江戸川区船堀4丁目1番1号", url="https://www.city.edogawa.tokyo.jp/event/v.html")
        copy = _ev("2026えどがわボランティアフェスティバル", "AI資料: SDGsシーズン 事業・イベント一覧", "区公式",
                   venue="タワーホール船堀", address="江戸川区船堀4丁目1番1号", url=pdf)
        other = _ev("サイエンスショー", "AI資料: SDGsシーズン 事業・イベント一覧", "区公式",
                    venue="中央図書館", address="江戸川区中央3丁目1番3号", url=pdf)
        merged = app.merge_events([copy, other, official])
        self.assertEqual(sorted(e.title for e in merged), ["2026えどがわボランティアフェスティバル", "サイエンスショー"])


# ---------------- v3.2.33 ----------------
SPEARS_MONTH = """<html><body><h2>2026年12月</h2><table>
<tr><th>日</th><th>曜</th><th></th></tr>
<tr><td>2</td><td>WED</td><td>CSR<br>クボタスピアーズアカデミー（江戸川クラス）<br>BIRTHDAY<br>立川理道選手</td></tr>
<tr><td>13</td><td>SUN</td><td>GAME<br>NTTリーグワン2026-27　第1節 ヤマハ静岡ブルーレヴズ戦<br>EVENT<br>船橋市パブリックビューイングイベント</td></tr>
<tr><td>18</td><td>FRI</td><td>TRAINING<br>トレーニング<br>EVENT<br>葛西警察署防犯イベント</td></tr>
</table></body></html>"""


class V3233Tests(unittest.TestCase):
    def test_spears_monthly_schedule_picks_ward_events_only(self):
        pages = {"https://www.kubota-spears.com/schedule/index.php": SPEARS_MONTH}
        with patch.object(app, "fetch_text", side_effect=fake_fetch(pages)), patch.object(app, "TODAY", DEC4), \
             patch.object(app, "geocode_edogawa_location", return_value=(35.66, 139.87, "test")):
            events, status = app.parse_spears_schedule()
        self.assertEqual([(e.start_date, e.title) for e in events],
                         [("2026-12-18", "葛西警察署防犯イベント(クボタスピアーズ参加)")])
        self.assertIn("東葛西6-39-1", events[0].address)
        self.assertIn("会場・時間は掲載されていない", events[0].description)

    def test_cinepal_period_split_across_elements(self):
        html = """<html><body><main><h2>上映中の作品</h2>
        <h4>わたしの知らない子どもたち</h4><img src="/up/a.jpg"><p>上映中</p>
        <p><strong>【 12月4日(金)</strong><strong>～12月24日(木) 】</strong></p><p>① 10時30分</p>
        <h4>太陽を盗んだ男／4Kデジタルリマスター</h4><img src="/up/b.jpg"><p>上映中</p>
        <p><strong>【 12月4日(金)～</strong><span>12月24日(木) 】</span></p><p>① 13時40分　② 18時00分</p>
        <h4>ゴジラ-0.0</h4><img src="/up/c.jpg"><p><strong>【 11月3日(火)～12月24日(木) 】</strong></p><p>① 10時00分</p>
        <h4>SUKIYAKI 上を向いて歩こう</h4><p>2026年12月25日(金)よりロードショー</p></main></body></html>"""
        with patch.object(app, "fetch_text", side_effect=fake_fetch({app.CINEPAL_URL: html})), patch.object(app, "TODAY", DEC4):
            events, status = app.parse_cinepal()
        titles = sorted(e.title for e in events)
        self.assertEqual(len(titles), 3, status)
        taiyo = next(e for e in events if "太陽を盗んだ男" in e.title)
        self.assertIn("13:40 / 18:00", taiyo.description)
        self.assertTrue(taiyo.image_url.endswith("/up/b.jpg"))
        self.assertEqual(next(e for e in events if "子どもたち" in e.title).image_url, "https://www.towerhall.jp/up/a.jpg")


# ---------------- v3.2.34: 地下鉄博物館・関口美術館 ----------------
class V3234Tests(unittest.TestCase):
    def test_manual_events_file_ships_the_subway_museum_exhibition(self):
        with patch.object(app, "TODAY", DEC4):
            events, status = app.parse_manual_events()
        self.assertEqual(status["accepted"], 1, status)
        ev = events[0]
        self.assertEqual((ev.start_date, ev.end_date), ("2026-12-15", "2027-03-14"))
        self.assertEqual(ev.url, "https://www.chikahaku.jp/event/2026/special-2026_1215_0314.html")
        self.assertIn("東葛西6-3-1", ev.address)
        self.assertEqual(app._source_rank(ev), 0)

    def test_manual_rows_disappear_after_end_date(self):
        with patch.object(app, "TODAY", date(2027, 3, 15)):
            events, status = app.parse_manual_events()
        self.assertEqual(events, [])
        self.assertEqual(status["rejected"].get("past_event"), 1)

    def test_unreachable_site_falls_back_to_gemini_url_context(self):
        import edogawa_ai_sources as ai
        src = next(x for x in ai.PAGE_SOURCES if x["name"] == "地下鉄博物館")

        class Fake:
            TODAY = DEC4
            norm = staticmethod(app.norm)

            @staticmethod
            def fetch_text(url, timeout=15):
                return None, {"error": "ConnectTimeout"}
        status = {"page_sources": []}
        cands = ai.discover_page_candidates(Fake, [src], status)
        self.assertEqual(len(cands), 1)
        self.assertTrue(cands[0]["url_context"])
        self.assertEqual(cands[0]["url"], "https://www.chikahaku.jp/event/")

    def test_sekiguchi_top_page_date_format_counts_as_dated(self):
        import edogawa_ai_sources as ai
        src = next(x for x in ai.PAGE_SOURCES if x["name"] == "関口美術館")
        page = ("<html><body><p>【本館】戦後日本を代表する彫刻家「柳原義達の世界・人体」</p><p>10.31－2027. 3.14</p>"
                "<p>11：00－16：00 休館日 月曜日</p><p>【東館】印象派の夜明け前 バルビゾン派</p><p>11.14(土)－2027. 3.14(日)</p>"
                "<p>美術館という特別な空間で作品を発表してみませんか。葛西駅から徒歩10分。</p></body></html>")
        status = {"page_sources": []}

        class Fake:
            TODAY = DEC4
            norm = staticmethod(app.norm)

            @staticmethod
            def fetch_text(url, timeout=15):
                return (page, {"http_status": 200}) if url == "http://www.bbcc.co.jp/" else (None, {"http_status": 404})
        cands = ai.discover_page_candidates(Fake, [src], status)
        self.assertTrue(any(c["url"] == "http://www.bbcc.co.jp/" for c in cands), status)


# ======================================================================
# test_edogawa_stadium_gemini.py
# ======================================================================
import unittest
from datetime import date

from edogawa_stadium_gemini import (
    discover_media_urls,
    find_month_article,
    validate_result,
)


class DiscoveryTests(unittest.TestCase):
    def test_find_month_article(self):
        html = '''<a href="/old/">2025年11月 大会等予定表</a>
        <a href="/2026-11/">2026(令和8)年 11月 大会等予定表</a>'''
        self.assertEqual(
            find_month_article(html, 2026, 11, "https://example.jp/base/"),
            "https://example.jp/2026-11/",
        )

    def test_extracts_images_and_pdf_and_deduplicates(self):
        html = '''<img src="/a.jpg"><img data-src="/b.webp">
        <a href="/c.pdf">PDF</a><a href="/a.jpg">same</a>
        <img src="data:image/png;base64,xxx">'''
        self.assertEqual(
            discover_media_urls(html, "https://example.jp/article/"),
            ["https://example.jp/a.jpg", "https://example.jp/b.webp", "https://example.jp/c.pdf"],
        )


class ValidationTests(unittest.TestCase):
    def base(self):
        return {
            "venue": "江戸川区球場", "year": 2026, "month": 11,
            "events": [{
                "date": "2026-11-02", "weekday": "月", "title": "全部個人タクシー軟式野球大会",
                "event_type": "大会", "status": "開催予定",
                "start_time": None, "end_time": None, "notes": "",
                "confidence": 0.98,
            }], "warnings": [],
        }

    def test_valid_unknown_times_are_allowed(self):
        self.assertEqual(validate_result(self.base(), 2026, 11), [])

    def test_rejects_weekday_mismatch(self):
        data = self.base()
        data["events"][0]["weekday"] = "火"
        self.assertTrue(any("曜日が日付と一致" in x for x in validate_result(data, 2026, 11)))

    def test_rejects_low_confidence(self):
        data = self.base()
        data["events"][0]["confidence"] = 0.5
        self.assertTrue(any("人手確認" in x for x in validate_result(data, 2026, 11)))

    def test_rejects_wrong_month(self):
        data = self.base()
        data["events"][0]["date"] = "2026-12-02"
        self.assertTrue(any("対象月外" in x for x in validate_result(data, 2026, 11)))

    def test_rejects_invalid_time(self):
        data = self.base()
        data["events"][0]["start_time"] = "25:90"
        self.assertTrue(any("時刻形式" in x for x in validate_result(data, 2026, 11)))

    def test_rejects_duplicate_event(self):
        data = self.base()
        data["events"].append(dict(data["events"][0]))
        self.assertTrue(any("重複" in x for x in validate_result(data, 2026, 11)))

    def test_rejects_end_before_start(self):
        data = self.base()
        data["events"][0]["start_time"] = "15:00"
        data["events"][0]["end_time"] = "09:00"
        self.assertTrue(any("終了時刻" in x for x in validate_result(data, 2026, 11)))


if __name__ == "__main__":
    import unittest
    unittest.main()


class V3237TitleLabelTests(unittest.TestCase):
    """v3.2.37: 題名の先頭のラベルを末尾へ（カレンダーの月表示で先頭の数文字しか見えないため）。"""

    def test_film_label_is_dropped_because_category_is_shown_at_the_end(self):
        e = app.Event(title="ゴジラ-0.0", start_date="2026-11-03", end_date="2026-12-24", venue="船堀シネパル",
                      address="", url="https://www.towerhall.jp/movie/", category="映画")
        ics = app.build_ics([e])
        self.assertIn("SUMMARY:ゴジラ-0.0 [映画]", ics)
        self.assertEqual(app.move_leading_labels("【映画】ゴジラ-0.0", "映画"), "ゴジラ-0.0")

    def test_leading_labels_move_to_the_end(self):
        m = app.move_leading_labels
        self.assertEqual(m("【小岩】環境をよくする絵画コンクール作品展示", "区公式"), "環境をよくする絵画コンクール作品展示【小岩】")
        self.assertEqual(m("【全2回講座】どんな紙ができるかな", "区公式"), "どんな紙ができるかな【全2回講座】")
        self.assertEqual(m("【ライブ配信/アーカイブ配信】第78回人権週間行事 講演と映画のつどい", "区公式"),
                         "第78回人権週間行事 講演と映画のつどい【ライブ配信/アーカイブ配信】")
        self.assertEqual(m("[EDONOWA]自分に合った販路の見つけ方", "区公式"), "自分に合った販路の見つけ方[EDONOWA]")
        self.assertEqual(m("【NEW】【小岩】作品展", "区公式"), "作品展【小岩】")

    def test_notice_decorations_are_dropped(self):
        self.assertEqual(app.move_leading_labels("【まもなく!】12/5(土)学校説明会を実施します!", "学校公開"),
                         "12/5(土)学校説明会を実施します!")

    def test_quoted_names_and_label_only_titles_are_kept(self):
        m = app.move_leading_labels
        self.assertEqual(m("「なるとキッチン」のキッチンカー出店!", "商業施設"), "「なるとキッチン」のキッチンカー出店!")
        self.assertEqual(m("「いつまでも動けるからだづくり」パネル展", "区公式"), "「いつまでも動けるからだづくり」パネル展")
        self.assertEqual(m("【映画】", "映画"), "【映画】")

    def test_finalize_titles_counts_changes(self):
        evs = [app.Event(title="【小岩】作品展示", start_date="2026-12-10", end_date="2026-12-10", venue="", address="",
                         url="", category="区公式"),
               app.Event(title="作品展示", start_date="2026-12-10", end_date="2026-12-10", venue="", address="",
                         url="", category="区公式")]
        self.assertEqual(app.finalize_titles(evs), 1)
        self.assertEqual(evs[0].title, "作品展示【小岩】")


class V3238QualityGateTests(unittest.TestCase):
    """v3.2.38: 区公式トップページ（index.html）が「カテゴリ」という題で61日分登録された誤りの再発防止。"""

    def _ev(self, title, url="https://www.city.edogawa.tokyo.jp/event/x.html",
            source="江戸川区公式イベントカレンダー", desc="内容"):
        return app.Event(title=title, start_date="2026-12-05", end_date="2026-12-05",
                         venue="行船公園", address="東京都江戸川区北葛西3-2-1", url=url,
                         source=source, category="区公式", description=desc)

    def test_site_top_url_is_detected(self):
        for u in ("https://www.city.edogawa.tokyo.jp/index.html", "https://www.city.edogawa.tokyo.jp/",
                  "https://www.city.edogawa.tokyo.jp/event/index.html"):
            self.assertTrue(app.is_site_top_url(u), u)
        self.assertFalse(app.is_site_top_url("https://www.city.edogawa.tokyo.jp/event/makko1212.html"))

    def test_category_label_title_is_non_event(self):
        for t in ("カテゴリ", "カテゴリー", "メニュー", "トピックス", "ホーム"):
            self.assertTrue(app.is_non_event_page(t), t)
        self.assertTrue(app.is_non_event_page("江戸川区の支援体制", url="https://www.city.edogawa.tokyo.jp/index.html"))

    def test_quality_gate_removes_label_and_top_page_records(self):
        bad1 = self._ev("カテゴリ [区公式]", url="https://www.city.edogawa.tokyo.jp/index.html",
                        desc="カテゴリ\nくらし・手続き\n子育て・教育")
        bad2 = self._ev("【区公式】カテゴリ")
        bad3 = self._ev("お知らせ", url="https://www.city.edogawa.tokyo.jp/index.html")
        good = [self._ev("一之江抹香亭江戸園芸植物展示「春の七草展」"), self._ev("芋煮会", source="AI告知文: BUSHBASH"),
                self._ev("印象派の夜明け前 バルビゾン派", url="http://www.bbcc.co.jp/", source="AI告知文: 関口美術館")]
        kept, report = app.drop_untrustworthy([bad1, bad2, bad3] + good)
        self.assertEqual([e.title for e in kept], [e.title for e in good])
        self.assertEqual(report["removed"], 3)

    def test_category_is_not_a_field_heading_title_for_detail(self):
        self.assertEqual(app.untrustworthy_reason(self._ev("カテゴリ")), "title_is_site_label")
