"""AI(Gemini)で、書式が一定でない資料（PDF・告知文）から区民向けイベントを抽出する（v3.2.23）。

* 資料型: 区公式サイトの月間PDF（子育てひろば・図書館イベント情報など）。URLは月ごとに組み立てて取得する。
* 告知文型: 日付を規則で読めなかった施設サイトの記事本文（葛西臨海公園・魔法の文学館など）。
無料枠を守るため、同じ内容は結果をキャッシュして再送せず、1回の実行で呼ぶ回数にも上限を設ける。
AIの出力は、曜日・信頼度・期間・会場の区内確認・（告知文は）本文中の根拠文で検証してから採用する。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

MODEL_NAME = "gemini-3.5-flash-lite"
PROMPT_VERSION = "2026-12-ai-a"   # 変えると全キャッシュが無効になる（無料枠の消費が増える）ため据え置き
SOURCE_LABEL = "AI資料・告知文（Gemini）"
MAX_CALLS_PER_RUN = int(os.environ.get("EDOGAWA_AI_MAX_CALLS", "30"))
MAX_PDF_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 3000
CACHE_FILE = Path(os.environ.get("EDOGAWA_AI_CACHE", Path(__file__).with_name("cache") / "gemini_ai_cache.json"))
RAW_OUTPUT = Path(os.environ.get("EDOGAWA_AI_RAW", Path(__file__).with_name("cache") / "ai_sources_raw.json"))

_DOC = "https://www.city.edogawa.tokyo.jp/documents"
# 区公式サイトの月間PDF。{m}=月(0埋めなし) {mm}=月(2桁) {ym}=YYYYMM。ファイル名は検索で確認できたもの。
DOC_SOURCES: list[dict[str, Any]] = [
    {"name": "共育プラザ小岩 子育てひろば", "venue": "共育プラザ小岩", "address": "",
     "templates": [f"{_DOC}/7186/kyoupurakoiwa{{m}}.pdf"]},
    {"name": "共育プラザ一之江 子育てひろば", "venue": "共育プラザ一之江", "address": "江戸川区一之江3-13-7",
     "templates": [f"{_DOC}/7183/kyoupuraichinoe{{m}}.pdf"]},
    {"name": "共育プラザ平井 子育てひろば", "venue": "共育プラザ平井", "address": "江戸川区平井7-21-6",
     "templates": [f"{_DOC}/7185/kyoupurahirai{{m}}.pdf"]},
    {"name": "共育プラザ南篠崎 子育てひろば", "venue": "共育プラザ南篠崎", "address": "江戸川区南篠崎3-12-8",
     "templates": [f"{_DOC}/7196/kyoupuraminamisinozaki{{m}}.pdf", f"{_DOC}/7196/kyoupuraminamisinozaki{{m}}_1.pdf"]},
    {"name": "共育プラザ葛西 子育てひろば", "venue": "共育プラザ葛西", "address": "江戸川区宇喜田町175",
     "templates": [f"{_DOC}/7198/kyoupurakasai{{m}}.pdf"]},
    {"name": "船堀コミュニティ会館 子育てひろば", "venue": "船堀コミュニティ会館", "address": "江戸川区船堀1-3-1",
     "templates": [f"{_DOC}/7192/funabori{{m}}.pdf"]},
    {"name": "清新町 子育てひろば", "venue": "清新町子育てひろば", "address": "江戸川区清新町1-4-1-107",
     "templates": [f"{_DOC}/7200/seishincho{{m}}.pdf"]},
]
for _src in DOC_SOURCES:
    _src.update({"category": "子育て・親子", "priority": 3, "ward_confirmed": True,
                 "hint": "子育てひろばの月間カレンダー。親子向けのプログラム・講座・おはなし会・誕生会などを抽出する。"
                         "毎日の『自由ひろば』『開室』『予約開始日』『相談受付』などは出力しない。"})
DOC_SOURCES.append({
    "name": "江戸川区立図書館 イベント情報", "venue": "", "address": "",
    "templates": [f"{_DOC}/1328/{{ym}}.pdf", f"{_DOC}/1328/{{m}}.pdf", f"{_DOC}/1328/{{mm}}.pdf"],
    "category": "図書館", "priority": 3, "ward_confirmed": True,
    "hint": "区立図書館の月間イベント情報。おはなし会・講座・展示などを1件ずつ抽出する。場所（図書館名・施設名・階/部屋）を"
            "venueに必ず入れる。事前予約や対象・定員はnotesに短く入れる。"})

DOC_SOURCES.append({
    "name": "ミラクルマルシェ（障害者就労支援事業所の販売会）", "venue": "", "address": "",
    "templates": [f"{_DOC}/39771/r8miracle.pdf", f"{_DOC}/39771/r8miracle_1.pdf"],
    "category": "商店街・地域", "priority": 4, "ward_confirmed": True,
    "hint": "区内4か所（葛西区民館・松島コミュニティ会館・区役所前庭・東部区民館）で開く販売会の開催カレンダー。"
            "開催日ごとに1件、titleは『ミラクルマルシェ（会場名）』、venueに会場名を入れる。出店事業所名はnotesに入れる。"})
DOC_SOURCES.append({
    "name": "SDGsシーズン 事業・イベント一覧", "venue": "", "address": "",
    "templates": [f"{_DOC}/71775/hp1112.pdf"],
    "category": "区公式", "priority": 3, "ward_confirmed": True,
    "hint": "区の『SDGs Season in EDOGAWA』事業・イベント一覧の表（事業・イベント名｜日程｜開催場所｜担当）。"
            "日にちの決まった催しを1件ずつ抽出し、venueには開催場所をそのまま入れる。"
            "『9/25～12/9』のような期間の催しは date と end_date で1件。設置・回収・キャラバンなど催しでない取組や、"
            "日付が複数並ぶ回収日程は出力しない。"})

_KEISHICHO = "https://www.keishicho.metro.tokyo.lg.jp/about_mpd/shokai/ichiran/kankatsu"
_TFD = "https://www.tfd.metro.tokyo.lg.jp"
_HINT_PUBLIC = ("区民が参加できる催し（フェスタ・イベント・教室・講習会・訓練の見学や体験・展示など）を、日時が明記されたものだけ抽出する。"
                "取締り・キャンペーンの呼びかけ・採用説明・過去の実績報告は出力しない。")
# 警察署・消防署・商業施設などのページ。ページ本文をそのままGeminiに渡して開催予定を読み取る（日付の根拠文が本文に実在することを必須とする）。
#   index+link_prefix: 一覧ページから同じ階層のページを辿る / pages: 指定ページをそのまま読む
PAGE_SOURCES: list[dict[str, Any]] = [
    {"name": "葛西警察署", "index": f"{_KEISHICHO}/kasai/about_ps/index.html", "link_prefix": f"{_KEISHICHO}/kasai/about_ps/",
     "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC, "max_pages": 10},
    {"name": "小岩警察署", "index": f"{_KEISHICHO}/koiwa/about_ps/index.html", "link_prefix": f"{_KEISHICHO}/koiwa/about_ps/",
     "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC, "max_pages": 10},
    # 区内の警察署は葛西・小岩・小松川の3署（「江戸川警察署」は存在しない。v3.2.30までは404だった）
    {"name": "小松川警察署", "index": f"{_KEISHICHO}/komatsugawa/about_ps/index.html", "link_prefix": f"{_KEISHICHO}/komatsugawa/about_ps/",
     "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC, "max_pages": 10},
    {"name": "江戸川消防署", "pages": [f"{_TFD}/fs/edogawa/event.html"], "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC},
    {"name": "葛西消防署", "pages": [f"{_TFD}/fs/kasai/index.html"], "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC},
    {"name": "小岩消防署", "pages": [f"{_TFD}/fs/koiwa/index.html"], "category": "防犯・防災", "priority": 3, "hint": _HINT_PUBLIC},
    # ---- v3.2.28: ライブハウス・劇団・スポーツ（えどりく開催のみ） ----
    {"name": "ライブシアターオルフェウス", "pages": ["https://orpheusrecords.jp/sp/live/schedule/index.html"],
     "venue": "ライブシアターオルフェウス", "address": "東京都江戸川区西小岩1-27-16 オルフェウスビル2F", "ward_confirmed": True,
     "category": "ライブ・音楽", "priority": 6, "max_chars": 9000,
     "hint": "小岩のライブハウスの公演予定。公演（ライブ・コンサート・イベント）を1件ずつ抽出し、titleは公演名（出演者が分かれば『公演名（出演者）』）。"
             "開場・開演があれば start_time は開演時刻。チケット発売日・申込開始日は開催日ではないので出力しない。"
             "オルフェウス以外の会場（他のライブハウスなど）で行う公演は出力しない。"},
    {"name": "BUSHBASH", "page_templates": ["https://bushbash.org/schedule/{y}/{mm}/"],
     "venue": "BUSHBASH（小岩）", "address": "東京都江戸川区南小岩7-28-11 ファーストセントラル101", "ward_confirmed": True,
     "category": "ライブ・音楽", "priority": 6, "max_chars": 12000,
     "hint": "小岩のライブハウスの月間スケジュール。日ごとの公演を1件ずつ抽出し、titleは公演名（出演者が分かれば『公演名（出演者）』）。"
             "OPEN/STARTがあれば start_time はSTART。料金はnotesに短く入れる。"},
    {"name": "劇団フーダニット", "pages": ["https://www.whodunit.jp.net/"],
     "category": "演劇", "priority": 5, "max_chars": 6000,
     "hint": "江戸川区の劇団の公演案内。本公演・朗読会・小公演の上演日ごとに1件ずつ抽出する（titleは『劇団フーダニット 公演名』）。"
             "会場名と住所（例: 東部フレンドホール 東京都江戸川区瑞江2丁目5番7号）を必ず入れる。終了した公演・稽古の報告は出力しない。"},
    {"name": "東京23FC（えどりく開催）", "pages": ["https://tokyo23fc.jp/result/", "https://tokyo23fc.jp/news/2026031001-2/"],
     "category": "スポーツ観戦", "priority": 4, "max_chars": 9000,
     "venue_filter": r"えどりく|江戸川区陸上競技場|江戸川陸上競技場",
     "venue_override": ("江戸川区陸上競技場（スピアーズえどりくフィールド）", "東京都江戸川区清新町2-1-1"),
     "hint": "サッカー・東京23FCの試合日程。会場が『スピアーズえどりくフィールド』（江戸川区陸上競技場）の試合だけを1件ずつ抽出する。"
             "titleは『東京23FC vs 対戦相手（大会名）』、start_timeはキックオフ時刻、venueは日程表に書かれた会場名をそのまま入れる。"},
    # ---- v3.2.29: 博物館・美術館 ----
    {"name": "地下鉄博物館", "page_templates": ["https://www.chikahaku.jp/event/{y}/"],
     "pages": ["https://www.chikahaku.jp/event/"], "url_context_fallback": True, "url_context_max": 1,
     "venue": "地下鉄博物館", "address": "東京都江戸川区東葛西6-3-1", "ward_confirmed": True,
     "category": "博物館・美術館", "priority": 4, "max_chars": 9000,
     "hint": "地下鉄博物館（葛西駅高架下）のイベント・特別展の案内。特別展・企画展は会期（開始日と終了日）で1件、"
             "日にちを決めた催し（教室・体験・配布など）は開催日ごとに1件。開館時間（10時～17時）は催し固有の時刻ではないので時刻に入れない。"
             "休館日（毎週月曜日など）・入館料の案内・過去の催しは出力しない。"},
    {"name": "地下鉄博物館（東京メトロ発表）", "index": "https://www.tokyometro.jp/news/index.html",
     "link_prefix": "https://www.tokyometro.jp/news/", "link_text_filter": r"地下鉄博物館", "max_pages": 4,
     "venue": "地下鉄博物館", "address": "東京都江戸川区東葛西6-3-1", "ward_confirmed": True,
     "category": "博物館・美術館", "priority": 4, "max_chars": 6000,
     "hint": "東京メトロのニュースリリースのうち地下鉄博物館の特別展・イベントの告知。特別展は会期（開始日と終了日）で1件。"
             "開館時間・休館日・入館料の案内は出力しない。"},
    # 公式サイトは本文がほぼ画像で日付の文字が無い（v3.2.32の実行で2ページ取得・候補0件）。展覧会情報サイト artscape の展覧会ページも読む。
    {"name": "関口美術館", "pages": ["http://www.bbcc.co.jp/", "http://www.bbcc.co.jp/museum/",
                                   "https://artscape.jp/exhibitions/83203/", "https://artscape.jp/exhibitions/81163/"],
     "venue": "関口美術館", "ward_confirmed": True, "category": "博物館・美術館", "priority": 4, "max_chars": 9000,
     "venue_address_map": [("東館", "関口美術館 東館", "東京都江戸川区中葛西6-15-7"),
                           ("関口美術館", "関口美術館 本館", "東京都江戸川区中葛西6-7-12")],
     "hint": "葛西の関口美術館（本館・東館）の展覧会とトークイベント等。展覧会は会期（開始日と終了日）で1件、venueは『関口美術館 本館』"
             "または『関口美術館 東館』。トークイベント等は開催日に1件。開館時間（11時～16時）は時刻に入れない。休館日の案内は出力しない。"
             "会期は『10.31－2027. 3.14』『11.14(土)－2027. 3.14(日)』のように開始日の年が省かれる（開始日は終了日の前年または同年。今日以前に始まった開催中の展覧会もある）。"},
    {"name": "KOITTO（小岩駅周辺）", "pages": ["https://koitto518.com/"],
     "category": "商店街・地域", "priority": 5, "max_chars": 9000,
     "hint": "JR小岩駅周辺のまちづくり団体（KOITTO）の告知。マルシェ・まちフェス・商店街のイベント・ワークショップなど、"
             "誰でも参加できる催しを開催日ごとに抽出する。会場名と住所（江戸川区南小岩・西小岩など）を必ず入れる。"
             "店舗の営業案内・募集（出店者募集など）は出力しない。"},
    {"name": "アリオ葛西", "pages": ["https://kasai.ario.jp/event/"], "venue": "アリオ葛西", "address": "江戸川区東葛西9-3-3",
     "ward_confirmed": True, "category": "商業施設", "priority": 8, "max_chars": 9000,
     "hint": "ショッピングモールのイベント情報。ステージ・ワークショップ・体験・展示・マーケット・ショーなどの催しを1件ずつ抽出する。"
             "セール・ポイント・クーポン・抽選・キャンペーン・新店舗/新商品の案内・毎月の定例特典は出力しない。"
             "『12/05(土)』のように年のない日付は基準日以降で最も近い日付と解釈し、曜日と日付が一致するものだけ出す。"},
]

AI_SCHEMA = {
    "type": "OBJECT",
    "properties": {"events": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "date": {"type": "STRING", "description": "開催日 YYYY-MM-DD（期間の催しは開始日）"},
        "end_date": {"type": "STRING", "description": "展覧会・特別展など期間の催しの終了日 YYYY-MM-DD。単日の催しは空文字"},
        "title": {"type": "STRING", "description": "イベント名"},
        "start_time": {"type": "STRING", "description": "開始時刻 HH:MM。無ければ空文字"},
        "end_time": {"type": "STRING", "description": "終了時刻 HH:MM。無ければ空文字"},
        "venue": {"type": "STRING", "description": "会場名（施設名・部屋）。資料に無ければ空文字"},
        "address": {"type": "STRING", "description": "資料に書かれた住所。無ければ空文字"},
        "kind": {"type": "STRING", "description": "event=単発の催し・講座 / regular_service=毎日の開室・受付・相談窓口など"},
        "notes": {"type": "STRING", "description": "対象・定員・申込方法・費用など短い補足"},
        "weekday": {"type": "STRING", "description": "資料に書かれた曜日1文字。無ければ空文字"},
        "confidence": {"type": "NUMBER", "description": "読み取りの確かさ 0.0〜1.0"},
        "evidence": {"type": "STRING", "description": "根拠となる原文の短い抜粋（40字以内・原文のまま）"},
    }, "required": ["date", "title", "start_time", "end_time", "venue", "address", "kind", "notes",
                    "weekday", "confidence", "evidence"]}}},
    "required": ["events"],
}

_COMMON_RULES = """- dateはYYYY-MM-DD。年が書かれていなければ、基準日以降で最も近い日付と解釈する。
- 展覧会・特別展・企画展など「〇月〇日～〇月〇日」の会期がある催しは、dateに開始日、end_dateに終了日を入れて1件にする（日ごとに分けない）。単日の催しのend_dateは空文字。
- 1つの行に複数日（例: 8日・15日）があれば日付ごとに1件ずつ出す。時刻が書かれていなければ空文字にし、推測しない。
- weekdayは資料に書かれた曜日1文字（無ければ空文字）。曜日と日付が食い違う読み取りは出さない。
- confidenceは0.0〜1.0。判読しづらい・推測を含む行は低くする。
- evidenceは根拠となる原文の短い抜粋を原文のまま入れる（40字以内）。
- 開室時間・休館日・申込開始日・締切日・案内文・他の自治体の予定は出力しない。毎日の開室や相談窓口はkind=regular_service。
- 出力は指定JSONスキーマに従う。"""


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _month_starts(today: date) -> list[date]:
    nxt = date(today.year + (today.month // 12), today.month % 12 + 1, 1)
    return [today.replace(day=1), nxt]


def candidate_urls(src: dict[str, Any], today: date) -> list[str]:
    urls: list[str] = []
    for first in _month_starts(today):
        for tpl in src["templates"]:
            url = tpl.format(y=first.year, m=first.month, mm=f"{first.month:02d}", ym=f"{first.year}{first.month:02d}")
            if url not in urls:
                urls.append(url)
    return urls


def _page_title_and_text(app: Any, html: str, max_chars: int) -> tuple[str, str]:
    """ページのタイトルと本文（ナビ・フッター除く、行区切りを保持）。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    h1 = soup.find("h1")
    title = app.norm((h1 or soup.find("title") or soup).get_text(" ", strip=True))[:80]
    node = soup.find("main") or soup.find("article") or soup.body or soup
    lines = [app.norm(x) for x in node.get_text("\n").split("\n") if app.norm(x)]
    return title, "\n".join(lines)[:max_chars]


