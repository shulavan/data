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


if __name__ == "__main__":
    unittest.main(verbosity=2)
