"""日付まわりの回帰テスト（「今日」の固定・和暦・期間・曜日など）

元のファイル: test_00_freeze_guard.py, test_date_regressions_v3_2_13.py, test_date_regressions_v3_2_15.py, test_date_regressions_v3_2_16.py, test_v320_date_regressions_3214.py（v3.2.35 で1つにまとめました。中身は同じです）
実行方法: python -m unittest discover -s tests -t . -v
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ======================================================================
# test_00_freeze_guard.py
# ======================================================================
import os
import unittest


class FreezeGuard(unittest.TestCase):
    def test_today_is_frozen(self):
        """`-t .` 付きで実行しないと日付固定が効かず、日付依存テストが時間経過で失敗する。"""
        self.assertEqual(os.environ.get("EDOGAWA_TODAY"), "2026-11-26",
                         "実行コマンドは: python -m unittest discover -s tests -t . -v")
        import edogawa_ical as app
        self.assertEqual(app.TODAY.isoformat(), "2026-11-26")


# ======================================================================
# test_date_regressions_v3_2_13.py
# ======================================================================
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app


class V3213CompatibilityRegressionTests(unittest.TestCase):
    def test_version_is_3214(self):
        self.assertRegex(app.APP_VERSION, r"^\d+\.\d+\.\d+$")

    def test_archive_url_year_prevents_old_month_day_rollover(self):
        html = """<html><body><main><h1>過去イベント</h1>
        <h2>開催日時</h2><p>11月3日開催</p>
        <h2>会場</h2><p>なぎさポニーランド</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 27)):
            detail = app.extract_detail(html, "https://example.jp/2022/11/03/event.html")
        self.assertEqual(detail["published_year"], 2022)
        self.assertEqual(detail["spans"], [])

    def test_body_event_year_overrides_archive_year(self):
        html = """<html><body><main><h1>来年のイベント</h1>
        <h2>開催日時</h2><p>2027年4月10日開催</p>
        <h2>会場</h2><p>なぎさポニーランド</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 27)):
            detail = app.extract_detail(html, "https://example.jp/2022/event.html")
        self.assertEqual(detail["spans"], [(date(2027, 4, 10), date(2027, 4, 10))])

    def test_unknown_year_is_not_guessed_in_detail(self):
        html = """<html><body><main><h1>年不明イベント</h1>
        <h2>開催日時</h2><p>4月10日開催</p>
        <h2>会場</h2><p>なぎさポニーランド</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 27)):
            detail = app.extract_detail(html, "https://example.jp/event.html")
        self.assertEqual(detail["spans"], [])

    def test_plain_multi_day_period_is_kept_as_one_span(self):
        span = (date(2026, 12, 1), date(2026, 12, 5))
        self.assertEqual(app.expand_recurring_spans("開催期間 2026年12月1日～5日", [span]), [span])

    def test_explicit_daily_event_is_split(self):
        span = (date(2026, 12, 1), date(2026, 12, 3))
        expected = [(date(2026, 12, d), date(2026, 12, d)) for d in range(1, 4)]
        self.assertEqual(app.expand_recurring_spans("12月1日～3日 毎日開催", [span]), expected)

    def test_explicit_closure_days_are_excluded(self):
        span = (date(2026, 12, 1), date(2026, 12, 5))
        got = app.expand_recurring_spans("開催期間12月1日～5日、休館日12月3日", [span])
        self.assertEqual([x[0] for x in got], [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 4), date(2026, 12, 5)])

    def test_explicit_yearless_parser_compatibility_does_not_apply_to_detail(self):
        with patch.object(app, "TODAY", date(2026, 11, 26)):
            self.assertEqual(app.parse_date_spans("4月10日開催"), [(date(2027, 4, 10), date(2027, 4, 10))])
            self.assertEqual(app.parse_date_spans("4月10日開催", require_year=True), [])


# ======================================================================
# test_date_regressions_v3_2_15.py
# ======================================================================
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app