def discover_page_candidates(app: Any, sources: list[dict[str, Any]], status: dict[str, Any]) -> list[dict[str, Any]]:
    """警察署・消防署・商業施設などのページを取得し、開催予定が書かれていそうなものをAI解釈の候補にする。"""
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin
    candidates: list[dict[str, Any]] = []
    for src in sources:
        info: dict[str, Any] = {"source": src["name"], "pages": 0, "candidates": 0}
        urls: list[str] = list(src.get("pages", []))
        for tpl in src.get("page_templates", []):          # 今月と来月（例: /schedule/2026/12/）
            for first in _month_starts(app.TODAY):
                url = tpl.format(y=first.year, m=first.month, mm=f"{first.month:02d}")
                if url not in urls:
                    urls.append(url)
        if src.get("index"):
            html, meta = app.fetch_text(src["index"], timeout=18)
            info["index_fetch"] = "ok" if html else str(meta.get("error") or meta.get("http_status") or "failed")
            if html:
                soup = BeautifulSoup(html, "html.parser")
                found: list[str] = []
                for a in soup.find_all("a", href=True):
                    url = urljoin(src["index"], a["href"].strip()).split("#")[0]
                    if src.get("link_text_filter") and not re.search(src["link_text_filter"], app.norm(a.get_text(" ", strip=True))):
                        continue
                    if (url.startswith(src["link_prefix"]) and url.endswith(".html") and url != src["index"]
                            and not url.endswith("/index.html") and url not in found):
                        found.append(url)
                urls += found[: int(src.get("max_pages", 10))]
        for url in urls:
            html, meta = app.fetch_text(url, timeout=18)
            if not html:
                info.setdefault("page_errors", []).append(f"{url.rsplit('/', 1)[-1]}:{meta.get('http_status') or meta.get('error')}")
                continue
            info["pages"] += 1
            title, text = _page_title_and_text(app, html, int(src.get("max_chars", MAX_TEXT_CHARS)))
            has_date = re.search(r"\d{1,2}月\s*\d{1,2}日|令和\s*\d+年|\d{1,2}/\d{1,2}\s*[（(]|20\d{2}\s*[./]\s*\d{1,2}\s*[./]\s*\d{1,2}"
                                 r"|\d{1,2}\.\d{1,2}\s*[（(]?[月火水木金土日]?[）)]?\s*[-－–~～〜]\s*(?:20\d{2}\s*\.\s*)?\d{1,2}\.\d{1,2}", text)
            # 個別の行事ページは「日時」「場所」を持つ。一覧・案内ページ（日時なし）は読まない（無料枠の節約）。
            looks_like_event = (("日時" in text and "場所" in text) or bool(src.get("link_text_filter"))) if src.get("index") else True
            if not has_date or not looks_like_event or len(text) < 60:
                continue
            info["candidates"] += 1
            candidates.append({"source": src["name"], "title": title, "url": url, "text": text,
                               "venue": src.get("venue", ""), "address": src.get("address", ""),
                               "venue_filter": src.get("venue_filter"), "venue_override": src.get("venue_override"),
                               "venue_address_map": src.get("venue_address_map"),
                               "category": src["category"], "priority": src["priority"], "hint": src.get("hint", ""),
                               "ward_confirmed": bool(src.get("ward_confirmed")), "max_chars": int(src.get("max_chars", MAX_TEXT_CHARS))})
        if src.get("url_context_fallback") and info["pages"] == 0 and urls:
            # 公式サイトが GitHub Actions から接続できない（地下鉄博物館: 接続タイムアウト）。
            # Gemini の URL参照（url_context）で Google 側からページを読ませる。本文照合ができないため、日付・曜日の検証だけで受け入れる。
            for url in urls[: int(src.get("url_context_max", 2))]:
                info["url_context"] = info.get("url_context", 0) + 1
                candidates.append({"source": src["name"], "title": f"{src['name']}（URL参照）", "url": url, "text": "",
                                   "url_context": True, "venue": src.get("venue", ""), "address": src.get("address", ""),
                                   "venue_address_map": src.get("venue_address_map"),
                                   "category": src["category"], "priority": src["priority"], "hint": src.get("hint", ""),
                                   "ward_confirmed": bool(src.get("ward_confirmed")), "max_chars": int(src.get("max_chars", MAX_TEXT_CHARS))})
        status["page_sources"].append(info)
    return candidates


