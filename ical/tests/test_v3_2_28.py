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
        self.assertEqual(app.TSURUOKA_IMAGE_URL, "https://shulavan.github.io/img/tsuruokabussan.jpg")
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
        self.assertEqual(set(by), {"【映画】わたしの知らない子どもたち", "【映画】ゴジラ-0.0"})
        w = by["【映画】わたしの知らない子どもたち"]
        self.assertEqual((w.start_date, w.end_date), ("2026-12-04", "2026-12-24"))
        self.assertIn("10:30", w.description)
        self.assertEqual(w.image_url, "https://www.towerhall.jp/tower/wp-content/uploads/2024/02/main-1.jpg")
        g = by["【映画】ゴジラ-0.0"]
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