class V3215RegressionTests(unittest.TestCase):
    def test_version_and_prodid_are_3215(self):
        self.assertRegex(app.APP_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"PRODID:-//Edogawa Ward Events//JP v{app.APP_VERSION}//EN", app.build_ics([]))

    def test_week_title_collapses_consecutive_daily_calendar_entries(self):
        daily = [(date(2026, 12, day), date(2026, 12, day)) for day in range(3, 10)]
        self.assertEqual(
            app.collapse_weekly_period_spans("障害者週間", daily),
            [(date(2026, 12, 3), date(2026, 12, 9))],
        )

    def test_week_title_does_not_collapse_gapped_dates(self):
        dates = [(date(2026, 12, 3), date(2026, 12, 3)),
                 (date(2026, 12, 5), date(2026, 12, 5)),
                 (date(2026, 12, 9), date(2026, 12, 9))]
        self.assertEqual(app.collapse_weekly_period_spans("障害者週間", dates), dates)

    def test_non_week_title_keeps_daily_entries_separate(self):
        daily = [(date(2026, 12, day), date(2026, 12, day)) for day in range(3, 10)]
        self.assertEqual(app.collapse_weekly_period_spans("冬の展示イベント", daily), daily)

    def test_miraikan_facility_top_page_is_excluded(self):
        self.assertTrue(app.is_non_event_page(
            "あたらしい夢との出会いが待ってます。",
            url="https://www.city.edogawa.tokyo.jp/miraikan/index.html",
        ))

    def test_miraikan_individual_event_page_is_not_excluded_by_path_rule(self):
        self.assertFalse(app.is_non_event_page(
            "おりがみヒコーキで科学する",
            url="https://www.city.edogawa.tokyo.jp/miraikan/event/origami.html",
        ))

    def test_week_period_detail_collapses_daily_sessions(self):
        html = """<html><body><main><h1>障害者週間</h1>
        <h2>開催日</h2>
        <p>2026年12月3日</p><p>2026年12月4日</p><p>2026年12月5日</p>
        <p>2026年12月6日</p><p>2026年12月7日</p><p>2026年12月8日</p><p>2026年12月9日</p>
        <h2>会場</h2><p>タワーホール船堀</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 1)):
            detail = app.extract_detail(html, "https://example.jp/shogaisha.html")
        self.assertEqual(detail["spans"], [(date(2026, 12, 3), date(2026, 12, 9))])
        self.assertEqual(len(detail["sessions"]), 1)
        self.assertEqual(detail["sessions"][0]["span"], (date(2026, 12, 3), date(2026, 12, 9)))
        self.assertIsNone(detail["sessions"][0]["start_time"])
        self.assertIsNone(detail["sessions"][0]["end_time"])


# ======================================================================
# test_date_regressions_v3_2_16.py
# ======================================================================
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app


class V3216RegressionTests(unittest.TestCase):
    def test_version_and_prodid_are_3216(self):
        self.assertRegex(app.APP_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"PRODID:-//Edogawa Ward Events//JP v{app.APP_VERSION}//EN", app.build_ics([]))

    def test_week_period_is_not_reexpanded_by_description_event_wording(self):
        # 日別一覧の各日リンクが、同じ開催期間全体を繰り返し持つ実データ形。
        repeated_period = [(date(2026, 12, 3), date(2026, 12, 9))] * 7
        description = (
            "2026年12月3日から12月9日は障害者週間です。"
            "区内図書館等でイベントを開催します。"
        )
        got, is_week_period = app.normalize_calendar_candidate_spans(
            "障害者週間", repeated_period, description
        )
        self.assertTrue(is_week_period)
        self.assertEqual(got, [(date(2026, 12, 3), date(2026, 12, 9))])

    def test_week_daily_cells_collapse_to_one_period(self):
        daily = [(date(2026, 12, day), date(2026, 12, day)) for day in range(3, 10)]
        got, is_week_period = app.normalize_calendar_candidate_spans(
            "障害者週間", daily, "期間中に関連イベントを開催します。"
        )
        self.assertTrue(is_week_period)
        self.assertEqual(got, [(date(2026, 12, 3), date(2026, 12, 9))])

    def test_week_period_keeps_exclusive_ical_end_date(self):
        got, _ = app.normalize_calendar_candidate_spans(
            "障害者週間", [(date(2026, 12, 3), date(2026, 12, 9))] * 7,
            "期間中にイベントを開催します。"
        )
        # iCalの終日予定ではDTENDが終了日の翌日になることを確認。
        sample = app.Event(
            title="障害者週間", start_date=got[0][0].isoformat(), end_date=got[0][1].isoformat(),
            venue="", address="", url="https://example.jp/week",
            source="区公式", category="区公式", priority=1
        )
        ics = app.build_ics([sample], generated_at="2026-11-27T17:00:00+09:00")
        self.assertIn("DTSTART;VALUE=DATE:20261203", ics)
        self.assertIn("DTEND;VALUE=DATE:20261210", ics)

    def test_family_seminar_both_explicit_sessions_are_parsed(self):
        html = """<html><body><main><h1>家庭教育セミナー 幼児コース</h1>
        <h2>開催日時</h2>
        <ul>
          <li>2026年11月20日（金曜日）10時30分から12時00分</li>
          <li>2026年11月27日（金曜日）10時30分から12時00分</li>
        </ul>
        <h2>申し込み</h2><p>2026年10月15日 9時から</p>
        <h2>場所</h2><p>船堀コミュニティ会館</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 1)):
            detail = app.extract_detail(html, "https://example.jp/kateikyoiku26-11.html")
        got = [
            (s["span"][0], s["start_time"], s["end_time"])
            for s in detail["sessions"]
        ]
        self.assertEqual(got, [
            (date(2026, 11, 20), "10:30", "12:00"),
            (date(2026, 11, 27), "10:30", "12:00"),
        ])

    def test_past_seminar_session_is_filtered_only_after_parsing(self):
        html = """<html><body><main><h1>家庭教育セミナー 幼児コース</h1>
        <h2>開催日時</h2>
        <ul>
          <li>2026年11月20日（金曜日）10時30分から12時00分</li>
          <li>2026年11月27日（金曜日）10時30分から12時00分</li>
        </ul><h2>場所</h2><p>船堀コミュニティ会館</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 27)):
            detail = app.extract_detail(html, "https://example.jp/kateikyoiku26-11.html")
            # TODAY時点で11/20は過去なので、開催日抽出後に公開対象から除外される。
            self.assertEqual(detail["spans"], [
                (date(2026, 11, 27), date(2026, 11, 27)),
            ])
            self.assertEqual([s["span"][0] for s in detail["sessions"]],
                             [date(2026, 11, 27)])
            upcoming = app.expand_recurring_spans(detail["date_text"], detail["spans"])
        self.assertEqual(upcoming, [(date(2026, 11, 27), date(2026, 11, 27))])

    def test_gapped_week_dates_are_not_collapsed_or_fabricated(self):
        dates = [(date(2026, 12, 3), date(2026, 12, 3)),
                 (date(2026, 12, 5), date(2026, 12, 5)),
                 (date(2026, 12, 9), date(2026, 12, 9))]
        got, is_week_period = app.normalize_calendar_candidate_spans(
            "障害者週間", dates, "関連イベントを開催します。"
        )
        self.assertFalse(is_week_period)
        self.assertEqual(got, dates)


# ======================================================================
# test_v320_date_regressions_3214.py
# ======================================================================
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import edogawa_ical as app


class V3214DateRegressionTests(unittest.TestCase):
    def test_version_is_3214(self):
        self.assertRegex(app.APP_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertIn(f"PRODID:-//Edogawa Ward Events//JP v{app.APP_VERSION}//EN", app.build_ics([]))

    def test_multiple_date_rows_after_date_heading_are_all_retained(self):
        html = """<html><body><main><h1>家庭教育セミナー 幼児コース</h1>
        <h2>開催日時</h2>
        <p>2026年11月20日 10時00分～11時30分</p>
        <p>開催内容：親子で学びます</p><p>対象：未就学児</p>
        <p>2026年11月27日 10時00分～11時30分</p>
        <h2>会場</h2><p>子ども未来館</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 1)):
            detail = app.extract_detail(html, "https://example.jp/event.html")
        got = [(x["span"][0], x["start_time"], x["end_time"]) for x in detail["sessions"]]
        self.assertEqual(got, [
            (date(2026, 11, 20), "10:00", "11:30"),
            (date(2026, 11, 27), "10:00", "11:30"),
        ])

    def test_archive_streaming_period_is_all_day_not_timed(self):
        html = """<html><body><main><h1>女性のSOSを見逃さないために</h1>
        <h2>アーカイブ配信期間</h2>
        <p>2026年11月26日 18時30分～2026年12月9日 20時00分</p>
        <h2>会場</h2><p>タワーホール船堀</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 1)):
            detail = app.extract_detail(html, "https://example.jp/archive.html")
        self.assertTrue(detail["sessions"])
        self.assertTrue(all(x["start_time"] is None and x["end_time"] is None for x in detail["sessions"]))
        self.assertEqual(detail["spans"][0], (date(2026, 11, 26), date(2026, 12, 9)))

    def test_child_museum_global_navigation_before_update_date_is_removed(self):
        html = """<html><body><main><h1>おりがみヒコーキで科学する</h1>
        <p>このサイトではJavaScriptを使用したコンテンツ・機能を提供しています</p>
        <p>English 简体中文 한국어 日本語 すべての言語を見る 閉じる</p>
        <p>トップページ &gt; イベントカレンダー(子ども未来館)</p>
        <p>更新日：2026年11月1日</p><h2>開催日時</h2>
        <p>2026年12月5日 10時00分～11時00分</p><h2>会場</h2><p>子ども未来館</p>
        <p>紙飛行機を作って飛ばします。</p></main></body></html>"""
        with patch.object(app, "TODAY", date(2026, 11, 1)):
            detail = app.extract_detail(html, "https://example.jp/mirai.html", default_venue="子ども未来館")
        self.assertNotIn("English", detail["text"])
        self.assertNotIn("トップページ", detail["text"])
        self.assertIn("紙飛行機を作って飛ばします", detail["text"])


if __name__ == "__main__":
    import unittest
    unittest.main()