def _load_cache() -> dict[str, Any]:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict[str, Any], used: set[str]) -> None:
    keep = {k: v for k, v in cache.items() if k in used}  # 使われなくなった古い結果は捨てる
    try:
        CACHE_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _cache_key(kind: str, label: str, today: date, body: bytes | str) -> str:
    h = hashlib.sha256()
    for part in (PROMPT_VERSION, MODEL_NAME, kind, label, str(today.year)):
        h.update(part.encode("utf-8"))
    h.update(body if isinstance(body, bytes) else body.encode("utf-8"))
    return h.hexdigest()


def _fetch_bytes(app: Any, url: str) -> tuple[bytes | None, str]:
    """戻り値: (本体, 状態)。状態は ok / not_found / not_pdf / too_large / fetch_failed:<理由>"""
    try:
        response = app.SESSION.get(url, timeout=25)
        if response.status_code == 404:
            return None, "not_found"
        response.raise_for_status()
        data = response.content
        if len(data) > MAX_PDF_BYTES:
            return None, "too_large"
        if not data.startswith(b"%PDF"):
            return None, "not_pdf"
        return data, "ok"
    except Exception as exc:
        return None, f"fetch_failed:{type(exc).__name__}"


def _call_gemini(client: Any, prompt: str, pdf: bytes | None) -> dict[str, Any]:
    from google.genai import types

    contents: list[Any] = [prompt]
    if pdf is not None:
        contents.append(types.Part.from_bytes(data=pdf, mime_type="application/pdf"))
    response = client.models.generate_content(
        model=MODEL_NAME, contents=contents,
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=AI_SCHEMA,
                                           temperature=0))
    text = getattr(response, "text", None)
    if not text:
        raise RuntimeError("Gemini returned an empty response")
    parsed = json.loads(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
        raise ValueError("Gemini JSON schema mismatch: events array missing")
    return parsed


def _call_gemini_url_context(client: Any, prompt: str, url: str) -> dict[str, Any]:
    """URL参照ツールでページを読ませる（構造化出力と併用できないため、JSONを本文から取り出す）。"""
    from google.genai import types

    response = client.models.generate_content(
        model=MODEL_NAME, contents=[prompt + f"\n\n読むページ: {url}\n出力は次の形のJSONだけ: " + '{"events": [...]}'],
        config=types.GenerateContentConfig(tools=[types.Tool(url_context=types.UrlContext())], temperature=0))
    meta = None
    try:
        meta = response.candidates[0].url_context_metadata
    except (AttributeError, IndexError, TypeError):
        meta = None
    if meta is not None:
        states = [str(getattr(m, "url_retrieval_status", "")) for m in (getattr(meta, "url_metadata", None) or [])]
        if states and not any("SUCCESS" in x for x in states):
            raise RuntimeError(f"url_context could not retrieve the page: {states}")
    text = getattr(response, "text", None) or ""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RuntimeError("Gemini url_context returned no JSON")
    parsed = json.loads(m.group(0))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
        raise ValueError("Gemini JSON schema mismatch: events array missing")
    return parsed


def _doc_prompt(src: dict[str, Any], url: str, today: date) -> str:
    return f"""あなたは江戸川区の公式資料（PDF）から、区民が参加できるイベントを取り出すデータ抽出器です。
資料名: {src['name']}（{url}）
基準日（今日）: {today.isoformat()}
添付のPDFを読み、表やカレンダーの行・列・曜日・日付の対応を保って、開催予定を1件ずつ抽出してください。
{src['hint']}
{_COMMON_RULES}"""


def _text_prompt(cand: dict[str, Any], today: date) -> str:
    limit = int(cand.get("max_chars", MAX_TEXT_CHARS))
    hint = ("\n" + cand["hint"]) if cand.get("hint") else ""
    return f"""あなたは江戸川区内の施設・機関の告知ページ本文から、区民が参加できるイベントを取り出すデータ抽出器です。
施設・機関: {cand.get('source') or cand.get('venue') or '（本文から判断）'}  ページ: {cand['url']}
基準日（今日）: {today.isoformat()}
本文に明記された開催日だけを抽出してください。日付が特定できない記事・常設展示・過去の実績は出力しません。
会場（venue）と住所（address）は本文に書かれたものを入れる（住所は「東京都江戸川区…」から始まる記述があれば必ず入れる）。{hint}
{_COMMON_RULES}

記事タイトル: {cand['title']}
本文:
{cand['text'][:limit]}
"""


def clean_ai_title(title: str, source_name: str = "") -> str:
    """「tba」「芋煮会 (芋煮会)」「eyelet (eyelet / FIXED)」のような題名を整える（v3.2.31）。"""
    t = re.sub(r"\s*[（(]\s*(?:tba|TBA|未定|t\.b\.a\.?)\s*[）)]", "", title).strip()
    m = re.match(r"^(.+?)\s*[（(]\s*\1\s*(?:/\s*(.*?))?[）)]$", t)
    if m:   # 「X (X / A / B)」→「X (A / B)」、「X (X)」→「X」
        t = f"{m.group(1)} ({m.group(2)})" if m.group(2) else m.group(1)
    if re.fullmatch(r"(?:tba|TBA|未定|t\.b\.a\.?)", t or ""):
        venue = source_name.split(":")[-1].strip() or "会場"
        t = f"{venue} 公演（内容未定）"
    return t


def _accept_rows(app: Any, parsed: dict[str, Any], *, source_name: str, url: str, venue_default: str, address_default: str,
                 category: str, priority: int, grounding_text: str | None, status: dict[str, Any],
                 events: list[Any], seen: set[tuple[str, str, str, str]], ward_confirmed: bool = False,
                 venue_filter: str | None = None, venue_override: tuple[str, str] | None = None,
                 venue_address_map: list[tuple[str, str, str]] | None = None) -> None:
    today = app.TODAY
    horizon = today + timedelta(days=getattr(app, "MAX_EVENT_DISPLAY_DAYS", 60))
    squashed = _squash(app.norm(grounding_text)) if grounding_text is not None else None

    def reject(reason: str) -> None:
        status["rejected"][reason] = status["rejected"].get(reason, 0) + 1

    for row in parsed["events"]:
        try:
            day = date.fromisoformat(str(row.get("date", "")))
        except ValueError:
            reject("invalid_date")
            continue
        end_day = day
        if str(row.get("end_date") or "").strip():
            try:
                end_day = date.fromisoformat(str(row["end_date"]).strip())
            except ValueError:
                end_day = day
            if end_day < day or end_day > day + timedelta(days=400):
                end_day = day
        if end_day < today:          # 期間の催しは終了日で判定（開催中の展覧会は残す）
            reject("past_event")
            continue
        if day > horizon:
            reject("date_too_far")
            continue
        title = clean_ai_title(app.norm(row.get("title", "")), source_name)
        if not title:
            reject("empty_title")
            continue
        if app.norm(row.get("kind", "event")).lower() == "regular_service":
            reject("regular_service")
            continue
        times = []
        for key in ("start_time", "end_time"):
            value = app.norm(row.get(key, "")) or None
            if value and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                value = None
            times.append(value)
        start_time, end_time = times
        if start_time and end_time and end_time <= start_time:
            end_time = None
        weekday = row.get("weekday")
        if weekday and str(weekday).strip() != "月火水木金土日"[day.weekday()]:
            reject("weekday_mismatch")
            continue
        try:
            confidence = float(row.get("confidence", 1.0))
        except (TypeError, ValueError):
            reject("invalid_confidence")
            continue
        if confidence < 0.8:
            reject("low_confidence")
            continue
        if squashed is not None:  # 告知文は、AIが示した根拠文が本文に実在することを必須にする（作り話の防止）
            evidence = _squash(app.norm(row.get("evidence", "")))
            if len(evidence) < 4 or evidence not in squashed:
                reject("evidence_not_in_text")
                continue
        venue = app.norm(row.get("venue", "")) or venue_default
        address = address_default or app.norm(row.get("address", ""))
        for keyword, mapped_venue, mapped_address in (venue_address_map or ()):   # 例: 関口美術館の本館/東館
            if keyword in venue:
                venue, address = mapped_venue, mapped_address
                break
        if venue_filter:   # 例: 東京23FCは江戸川区陸上競技場（えどりく）での試合だけ
            if not re.search(venue_filter, f"{venue} {row.get('evidence', '')}"):
                reject("outside_target_venue")
                continue
            if venue_override:
                venue, address = venue_override
        if not venue and not address:
            reject("no_venue")
            continue
        notes = app.norm(row.get("notes", ""))
        if ward_confirmed and not address and not app.lookup_venue(venue):
            # 区立図書館・子育てひろば等、区の資料に載る会場は区内のもの。台帳に無い会場名は区名を添えて位置を調べる
            # （位置が特定できなければ下の make_event で除外され、unresolved_venues に残る）。
            address = "東京都江戸川区 " + venue
        ev = app.make_event(title, (day, end_day), venue, address, url, source_name, category=category,
                            start_time=start_time, end_time=end_time, description=notes, priority=priority)
        if not ev:
            reject(app.diagnose_rejection(title, (day, end_day), venue, address, url, notes))
            unresolved = status.setdefault("unresolved_venues", [])
            if venue not in unresolved and len(unresolved) < 20:
                unresolved.append(venue)
            continue
        key = (ev.start_date, app._title_fingerprint(ev.title), ev.start_time or "", app.norm(ev.venue))
        if key in seen:
            reject("duplicate")
            continue
        seen.add(key)
        events.append(ev)
        status["accepted"] += 1


def collect_ai_events(app: Any, page_candidates: list[dict[str, Any]] | None = None,
                      doc_sources: list[dict[str, Any]] | None = None,
                      page_sources: list[dict[str, Any]] | None = None) -> tuple[list[Any], dict[str, Any]]:
    """資料PDFと告知文をGeminiで解釈して、検証済みEventだけを返す。"""
    status: dict[str, Any] = {"name": SOURCE_LABEL, "status": "not_configured", "model": MODEL_NAME, "tier": "free_only",
                              "accepted": 0, "rejected": {}, "calls": 0, "cache_hits": 0, "skipped_budget": 0,
                              "documents": [], "pages": [], "page_sources": []}
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        status["note"] = "GEMINI_API_KEY未設定のためAI資料・告知文の解釈をスキップ"
        return [], status
    try:
        from google import genai
    except Exception as exc:
        status.update({"status": "dependency_missing", "error": str(exc)})
        return [], status
    sources = DOC_SOURCES if doc_sources is None else doc_sources
    candidates = list(page_candidates or [])
    try:
        candidates += discover_page_candidates(app, PAGE_SOURCES if page_sources is None else page_sources, status)
    except Exception as exc:  # 取得元の発見に失敗しても、資料PDFの解釈は続ける
        status["page_sources_error"] = f"{type(exc).__name__}: {exc}"
    try:
        client = genai.Client(api_key=api_key)
        cache = _load_cache()
        used: set[str] = set()
        events: list[Any] = []
        seen: set[tuple[str, str, str, str]] = set()
        raw_log: dict[str, Any] = {}

        def interpret(key: str, label: str, prompt: str, pdf: bytes | None, info: dict[str, Any],
                      url_context: str | None = None) -> dict[str, Any] | None:
            used.add(key)
            if key in cache:
                status["cache_hits"] += 1
                info["cache"] = "hit"
                return cache[key]
            if status["calls"] >= MAX_CALLS_PER_RUN:
                status["skipped_budget"] += 1
                info["status"] = "skipped_budget"
                return None
            status["calls"] += 1
            parsed = _call_gemini_url_context(client, prompt, url_context) if url_context else _call_gemini(client, prompt, pdf)
            cache[key] = parsed
            info["cache"] = "miss"
            return parsed

        for src in sources:
            for url in candidate_urls(src, app.TODAY):
                info: dict[str, Any] = {"source": src["name"], "url": url, "accepted": 0, "rejected": {}}
                data, state = _fetch_bytes(app, url)
                info["fetch"] = state
                if data is None:
                    status["documents"].append(info)
                    continue
                try:
                    key = _cache_key("doc", url, app.TODAY, data)
                    parsed = interpret(key, url, _doc_prompt(src, url, app.TODAY), data, info)
                    if parsed is not None:
                        raw_log[url] = parsed
                        info["extracted"] = len(parsed["events"])
                        sub = {"accepted": 0, "rejected": {}}
                        _accept_rows(app, parsed, source_name=f"AI資料: {src['name']}", url=url,
                                     venue_default=src.get("venue", ""), address_default=src.get("address", ""),
                                     category=src["category"], priority=src["priority"], grounding_text=None,
                                     status=sub, events=events, seen=seen, ward_confirmed=bool(src.get("ward_confirmed")))
                        info["accepted"], info["rejected"] = sub["accepted"], sub["rejected"]
                        extracted = len(parsed["events"])
                        wrong_year = sub["rejected"].get("weekday_mismatch", 0) + sub["rejected"].get("past_event", 0)
                        if extracted >= 3 and sub["accepted"] == 0 and wrong_year >= 0.7 * extracted:
                            # 曜日や日付が今年と合わない＝前年のPDFが掲載されたままの可能性が高い
                            info["verdict"] = "stale_or_wrong_year"
                            status.setdefault("stale_documents", []).append(url)
                        if sub.get("unresolved_venues"):
                            info["unresolved_venues"] = sub["unresolved_venues"]
                            status.setdefault("unresolved_venues", [])
                            status["unresolved_venues"] = sorted(set(status["unresolved_venues"]) | set(sub["unresolved_venues"]))[:30]
                        status["accepted"] += sub["accepted"]
                        for k, v in sub["rejected"].items():
                            status["rejected"][k] = status["rejected"].get(k, 0) + v
                except Exception as exc:
                    info["error"] = f"{type(exc).__name__}: {exc}"
                status["documents"].append(info)
                print(f"[AI] doc {src['name']} {url.rsplit('/', 1)[-1]}: fetch={state} cache={info.get('cache', '-')} "
                      f"extracted={info.get('extracted', 0)} accepted={info['accepted']} rejected={info['rejected']} "
                      f"{info.get('error', '')}")
        for cand in candidates:
            info = {"source": cand.get("source", ""), "title": cand["title"], "url": cand["url"], "accepted": 0, "rejected": {}}
            try:
                if cand.get("url_context"):
                    # 本文が無いので週ごとにキャッシュ（同じ週はGeminiを呼び直さない）
                    week = "%d-W%02d" % app.TODAY.isocalendar()[:2]
                    key = _cache_key("urlctx", cand["url"], app.TODAY, week + cand.get("hint", ""))
                    prompt = _text_prompt({**cand, "text": "（本文は下記URLのページを参照して読むこと）"}, app.TODAY)
                    parsed = interpret(key, cand["url"], prompt, None, info, url_context=cand["url"])
                else:
                    key = _cache_key("page", cand["url"], app.TODAY, cand["text"][:int(cand.get("max_chars", MAX_TEXT_CHARS))] + cand.get("hint", ""))
                    parsed = interpret(key, cand["url"], _text_prompt(cand, app.TODAY), None, info)
                if parsed is not None:
                    raw_log[cand["url"]] = parsed
                    info["extracted"] = len(parsed["events"])
                    sub = {"accepted": 0, "rejected": {}}
                    _accept_rows(app, parsed, source_name=f"AI告知文: {cand.get('source', '')}", url=cand["url"],
                                 venue_default=cand.get("venue", ""), address_default=cand.get("address", ""),
                                 category=cand.get("category", "区内公共・文化"), priority=int(cand.get("priority", 3)),
                                 grounding_text=cand["text"] or None, status=sub, events=events, seen=seen,
                                 ward_confirmed=bool(cand.get("ward_confirmed")),
                                 venue_filter=cand.get("venue_filter"), venue_override=cand.get("venue_override"),
                                 venue_address_map=cand.get("venue_address_map"))
                    info["accepted"], info["rejected"] = sub["accepted"], sub["rejected"]
                    status["accepted"] += sub["accepted"]
                    for k, v in sub["rejected"].items():
                        status["rejected"][k] = status["rejected"].get(k, 0) + v
            except Exception as exc:
                info["error"] = f"{type(exc).__name__}: {exc}"
            status["pages"].append(info)
            print(f"[AI] page {cand.get('source', '')} {cand['title'][:24]}: cache={info.get('cache', '-')} "
                  f"extracted={info.get('extracted', 0)} accepted={info['accepted']} rejected={info['rejected']} "
                  f"{info.get('error', '')}")
        _save_cache(cache, used)
        if raw_log:
            try:
                RAW_OUTPUT.write_text(json.dumps(raw_log, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        status["status"] = "ok" if events else "zero_valid_events"
        return events, status
    except Exception as exc:
        status.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        return [], status
