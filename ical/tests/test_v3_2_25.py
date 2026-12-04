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
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
