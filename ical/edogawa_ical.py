#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""江戸川区限定イベント収集・iCal/JSON生成器。

優先順位:
  1. 江戸川区公式イベントCSV / 東京都オープンデータCSV
  2. 江戸川区公式イベントカレンダー (12か月)
  3. 区内公共施設・公園・図書館・まいぷれ等の補完情報

厳格な区内判定:
  - 住所に江戸川区が明記されている、または
  - 会場が edogawa_venues.json の区内施設辞書に一致する、または
  - 区内施設が運営するイベント専用ページで会場を特定できる
  イベント名や主催者名だけでは区内と判定しない。

重要: 公式CSVの実列名は配信元の仕様変更に備えて実行時に検出する。
       未知の列構成を推測で処理せず、source_status.json に列名を記録する。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import difflib
import html as html_lib
import io
import json
import math
import os
import re
import ssl
import sys
import time
import threading
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse, parse_qs, urlencode
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup

import edogawa_places   # v3.2.35: 江戸川双六と共通の場所マスタ

ROOT = Path(__file__).resolve().parent          # data/ical（このプログラムの置き場所）
DATA_ROOT = ROOT.parent                         # data（https://shulavan.github.io/data/）
EVENTS_DIR = DATA_ROOT / "events"               # 生成結果（公開用）
CACHE_DIR = ROOT / "cache"                      # 実行のたびに自動で書き換わるキャッシュ
JST = ZoneInfo("Asia/Tokyo")
UTC = timezone.utc
# テスト・再現実行用に EDOGAWA_TODAY=YYYY-MM-DD で「今日」を固定できる（未設定なら実日付）。
TODAY = (date.fromisoformat(os.environ["EDOGAWA_TODAY"]) if os.environ.get("EDOGAWA_TODAY")
         else datetime.now(JST).date())
APP_VERSION = "3.2.39"

OUTPUT_ICS = EVENTS_DIR / "edogawa_events.ics"
OUTPUT_JSON = EVENTS_DIR / "edogawa_events.json"
OUTPUT_STATUS = EVENTS_DIR / "source_status.json"
OUTPUT_FAILED_STATUS = EVENTS_DIR / "source_status_failed.json"
# v3.2.35: 会場辞書は、江戸川双六と共通の場所マスタ（data/edogawa-places.json）の中にあります
VENUES_FILE = DATA_ROOT / "edogawa-places.json"
GEOCODE_CACHE_FILE = CACHE_DIR / "geocoding_cache.json"

CITY_BASE = "https://www.city.edogawa.tokyo.jp/cgi-bin/event_cal_multi/calendar.cgi"
CITY_CALENDAR_SITES = ((6, "江戸川区公式"), (7, "子ども未来館"), (8, "プロテクトミライ"))
CITY_EVENT_CSV = "https://www.city.edogawa.tokyo.jp/shared/system/event_csv/event_info.csv"
TOKYO_EVENT_CSV = "https://www.opendata.metro.tokyo.lg.jp/edogawa/131237_event.csv"
TOKYO_FACILITY_CSV = "https://www.opendata.metro.tokyo.lg.jp/edogawa/131237_public_facility.csv"
TOKYO_EVENTSPACE_CSV = "https://www.opendata.metro.tokyo.lg.jp/edogawa/131237_edogawaku_chiikinoeventspace.csv"
# 江戸川区公式「地図データ」。公共施設・公園などの座標を会場マスタに補完する。
CITY_MAP_CSV_SOURCES = [
    ("江戸川区地図データ・区役所事務所", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_kuyakusyo.csv"),
    ("江戸川区地図データ・図書館", "https://www.city.edogawa.tokyo.jp/documents/4408/20251121_library.csv"),
    ("江戸川区地図データ・スポーツ施設", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_sports.csv"),
    ("江戸川区地図データ・文化コミュニティ施設", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_bunka.csv"),
    ("江戸川区地図データ・健康施設", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_hoken.csv"),
    ("江戸川区地図データ・公園", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_kouen.csv"),
    ("江戸川区地図データ・親水公園", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_sinsuikouen.csv"),
    ("江戸川区地図データ・じゃぶじゃぶ池", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_jabujabu.csv"),
    ("江戸川区地図データ・レクリエーション施設", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_reku.csv"),
    ("江戸川区地図データ・小学校", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_elementary_schools.csv"),
    ("江戸川区地図データ・中学校", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_juniorhigh_schools.csv"),
    ("江戸川区地図データ・都立私立学校", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_toritsu_shiritsukou.csv"),
    ("江戸川区地図データ・銭湯", "https://www.city.edogawa.tokyo.jp/documents/4408/20251211_sento.csv"),
]

USER_AGENT = (
    "Mozilla/5.0 (compatible; EdogawaEventCalendar/3.0; "
    "+https://github.com/shulavan/games)"
)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ja,en-US;q=0.8,en;q=0.6"})
_FETCH_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_FETCH_CACHE_LOCK = threading.Lock()

EXCLUDED_TEXT = (
    "詳細検索へ", "一覧はこちら", "もっと見る", "ニュース一覧", "イベント一覧",
    "お知らせ一覧", "アクセス", "フロアガイド", "チケット購入", "募集終了",
)
# ページ自体がイベントではないことが明らかなタイトル。完全一致・見出し語の双方で除外する。
NON_EVENT_PAGE_TITLES = {
    "くらし手続き", "よくある問い合わせqa", "よくある質問", "faq", "サイトマップ",
    "スポーツ文化", "健康医療福祉", "組織図と組織一覧", "組織図", "組織一覧",
    "区政情報", "区の紹介", "施設案内", "アクセス", "交通アクセス", "お問い合わせ",
    "お知らせ", "ニュース", "イベント情報", "イベント一覧", "新着情報", "トップページ",
    "フロア案内", "フロアガイド", "館内案内", "施設概要", "外国の方向け生活情報",
    "区内の主なイベント", "子育て教育", "まちづくり環境", "施設情報", "people",
    "このページに関するお問い合わせ", "このページに関するお問い合わせ先",
    "このページに関するお問合せ", "このページに関するお問合せ先",
    # v3.2.38: サイトのナビ見出し（トップページの「カテゴリ」等）がタイトルになった誤登録を防ぐ
    "カテゴリ", "カテゴリー", "カテゴリから探す", "カテゴリーから探す", "メニュー", "メインメニュー",
    "グローバルナビゲーション", "トピックス", "注目情報", "ピックアップ", "おすすめ情報", "ホーム",
    "本文", "本文へ", "本文へ移動", "ページの先頭へ", "ページトップへ", "サイト内検索", "検索",
    "english", "menu", "home", "top", "category", "categories", "topics", "news", "index",
    "江戸川区", "江戸川区ホームページ", "江戸川区公式ホームページ",
}
NON_EVENT_TITLE_PREFIXES = (
    "サイトマップ", "よくある質問", "よくある問い合わせ", "組織図", "組織一覧",
    "施設案内", "カテゴリ一覧", "カテゴリー一覧", "ジャンル一覧", "お知らせ一覧",
    "ニュース一覧", "イベント一覧", "くらし・手続き", "健康・医療・福祉",
    "フロア案内", "フロアガイド", "館内案内", "外国の方向け生活情報",
    "このページに関するお問い合わせ", "このページに関するお問合せ",
    "区内の主なイベント", "子育て・教育", "まちづくり・環境", "施設情報",
)
MAX_EVENT_LOOKAHEAD_DAYS = 550  # 収集・日付解析時の安全上限
MAX_EVENT_DISPLAY_DAYS = 60  # 公開カレンダーに掲載する先の日数
MAX_EVENT_DURATION_DAYS = 366

# 江戸川区外の代表的な施設名。会場名だけでなく詳細本文にも適用する。
# 特に施設運営者のニュース一覧に、別施設で開催する催事が掲載されるケースを防ぐ。
OUTSIDE_FACILITY_TERMS = (
    "恩賜上野動物園", "東京都恩賜上野動物園", "上野動物園", "上野公園",
    "上野恩賜公園", "東京国立博物館", "国立科学博物館", "東京都美術館",
    "東京文化会館", "浅草文化観光センター", "東京ビッグサイト",
    "日本科学未来館", "葛飾区郷土と天文の博物館", "すみだ水族館",
    "千葉市動物公園", "市川市動植物園", "浦安市文化会館",
)


def outside_facility_mention(text: str) -> str | None:
    """区外施設名の記載を検出。表記揺れを吸収して最初に一致した施設名を返す。"""
    value = norm(text)
    for term in sorted(OUTSIDE_FACILITY_TERMS, key=len, reverse=True):
        if term in value:
            return term
    return None


APPLICATION_CLOSED_TERMS = ("申込は終了しました", "申し込みは終了しました", "募集終了", "受付終了")
FOOTER_CUTOFF_TERMS = (
    "イベント情報をiPhone・iPad端末", "イベント情報をiPhone/iPad端末",
    "このページに関するお問い合わせ", "このページに関するお問合せ",
    "このページに関するお問い合わせ先", "このページに関するお問合せ先",
)


def normalize_event_url(value: str) -> str:
    """比較用のイベントURL正規形。追跡パラメータとフラグメントのみ除去する。"""
    if not value:
        return ""
    parsed = urlparse(value.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = []
    for key, vals in parse_qs(parsed.query, keep_blank_values=True).items():
        lk = key.casefold()
        if lk.startswith("utm_") or lk in {"fbclid", "gclid", "yclid", "_ga", "mc_cid", "mc_eid", "ref"}:
            continue
        for val in vals:
            query.append((key, val))
    query.sort()
    return f"https://{host}{path}" + ("?" + urlencode(query, doseq=True) if query else "")


def _feed_urls() -> set[str]:
    """CSV配信ファイル自体のURL。個別イベントの詳細URLではないため同一性判定・UIDに使わない。"""
    return {normalize_event_url(x) for x in (CITY_EVENT_CSV, TOKYO_EVENT_CSV, TOKYO_FACILITY_CSV,
                                              TOKYO_EVENTSPACE_CSV)} - {""}


def event_url_set(ev: "Event") -> set[str]:
    feeds = _feed_urls()
    urls = {normalize_event_url(x) for x in (ev.source_urls + ([ev.url] if ev.url else []))}
    return {u for u in urls if u and u not in feeds}


def normalize_category(value: str) -> str:
    """利用者向けにカテゴリ名を短く統一する。"""
    category = norm(value).strip("[]［］")
    aliases = {
        "区公式オープンデータ": "区公式",
        "区内公共・公園": "区内公園",
        "区内公共・文化": "区内文化",
        "学校公開イベント": "学校公開",
        "地域・まいぷれ": "まいぷれ",
    }
    return aliases.get(category, category)


def clean_source_boilerplate_lines(lines: list[str]) -> list[str]:
    """区公式・公園・学校公開ページの共通ナビゲーションを除去する。"""
    school_nav = {
        "ニュース", "お知らせ", "学校生活・行事等", "総合的な探究の時間",
        "youtube", "受検生の方", "卒業生の方", "経営企画室より", "同窓会(輝篠会)より",
    }
    cleaned: list[str] = []
    in_park_year_nav = False
    for raw in lines:
        line = norm(raw)
        if not line:
            continue
        if line == "年別":
            in_park_year_nav = True
            continue
        if in_park_year_nav and re.fullmatch(r"20(?:26|25|24|23|22|21)年", line):
            continue
        if in_park_year_nav:
            in_park_year_nav = False
        # 江戸川区公式ページの定型導入文
        line = re.sub(r"^ページID\s*[：:]?\s*\d+\s*ここから本文です。?\s*", "", line)
        line = re.sub(r"^ページID\s*[：:]?\s*\d+\s*", "", line)
        line = line.replace("ここから本文です。", "").strip()
        if not line:
            continue
        # 公園サイトの年別アーカイブナビゲーション
        if re.search(r"年別.*2026年.*2025年.*2024年.*2023年.*2022年.*2021年", line):
            continue
        if re.fullmatch(r"年別(?:\s*20(?:26|25|24|23|22|21)年)+", line):
            continue
        # 学校サイト共通ナビ。単独行だけを対象にし、本文中の語句は残す。
        if line.casefold() in {x.casefold() for x in school_nav}:
            continue
        cleaned.append(line)
    return cleaned


def clean_location_text(value: str) -> str:
    """会場欄のナビ・交通案内・重複を除去する。"""
    value = re.sub(r"(?:\s*[<>«»‹›]\s*){2,}", " ", str(value or ""))   # 「大ホール < < < < < 住所」（ページ送りの矢印）
    text = norm(value)
    text = re.split(r"\s*ホームページ\s*", text, maxsplit=1)[0]
    # 住所欄に続けて貼り付けられた別項目（講師・開館時間・休館日・問合せ）を落とす。
    text = re.split(r"\s+(?:出演者|講師|開館時間|休館日|問合せ|お問い合わせ|託児は|託児\(|\(注\))", text, maxsplit=1)[0]
    text = re.split(r"(?:【(?:電車|バス|車|徒歩|公共交通機関)|(?:電車|バス|車|公共交通機関)をご利用の場合|アクセス方法|交通アクセス|公共交通機関)", text, maxsplit=1)[0]
    return text.strip(" ・|｜")


def combine_location(venue: str, address: str) -> str:
    """会場名と住所を重複なく連結する。"""
    venue, address = clean_location_text(venue), clean_location_text(address)
    if not venue:
        return address
    if not address:
        return venue
    compact_v = re.sub(r"[\s　]", "", venue)
    compact_a = re.sub(r"[\s　]", "", address)
    venue_core = compact_v.replace("駅前", "")
    if compact_v and (compact_v in compact_a or (venue_core and venue_core in compact_a)):
        return address
    if compact_a and compact_a in compact_v:
        return venue
    return venue + " " + address


def clean_description_text(value: str) -> str:
    """イベント本文からカレンダー取込案内・問い合わせ等のフッターを除去。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    cut = len(text)
    for marker in FOOTER_CUTOFF_TERMS:
        pos = text.find(marker)
        if pos >= 0:
            cut = min(cut, pos)
    text = text[:cut]
    lines = [norm(line) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def is_application_closed(title: str) -> bool:
    return any(term in norm(title) for term in APPLICATION_CLOSED_TERMS)


def is_annual_overview_page(title: str, url: str = "") -> bool:
    t = re.sub(r"[\s　・･/／｜|:：()（）]+", "", norm(title)).casefold()
    if t in {"イベントカレンダー", "年間イベント", "年間行事", "区内の主なイベント"}:
        return True
    path = urlparse(url).path.casefold() if url else ""
    return path.endswith("/kankomidokoro/event/index.html") or path.endswith("/kankomidokoro/event/")


_MEMBERS_EXPLICIT = re.compile(
    r"会員(?:限定|のみ|専用|対象|向け)|組合員(?:限定|のみ)|関係者(?:限定|のみ|向け)|招待者(?:限定|のみ)|非公開|"
    r"一般(?:の)?(?:方|来場者)?(?:の)?(?:参加|入場|来場)(?:は)?(?:できません|不可)")
_MEMBERS_MEETING = re.compile(
    r"(?:定時|臨時)?総会|理事会|役員会|評議員会|運営委員会|同窓会|退職(?:教職員|者|校長|公務員)?の会|OB会|OG会|親睦会")
_ORGANIZATION_NAME = re.compile(
    r"(?:の会|協会|連盟|連合会?|組合|学会|同窓会|財団|法人|クラブ|医師会|歯科医師会|薬剤師会|商工会|商工会議所|町会|自治会|婦人会|PTA|支部|本部)$")
_PUBLIC_EVENT_WORDS = re.compile(
    r"展|祭|まつり|フェス|フェア|マルシェ|コンサート|演奏会|公演|ライブ|上映|講座|講習|セミナー|教室|体験|ワークショップ|"
    r"発表会|説明会|相談会|大会|試合|見学会|無料|どなたでも|一般")
_BOOKING_CALENDAR_SOURCES = ("タワーホール船堀", "総合文化センター")


def is_members_only_event(title: str, text: str = "", source: str = "") -> bool:
    """会員・関係者向けの行事（総会・理事会・団体の会合など）は、区民向けカレンダーに載せない。

    * 題名に総会・理事会・同窓会・「〇〇退職教職員の会」等があれば除外。
    * 題名か説明冒頭に「会員限定」「関係者のみ」「非公開」等があれば除外。
    * 施設の貸出予定表（タワーホール船堀・総合文化センター）では、団体名だけの題名（公開行事らしい語を含まない）も除外。
    """
    t = norm(title)
    if _MEMBERS_MEETING.search(t) or _MEMBERS_EXPLICIT.search(t):
        return True
    if _MEMBERS_EXPLICIT.search(norm(text)[:160]):
        return True
    if any(x in source for x in _BOOKING_CALENDAR_SOURCES):
        bare = re.sub(r"\s*[\[［【(（].*?[\]］】)）]\s*", "", t)
        if _ORGANIZATION_NAME.search(bare) and not _PUBLIC_EVENT_WORDS.search(bare):
            return True
    return False


def is_site_top_url(url: str) -> bool:
    """サイトのトップ・一覧のindex（/、/index.html、/event/index.html等）か。"""
    if not url:
        return False
    path = urlparse(url).path.lower()
    return path in ("", "/", "/index.html", "/index.htm", "/index.php", "/top.html", "/event/", "/event/index.html")


def is_non_event_page(title: str, text: str = "", url: str = "") -> bool:
    """案内・カテゴリ・FAQ等をイベントとして誤登録しないための共通ゲート。"""
    if is_annual_overview_page(title, url) or is_application_closed(title):
        return True
    # 「出品申込受付開始」「予約開始」等は、受付開始日の案内であって行事の開催日ではない。
    if re.search(r"(?:受付|申込み?|申し込み|応募|予約|募集|発売)開始", norm(title)):
        return True
    if url and _same_host(url, CITY_BASE) and is_site_top_url(url):
        return True  # 区公式サイトのトップページは個別イベントではない
    path_for_exclusion = urlparse(url).path.casefold() if url else ""
    # 子ども未来館の施設トップページはキャッチコピーや開催日一覧を含む案内ページであり、
    # 個別イベントではない。イベント詳細URLは除外しない。
    if (path_for_exclusion.rstrip("/").endswith("/e027/kosodate/kenzenikusei/mirai/index.html")
            or path_for_exclusion.rstrip("/") == "/miraikan/index.html"):
        return True
    t = re.sub(r"[\s　・･/／｜|:：()（）]+", "", norm(title)).casefold()
    field_only_titles = {"主催", "後援", "協力", "共催", "問合せ", "問い合わせ", "お問い合わせ",
                         "開催日", "開催日時", "開催場所", "場所", "会場", "住所", "所在地", "内容", "対象", "定員", "費用", "料金",
                         "持ち物", "申し込み", "申込み", "申込", "申し込み期間", "申し込み方法", "申込方法", "ホームページ",
                         "関連リンク", "関連情報", "備考", "注意事項", "アクセス", "交通", "駐車場", "持ちもの", "服装"}
    if not t or t in {re.sub(r"[\s　・･/／｜|:：()（）]+", "", x).casefold()
                    for x in NON_EVENT_PAGE_TITLES | field_only_titles}:
        return True
    normalized_title = re.sub(r"[\s　・･/／｜|:：()（）]+", "", norm(title))
    normalized_prefixes = [re.sub(r"[\s　・･/／｜|:：()（）]+", "", x) for x in NON_EVENT_TITLE_PREFIXES]
    if any(normalized_title.startswith(x) for x in normalized_prefixes):
        return True
    # 施設紹介ページはタイトル語で判定する。本文中の一般的な「施設紹介」は
    # イベントの説明にも登場するため、本文だけを根拠に除外しない。
    # URLがカテゴリ/サイト案内で、タイトルもイベント名らしくないものを除外。
    path = urlparse(url).path.lower() if url else ""
    if any(x in path for x in ("/sitemap", "/faq", "/organization", "/about/", "/category/")):
        if not any(w in norm(title) for w in EVENT_WORDS):
            return True
    return False


def collapse_weekly_period_spans(title: str, spans: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """「週間/ウィーク」イベントの日別掲載を連続した1つの期間にまとめる。

    区公式カレンダーの日別セルから同一URLが7件として集まるケースを対象にする。
    日付に欠落がある場合は、別開催日の可能性があるため統合しない。
    """
    if not re.search(r"(?:週間|ウィーク)", norm(title), re.I) or len(spans) < 2:
        return spans
    ordered = sorted(set(spans), key=lambda item: (item[0], item[1]))
    # 期間が重複または隣接している場合だけ連結する。間に空白日があれば維持。
    start, end = ordered[0]
    for next_start, next_end in ordered[1:]:
        if next_start > end + timedelta(days=1):
            return spans
        if next_end > end:
            end = next_end
    return [(start, end)]


def normalize_calendar_candidate_spans(title: str, spans: list[tuple[date, date]],
                                       detail_text: str = "") -> tuple[list[tuple[date, date]], bool]:
    """公式カレンダー候補の日付を正規化し、週間イベントの期間再展開を防ぐ。

    type=3の日別一覧では、同じ週間イベントの「開始日～終了日」が各日の
    リンク文字列に繰り返し含まれる。これを1期間へ集約した後、説明文にある
    「イベントを開催」等の語で再び日別展開すると元の重複が復活するため、
    週間タイトルの明示的な期間はここで固定する。
    """
    weekly_spans = collapse_weekly_period_spans(title, spans)
    is_week_period = bool(
        re.search(r"(?:週間|ウィーク)", norm(title), re.I)
        and len(weekly_spans) == 1
        and weekly_spans[0][0] < weekly_spans[0][1]
    )
    if is_week_period:
        return weekly_spans, True
    return expand_recurring_spans(detail_text, weekly_spans), False


def valid_event_span(span: tuple[date, date], today: date | None = None) -> tuple[bool, str]:
    """過去イベント・遠すぎる日付・異常な長期開催を安全側に除外。"""
    today = today or TODAY
    start, end = span
    if end < start:
        return False, "invalid_date_range"
    if end < today:
        return False, "past_event"
    if start > today + timedelta(days=MAX_EVENT_LOOKAHEAD_DAYS):
        return False, "date_too_far"
    if (end - start).days > MAX_EVENT_DURATION_DAYS:
        return False, "abnormally_long_event"
    return True, "ok"
APPLICATION_DATE_TERMS = (
    "申込期間", "申し込み期間", "申込開始", "申込締切", "申込期限", "受付期間",
    "受付開始", "受付締切", "応募期間", "応募開始", "応募締切", "販売期間",
    "発売日", "更新日", "掲載日", "公開日", "投稿日", "募集期間",
)
EVENT_DATE_HEADINGS = ("開催日時", "開催日", "開催期間", "開催日程", "開催スケジュール", "実施日", "実施日時", "実施期間", "配信期間", "アーカイブ配信期間", "見逃し配信期間", "オンデマンド配信期間", "日時", "日程")
VENUE_HEADINGS = ("場所", "会場", "開催場所", "実施場所", "施設")
ADDRESS_HEADINGS = ("住所", "所在地", "会場住所", "開催場所住所")
STOP_HEADINGS = (
    "申し込み", "申込み", "申込", "場所", "会場", "住所", "所在地", "内容",
    "対象", "定員", "費用", "料金", "問合せ", "問い合わせ", "主催", "備考",
    "関連資料", "関連リンク", "このページに関するお問い合わせ",
)
EVENT_WORDS = (
    "イベント", "開催", "フェス", "フェスタ", "まつり", "祭り", "講座", "教室",
    "体験", "コンサート", "公演", "展示", "展覧会", "マルシェ", "大会", "セミナー",
    "ワークショップ", "見学会", "説明会", "マルシェ", "音楽会", "発表会",
    "物産展", "フリーマーケット", "フリマ", "おはなし会", "上映会", "読書会",
    "人形劇", "工作会", "相談会", "説明会", "学校見学会", "授業公開", "部活動体験",
    "ボードゲーム", "科学あそび", "演芸", "落語会", "スポーツ教室", "試合", "大会等予定表",
    "観察会", "探鳥会", "ツアー", "ウォーク", "クリーン活動", "自然観察",
)
# 江戸川区以外の東京都23区・近隣自治体を明示。会場住所に含まれる場合は必ず除外。
OUTSIDE_WARD_TERMS = (
    # 江戸川区以外の東京23区
    "千代田区", "中央区", "港区", "新宿区", "文京区", "台東区", "墨田区",
    "江東区", "品川区", "目黒区", "大田区", "世田谷区", "渋谷区", "中野区",
    "杉並区", "豊島区", "北区", "荒川区", "板橋区", "練馬区", "足立区", "葛飾区",
    # 東京都以外の全都道府県。区内外が混在する記載も安全側に倒して除外。
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県",
    "茨城県", "栃木県", "群馬県", "埼玉県", "千葉県", "神奈川県",
    "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県", "岐阜県",
    "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県",
    "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県",
    "徳島県", "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県",
    "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
    # 江戸川区周辺の市区名（都道府県名が省略されるページにも対応）
    "江戸川区外", "市川市", "浦安市", "船橋市", "松戸市", "三郷市", "八潮市",
    "横浜市", "川崎市",
)

# CSV列名はデータ提供元で表記揺れがあるため、別名候補を複数持つ。
CSV_ALIASES = {
    "title": ("イベント名", "催し名", "催事名", "イベントタイトル", "タイトル", "名称", "件名", "name", "title", "event_name"),
    "start": ("開催日", "開催日時", "開催開始日", "開催期間", "開始日", "開始日時", "日付", "start_date", "start", "event_date", "日程"),
    "end": ("終了日", "終了日時", "開催終了日", "end_date", "end"),
    "venue": ("場所名称（おでかけスポット）", "場所名称", "場所・名称", "会場", "開催場所", "場所", "施設名", "施設名称", "会場名", "venue", "place"),
    "address": ("所在地_連結表記", "町名番地", "住所", "会場住所", "開催場所住所", "所在地", "address", "住所詳細"),
    "city": ("市区町村名", "市区町村", "所在地_市区町村", "市町村名", "自治体名", "city_name", "city"),
    "city_code": ("市区町村コード", "全国地方公共団体コード", "localgov_code", "city_code"),
    "pref": ("都道府県名", "都道府県", "prefecture", "pref"),
    "url": ("ホームページURL", "コンテンツURL", "詳細URL", "関連URL", "リンク", "URL", "url", "web"),
    "image": ("イベント画像のURL", "画像URL", "写真URL", "サムネイル", "画像", "image_url", "image"),
    "description": ("PR文", "紹介PR文", "概要", "説明", "内容", "イベント内容", "description", "summary"),
    "lat": ("緯度", "latitude", "lat"),
    "lon": ("経度", "longitude", "lon", "lng"),
    "start_time": ("開始時刻", "開始時間", "開始時間", "start_time"),
    "end_time": ("終了時刻", "終了時間", "end_time"),
}

@dataclass
class Event:
    title: str
    start_date: str
    end_date: str
    venue: str
    address: str
    url: str
    category: str = "地域イベント"
    source: str = ""
    source_urls: list[str] = field(default_factory=list)
    start_time: str | None = None
    end_time: str | None = None
    image_url: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    coordinate_quality: str | None = None
    priority: int = 4
    description: str = ""
    verified_location: bool = True
    multi_venue: bool = False
    place_id: str | None = None   # v3.2.35: 共通の場所マスタ（data/edogawa-places.json）の場所ID

    @property
    def all_day(self) -> bool:
        return not (self.start_time and self.end_time)


def norm(s: Any) -> str:
    if s is None:
        return ""
    t = unicodedata.normalize("NFKC", str(s))
    t = t.replace("\u3000", " ")
    return re.sub(r"\s+", " ", t).strip()


def era_to_western(text: str) -> str:
    def repl(m: re.Match) -> str:
        era = m.group(1)
        yr = int(m.group(2))
        base = {"令和": 2018, "R": 2018, "平成": 1988, "H": 1988, "昭和": 1925, "S": 1925}.get(era, 0)
        return f"{base + yr}年"
    return re.sub(r"(令和|平成|昭和|R|H|S)\s*(\d{1,2})\s*年", repl, norm(text), flags=re.I)


def _year_for_month(month: int, today: date = TODAY, base_year: int | None = None) -> int:
    """年なし日付は過去側に倒さず、今後365日以内の最も近い日付を選ぶ。"""
    years = [today.year - 1, today.year, today.year + 1, today.year + 2]
    candidates = []
    for y in years:
        if base_year and y < base_year - 1:
            continue
        try:
            d = date(y, month, 1)
        except ValueError:
            continue
        if d >= today.replace(day=1) - timedelta(days=1) and d <= today + timedelta(days=400):
            candidates.append(y)
    future = [y for y in candidates if date(y, month, 1) >= today - timedelta(days=1)]
    if future:
        return min(future)
    return max(candidates) if candidates else today.year


def _parse_date_token(token: str, base_year: int | None = None) -> date | None:
    t = era_to_western(token)
    t = norm(t).replace("年 ", "年")
    m = re.search(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日?", t)
    if m:
        y = int(m.group(1)) if m.group(1) else (base_year or _year_for_month(int(m.group(2))))
        try:
            d = date(y, int(m.group(2)), int(m.group(3)))
            if not m.group(1) and d < TODAY - timedelta(days=30):
                d = date(y + 1, d.month, d.day)
            return d
        except ValueError:
            return None
    m = re.search(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", t)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


_WEEKDAYS = "月火水木金土日"


def year_from_weekday(month: int, day: int, weekday: str, today: date | None = None) -> int | None:
    """年の書かれていない「12月26日(土)」を、曜日が一致する年で確定する（v3.2.28）。

    今日の90日前〜300日後の範囲で曜日が一致する年が1つだけのときに限り採用する。
    同じ月日・曜日は5〜11年おきにしか重ならないため、この範囲ではほぼ一意に決まる。
    """
    today = today or TODAY
    if not weekday or weekday not in _WEEKDAYS:
        return None
    hits = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if today - timedelta(days=90) <= d <= today + timedelta(days=300) and _WEEKDAYS[d.weekday()] == weekday:
            hits.append(year)
    return hits[0] if len(hits) == 1 else None


def normalize_date_notation(text: str) -> str:
    """日付の書き方の揺れを「YYYY年M月D日」「M月D日(曜)」にそろえる（v3.2.28）。

    * 「'26.12.20」「’26.12.20」（江戸川区総合レクリエーション公園）→ 2026年12月20日
    * 「12/26(土)」「12/05(土)」（年なし・曜日あり）→ 12月26日(土)。曜日のない「1/2」は分数等と区別できないため変換しない。
    """
    text = re.sub(r"[’'‘](\d{2})\.(\d{1,2})\.(\d{1,2})(?!\d)",
                  lambda m: f"20{m.group(1)}年{int(m.group(2))}月{int(m.group(3))}日", text)
    text = re.sub(r"(?<![\d/年.])(\d{1,2})/(\d{1,2})(?![\d/])\s*(?=[（(]\s*[月火水木金土日])",
                  lambda m: f"{int(m.group(1))}月{int(m.group(2))}日", text)
    return text


def parse_date_spans(raw: str, base_year: int | None = None, include_past: bool = False,
                     require_year: bool = False) -> list[tuple[date, date]]:
    """開催日欄にある日付を範囲/単日として取得。申込・掲載日欄には使わない。"""
    text = era_to_western(raw)
    text = normalize_date_notation(norm(text).replace("（", "(").replace("）", ")"))
    pat = re.compile(r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
    found: list[tuple[date, int, int]] = []
    for m in pat.finditer(text):
        y = int(m.group(1)) if m.group(1) else None
        mo, day = int(m.group(2)), int(m.group(3))
        if not (1 <= mo <= 12 and 1 <= day <= 31):
            continue
        if y is None and base_year is None and require_year:
            # 詳細記事では開催年の根拠がない月日を未来日として採用しない。
            # ただし曜日が書かれていて、曜日から年が一意に決まる場合は採用する（v3.2.28）。
            wd = re.match(r"\s*\(\s*([月火水木金土日])", text[m.end():])
            y = year_from_weekday(mo, day, wd.group(1)) if wd else None
            if y is None:
                continue
        yy = y or (base_year or _year_for_month(mo))
        try:
            d = date(yy, mo, day)
        except ValueError:
            continue
        if not m.group(1):
            # 年なし日付に曜日があり、基準年では曜日が合わない場合（12月掲載の1月開催など）は曜日で年を決め直す。
            wd = re.match(r"\s*\(\s*([月火水木金土日])", text[m.end():])
            if wd and _WEEKDAYS[d.weekday()] != wd.group(1):
                fixed = year_from_weekday(mo, day, wd.group(1))
                if fixed is None:
                    continue
                yy, d = fixed, date(fixed, mo, day)
                y = fixed
        # 汎用パーサーの従来互換は維持する。一方、詳細記事は require_year=True
        # とし、本文/URL/公開情報で年を確定できない日付を採用しない。
        if y is None and base_year is None and not require_year and d < TODAY - timedelta(days=30):
            try:
                d = date(yy + 1, mo, day)
            except ValueError:
                continue
        found.append((d, m.start(), m.end()))
    # ISO形式も補完
    for m in re.finditer(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", text):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            found.append((d, m.start(), m.end()))
        except ValueError:
            pass
    found.sort(key=lambda x: x[1])
    # 「12月1日～5日」「12/1～5」のように月を省略した終了日も補完する。
    shorthand: list[tuple[date, int, int]] = []
    for d1, _a, e1 in list(found):
        tail = text[e1:]
        m_short = re.match(r"\s*(?:[（(]?[月火水木金土日](?:曜日)?[）)]?)?\s*(?:から|～|〜|~|−|―|ー|-)\s*(?!20\d{2}\s*年)(\d{1,2})\s*日?", tail)
        if m_short:
            day2 = int(m_short.group(1))
            year2, month2 = d1.year, d1.month
            try:
                d2 = date(year2, month2, day2)
                if d2 < d1:
                    # 月/年を省略した年越しは根拠がないため採用しない。
                    continue
                shorthand.append((d2, e1 + m_short.start(1), e1 + m_short.end(1)))
            except ValueError:
                pass
    found.extend(shorthand)
    # 重複 token (和暦変換後とISOなど) を整理
    unique = []
    seen = set()
    for d, a, b in sorted(found, key=lambda x: x[1]):
        if d not in seen:
            unique.append((d, a, b)); seen.add(d)
    spans: list[tuple[date, date]] = []
    i = 0
    while i < len(unique):
        d1, _, e1 = unique[i]
        if i + 1 < len(unique):
            d2, s2, _ = unique[i + 1]
            sep = text[e1:s2]
            if re.search(r"(?:から|～|〜|~|\-|−|―|ー|／)\s*$", sep) or re.search(r"^\s*(?:から|～|〜|~|\-|−|―)", sep):
                # 12月→1月など、年なしの年越し範囲を補正
                if d2 < d1 and re.search(r"\d{4}\s*年", text[e1:s2]) is False:
                    try: d2 = date(d2.year + 1, d2.month, d2.day)
                    except ValueError: pass
                spans.append((d1, d2)); i += 2; continue
        spans.append((d1, d1)); i += 1
    return [(a, b) for a, b in spans if (include_past or b >= TODAY) and a <= TODAY + timedelta(days=550)]


def parse_time_range(raw: str) -> tuple[str | None, str | None]:
    t = norm(raw)
    patterns = [
        r"(?P<h1>\d{1,2})\s*時\s*(?P<m1>\d{1,2})?\s*分?\s*(?:から|～|〜|~|－|-)\s*(?P<h2>\d{1,2})\s*時\s*(?P<m2>\d{1,2})?\s*分?",
        r"(?P<h1>\d{1,2}):(?P<m1>\d{2})\s*(?:から|～|〜|~|－|-)\s*(?P<h2>\d{1,2}):(?P<m2>\d{2})",
    ]
    for p in patterns:
        m = re.search(p, t)
        if m:
            h1, m1 = int(m.group("h1")), int(m.group("m1") or 0)
            h2, m2 = int(m.group("h2")), int(m.group("m2") or 0)
            if 0 <= h1 <= 23 and 0 <= h2 <= 24 and 0 <= m1 < 60 and 0 <= m2 < 60:
                return f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}"
    return None, None


def load_venues() -> dict[str, dict[str, Any]]:
    """共通の場所マスタから会場辞書（別名 → 会場）を作る。旧形式（edogawa_venues.json の形）のファイルもそのまま読める。"""
    try:
        data = json.loads(VENUES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("places"), list):
        return edogawa_places.venues_dict(data)
    return data if isinstance(data, dict) else {}

VENUES = load_venues()


def lookup_venue(text: str) -> dict[str, Any] | None:
    t = norm(text)
    for alias in sorted(VENUES, key=len, reverse=True):
        if alias and alias in t:
            v = dict(VENUES[alias]); v.setdefault("alias", alias)
            return v
    return None


def contains_outside_region(address: str) -> bool:
    a = norm(address)
    return any(term in a for term in OUTSIDE_WARD_TERMS)


def _compact_address(value: str) -> str:
    return re.sub(r"[\s　、,。・‐‑‒–—―ー－/]+", "", norm(value))


_KANJI_DIGITS = str.maketrans("〇一二三四五六七八九", "0123456789")


def address_key(value: str) -> tuple[str, str, str] | None:
    """住所を (町名, 丁目, 番) に正規化する。「船堀四丁目1番1号」と「船堀4-1-1」を同じ住所として扱う。"""
    t = norm(value).translate(_KANJI_DIGITS)
    m = re.search(r"江戸川区\s*([^\d\s（）()]+?)\s*(\d+)\s*(?:丁目|-|‐|－)\s*(\d+)", t)
    return (m.group(1), m.group(2), m.group(3)) if m else None


def lookup_venue_for(text: str, address: str = "") -> dict[str, Any] | None:
    """会場名から台帳を引く。会場欄に複数の施設名が含まれる場合（「タワーホール船堀3階 えどがわエコセンター
    多目的ルーム」）は、イベントの住所と一致する施設を優先する（最長一致だと別の施設の位置になる）。"""
    key = address_key(address) if address else None
    t = norm(text)
    if key:
        for alias in sorted(VENUES, key=len, reverse=True):
            if alias and alias in t and address_key(VENUES[alias].get("address", "")) == key:
                found = dict(VENUES[alias])
                found.setdefault("alias", alias)
                return found
    return lookup_venue(text)


def verify_edogawa_location(address: str, venue: str, default_venue: str | None = None) -> tuple[bool, dict[str, Any] | None, str]:
    """開催場所そのものが江戸川区内と裏付けられる場合だけ許可する。"""
    a, v = norm(address), norm(venue)
    if contains_outside_region(a):
        return False, None, "outside_address"
    if contains_outside_region(v):
        return False, None, "outside_venue"
    if outside_facility_mention(a):
        return False, None, "outside_facility_address"
    if outside_facility_mention(v):
        return False, None, "outside_facility_venue"
    if a and "江戸川区" in a:
        return True, lookup_venue_for(v, a) or lookup_venue(a), "address_edogawa"

    reg = lookup_venue_for(v, a) or lookup_venue(a)
    if reg and "江戸川区" in norm(reg.get("address", "")):
        if not a:
            return True, reg, "known_venue"
        # 住所欄が町名・番地だけの場合、既知施設の住所末尾と一致する場合だけ許可。
        ra = _compact_address(reg.get("address", ""))
        ca = _compact_address(a)
        if ca and (ca in ra or ra.endswith(ca)):
            return True, reg, "known_venue_address_match"
        return False, None, "address_conflicts_or_incomplete"

    # 施設専用のイベント一覧で、詳細側にも会場/住所の記載がない場合に限り既定会場を使う。
    if default_venue and not a:
        default_reg = lookup_venue(default_venue)
        subvenue_terms = ("大ホール", "小ホール", "展示ホール", "ホール", "会議室", "体育館", "校庭",
                          "教室", "講堂", "館内", "本館", "施設内", "公園内", "園内", "園内各所",
                          "広場", "多目的室", "研修室", "スタジオ", "校内")
        is_internal_space = bool(v) and any(term in v for term in subvenue_terms)
        if default_reg and "江戸川区" in norm(default_reg.get("address", "")):
            if not v:
                return True, default_reg, "source_bound_venue"
            if is_internal_space:
                return True, default_reg, "source_bound_subvenue"
    if a:
        return False, None, "address_not_edogawa"
    return False, None, "location_unverified"

def section_after_heading(lines: list[str], headings: Iterable[str], stop: Iterable[str] = STOP_HEADINGS) -> str:
    headset = tuple(norm(x) for x in headings)
    stopset = tuple(norm(x) for x in stop)
    for i, line in enumerate(lines):
        n = norm(line).strip("：:")
        for h in headset:
            if n == h:
                collected = []
                for nxt in lines[i + 1:i + 7]:
                    nn = norm(nxt)
                    if not nn:
                        continue
                    if nn.rstrip("：:") in stopset or any(nn.startswith(x) and len(nn) > len(x) for x in stopset):
                        break
                    collected.append(nn)
                return " ".join(collected)
            if n.startswith(h + "：") or n.startswith(h + ":"):
                return n[len(h) + 1:].strip()
    return ""


def section_lines_after_heading(lines: list[str], headings: Iterable[str],
                                stop: Iterable[str] = STOP_HEADINGS) -> list[str]:
    """見出し配下の行を保持して返す。開催日の補足・雨天予備日を誤登録しないために使用。"""
    headset = tuple(norm(x) for x in headings)
    stopset = tuple(norm(x) for x in stop)
    collected_all: list[str] = []
    seen_lines: set[str] = set()
    for i, line in enumerate(lines):
        n = norm(line).strip("：:")
        matched_heading = next((h for h in headset if n == h), None)
        if matched_heading:
            # 日付欄に複数の開催日・時刻が縦に並ぶCMSに対応する。
            # 旧実装の10行制限では後半の開催日が欠落することがあった。
            for nxt in lines[i + 1:i + 51]:
                nn = norm(nxt)
                if not nn:
                    continue
                if nn.rstrip("：:") in stopset or any(nn.startswith(x) and len(nn) > len(x) for x in stopset):
                    break
                if nn not in seen_lines:
                    collected_all.append(nn)
                    seen_lines.add(nn)
        else:
            for h in headset:
                if n.startswith(h + "：") or n.startswith(h + ":"):
                    value = n[len(h) + 1:].strip()
                    if value and value not in seen_lines:
                        collected_all.append(value)
                        seen_lines.add(value)
                    break
    return collected_all


def is_contingency_date_line(line: str) -> bool:
    n = norm(line)
    return any(word in n for word in ("雨天の場合", "雨天時", "雨天中止", "荒天の場合", "荒天時",
                                      "予備日", "延期の場合", "延期となる場合", "延期します",
                                      "振替日", "予備日程", "中止の場合", "順延"))


def extract_url_year(url: str) -> int | None:
    """URLパスに明示された記事年を取得する（例: /2022/）。"""
    try:
        path = urlparse(url).path
    except Exception:
        return None
    matches = re.findall(r"(?<!\d)(20\d{2})(?!\d)", path)
    for value in matches:
        year = int(value)
        if 2000 <= year <= TODAY.year + 1:
            return year
    return None


def jsonld_event_sessions(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """schema.org の Event（JSON-LD）から開催日・時刻を読む（v3.2.28。タワーホール船堀など The Events Calendar 系）。"""
    out: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            kind = node.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if any(str(k).endswith("Event") for k in kinds) and node.get("startDate"):
                out.append(node)
            for key in ("@graph", "itemListElement", "item"):
                if key in node:
                    walk(node[key])

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            walk(json.loads(script.string or script.get_text() or ""))
        except (ValueError, TypeError):
            continue
    sessions: list[dict[str, Any]] = []
    for node in out:
        m1 = re.match(r"(20\d{2})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?", str(node.get("startDate", "")))
        if not m1:
            continue
        m2 = re.match(r"(20\d{2})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?", str(node.get("endDate", "")))
        try:
            start = date(int(m1.group(1)), int(m1.group(2)), int(m1.group(3)))
            end = date(int(m2.group(1)), int(m2.group(2)), int(m2.group(3))) if m2 else start
        except ValueError:
            continue
        if end < start:
            end = start
        st = f"{m1.group(4)}:{m1.group(5)}" if m1.group(4) else None
        et = f"{m2.group(4)}:{m2.group(5)}" if m2 and m2.group(4) else None
        if st == "00:00" and et in (None, "23:59"):
            st = et = None                              # 終日イベントの表記
        sessions.append({"span": (start, end), "start_time": st, "end_time": et,
                         "name": norm(html_lib.unescape(str(node.get("name", ""))))})
    return sessions


LABELED_DATE_KEYS = ("開催日時", "開催日", "開催期日", "開催期間", "開催日程", "日時", "日程", "日付", "会期", "実施日", "実施日時")
LABELED_VENUE_KEYS = ("開催場所", "会場", "場所", "実施場所")
LABELED_ADDRESS_KEYS = ("住所", "所在地", "会場住所")


def labeled_fields(soup: BeautifulSoup) -> dict[str, list[str]]:
    """表（th→td）・定義リスト（dt→dd）・「見出しp＋本文p」の項目を {ラベル: 値の行} で返す（v3.2.28）。

    まいぷれ（table.table01）、アリオ（.schedule の p.heading/p.text）など、本文の行の並びに頼らずに
    開催日・会場を読むための補助。最初に見つかった値を採用する。
    """
    fields: dict[str, list[str]] = {}

    def put(label: str, node: Any) -> None:
        key = norm(label).strip("：: 　【】〖〗")
        if not key or len(key) > 12 or key in fields:
            return
        value = [norm(x) for x in node.get_text("\n").split("\n") if norm(x)]
        if value:
            fields[key] = value

    for tr in soup.find_all("tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            put(th.get_text(" ", strip=True), td)
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            put(dt.get_text(" ", strip=True), dd)
    for head in soup.find_all(["p", "div", "span"], class_=re.compile(r"^(?:heading|label|ttl|title)$", re.I)):
        value = head.find_next_sibling(["p", "div", "span"])
        if value is not None and len(head.get_text(strip=True)) <= 8:
            put(head.get_text(" ", strip=True), value)
    return fields


def _first_field(fields: dict[str, list[str]], keys: Iterable[str]) -> list[str]:
    for key in keys:
        if fields.get(key):
            return fields[key]
    return []


def split_venue_and_address(lines: list[str]) -> tuple[str, str]:
    """「江戸川区立東葛西さくら公園 / 東京都江戸川区東葛西4-10-1 / 東京メトロ…」を会場名と住所に分ける。"""
    venue, address = "", ""
    for line in lines:
        if not address and re.search(r"(?:東京都)?江戸川区[^\s、。]{2,}\d", line):
            address = re.split(r"[（(／/]|\s(?:最寄|アクセス|東京メトロ|都営|JR)", line, maxsplit=1)[0].strip()
        elif not venue and not re.search(r"徒歩|駅より|駅から|下車|バス|IC|駐車|駐輪", line):
            venue = line
    return venue, address


def stage_time_range(text: str) -> tuple[str | None, str | None]:
    """「開演：13時30分」「終演：16時00分」形式（ホールの公演情報）。"""
    t = norm(text)
    ms = re.search(r"開演\s*[：:]?\s*(\d{1,2})\s*(?:時|:|：)\s*(\d{1,2})?", t)
    me = re.search(r"終演(?:予定)?\s*[：:]?\s*(\d{1,2})\s*(?:時|:|：)\s*(\d{1,2})?", t)
    if not ms:
        return None, None
    start = f"{int(ms.group(1)):02d}:{int(ms.group(2) or 0):02d}"
    end = f"{int(me.group(1)):02d}:{int(me.group(2) or 0):02d}" if me else None
    if end and end <= start:
        end = None
    return start, end


def extract_detail(html: str, page_url: str, default_venue: str | None = None) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    ld_sessions = jsonld_event_sessions(soup)          # scriptを除去する前に読む
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    # MyPlue等、main/articleタグを使わずコンテンツ用クラスを持つページを優先。
    # まいぷれはページによってmain/articleを使わず、イベント詳細を独自カラムに格納する。
    # 詳細カラム候補を先に探し、ページ全体の共通ナビ・カテゴリ一覧を本文へ混ぜない。
    detail_pattern = re.compile(r"(?:event[-_]?detail|detail[-_]?event|event[-_]?contents?|event[-_]?body|main[-_]?contents?|contents[-_]?main|article[-_]?body|eventDetail|mainContents)", re.I)
    detail_candidates = soup.find_all(["div", "section"], attrs={"class": detail_pattern})
    detail_candidates += soup.find_all(["div", "section"], id=detail_pattern)
    detail_candidates = [x for x in detail_candidates if getattr(x, "attrs", None) is not None]
    # 最小の詳細コンテナを選ぶ。外側のラッパーを選ぶとサイドバーまで含むため。
    detail_candidates.sort(key=lambda x: len(x.find_all(True)))
    is_mypl = "mypl.net" in urlparse(page_url).netloc.lower()
    main = ((detail_candidates[0] if detail_candidates else None) if is_mypl else None) or (
            soup.find("main") or soup.find("article") or
            (detail_candidates[0] if detail_candidates else None) or soup.body or soup)
    for el in main.find_all(["nav", "footer", "header", "aside", "form"]):
        el.decompose()
    # ResultSetは走査開始時点の子孫一覧を保持するため、親要素をdecompose()
    # した後も、その子孫が一覧に残る。分解済みTagはattrs=Noneになるので、
    # そのままget()すると AttributeError で全収集処理が停止してしまう。
    # attrsを確認し、クラス属性が文字列の場合も安全に正規化する。
    for el in list(main.find_all(True)):
        attrs = getattr(el, "attrs", None)
        if attrs is None:
            continue
        el_id = attrs.get("id", "")
        classes = attrs.get("class", [])
        if isinstance(classes, str):
            classes = classes.split()
        marker = " ".join([str(el_id), " ".join(str(c) for c in classes)]).casefold()
        if re.search(r"(?:global[-_ ]?nav|site[-_ ]?nav|gnav|breadcrumb|side[-_ ]?menu|footer[-_ ]?menu|header[-_ ]?menu)", marker):
            el.decompose()
    title_el = main.find("h1") or soup.find("h1") or main.find(["h2", "h3"])
    title = norm(title_el.get_text(" ", strip=True)) if title_el else ""
    # 図書館など「イベント情報」がH1、個別イベント名がH3/H4のCMSに対応。
    if is_non_event_page(title, url=page_url) and not is_application_closed(title):
        # （申込終了の題名はそのまま残し、後段で除外する。見出しの「持ち物」等を題名にしない）
        # H1が「主催」「開催日」などの項目ラベルになっているCMSでは、
        # 本文のイベント見出しを優先する。ページ共通タイトルはイベント名にしない。
        candidates = list(reversed(main.find_all(["h2", "h3", "h4"])))
        for heading in candidates:
            candidate_title = norm(heading.get_text(" ", strip=True))
            if candidate_title and not is_non_event_page(candidate_title, url=page_url):
                title_el, title = heading, candidate_title
                break
    lines = [norm(x) for x in main.get_text("\n", strip=True).splitlines() if norm(x)]
    # 記事公開年を取得し、開催日欄に年が省略されている場合の基準年にする。
    # 記事公開日自体は開催日として使わない。
    published_year = None
    for meta_name in ("article:published_time", "datePublished", "pubdate", "publishdate"):
        node = soup.find("meta", attrs={"property": meta_name}) or soup.find("meta", attrs={"name": meta_name})
        value = node.get("content", "") if node else ""
        match = re.search(r"(20\d{2})", str(value))
        if match:
            published_year = int(match.group(1)); break
    if published_year is None:
        for time_node in soup.find_all("time"):
            value = time_node.get("datetime", "") or time_node.get_text(" ", strip=True)
            match = re.search(r"(20\d{2})", norm(value))
            if match:
                published_year = int(match.group(1)); break
    if published_year is None:
        for line in lines[:30]:
            if any(term in line for term in ("公開日", "掲載日", "投稿日", "更新日")):
                match = re.search(r"(20\d{2})年?", era_to_western(line))
                if match:
                    published_year = int(match.group(1)); break
    # URLアーカイブ年は、公開メタデータが欠落している/更新日で上書きされる
    # 古い記事の年なし開催日を未来へ繰り越さないための基準年として使う。
    url_year = extract_url_year(page_url)
    if url_year is not None:
        published_year = url_year
    # まいぷれは詳細本文の前後に開催中止の注意書き・シェア導線・媒体案内が
    # 同じカラムへ連結されることがある。本文抽出の前後をイベント見出しで囲う。
    if is_mypl:
        # タイトルの後ろに「| まいぷれ[江戸川区]」等が付くH1にも対応。
        title_candidates = [title]
        title_candidates.extend([norm(x) for x in re.split(r"[|｜]", title) if norm(x)])
        title_keys = [re.sub(r"\s+", "", x) for x in title_candidates if x]
        title_primary = re.split(r"[|｜]", title, maxsplit=1)[0].strip()
        generic_mypl_title = bool(re.search(r"イベント詳細|イベントカレンダー|イベント一覧", title_primary))
        title_line_index = (None if generic_mypl_title else next((i for i, line in enumerate(lines)
                                 if any(key and key in re.sub(r"\s+", "", line) for key in title_keys)), None))
        if title_line_index is not None:
            lines = lines[title_line_index:]
        else:
            # H1がサイト共通タイトルになっている子育てイベント等は、イベント固有の
            # 日時・開催日見出しより前にある共通告知を除く。
            detail_start = next((i for i, line in enumerate(lines)
                                 if re.match(r"^(?:〖|【)?(?:日時|開催日|開催日時|開催場所|会場)(?:〗|】)?\s*[：:]?", line)), None)
            if detail_start is not None:
                lines = lines[detail_start:]
        mypl_nav_markers = ("地元暮らしをちょっぴり楽しく", "グルメ", "ショッピング", "美容・健康", "暮らし・相談", "全て", "すべて")
        lines = [line for line in lines if not any(marker in line for marker in mypl_nav_markers)]
        mypl_footer_markers = (
            "人気のキーワード", "人気キーワード", "関連キーワード",
            "地図で場所を確認する", "地図で場所を確認", "掲載ご希望の方はこちら",
            "フリーマーケットやイベント、おでかけ記事などをお届け",
            "まいぷれとは", "シェア mypl_edogawa",
        )
        # 「掲載ご希望の方はこちら」等はページ上部（見出しの直前）にも出るため、開催日欄より後だけを探す（v3.2.28）。
        footer_from = next((i for i, line in enumerate(lines)
                            if norm(line).strip("：:") in ("開催日", "開催日時", "開催期間", "開催場所", "日時")), 0)
        footer_index = next((i for i, line in enumerate(lines)
                             if i >= footer_from and (any(marker in line for marker in mypl_footer_markers)
                             or re.match(r"^シェア(?:\s|$)", line))), None)
        if footer_index is not None:
            lines = lines[:footer_index]
        # 詳細ページ上部に出る中止・延期の共通注意書きが見出しより前に残る場合の保険。
        lines = [line for line in lines if not line.startswith("開催予定のイベントが中止・延期になっている場合がございます")]
    lines = clean_source_boilerplate_lines(lines)
    # 子ども未来館CMSは本文カラム内にJavaScript案内・言語切替・パンくずを
    # 連結することがある。更新日より前は共通ナビゲーションとして除去する。
    joined_lines = " ".join(lines)
    if "このサイトではJavaScriptを使用したコンテンツ" in joined_lines:
        update_idx = next((i for i, line in enumerate(lines)
                           if re.match(r"^更新日\s*[：:]", line)), None)
        if update_idx is not None:
            lines = lines[update_idx:]
        else:
            # 更新日表示がないテンプレートでは、固有タイトルの行から本文を開始。
            title_idx = next((i for i, line in enumerate(lines)
                              if title and title in line), None)
            if title_idx is not None:
                lines = lines[title_idx:]
    # 開催日見出しの配下だけを開催日根拠にする。記事公開日・更新日・掲載日を
    # ページ全体から拾う旧方式は、ニュース記事を「今日開催」と誤登録するため廃止。
    date_lines = section_lines_after_heading(lines, EVENT_DATE_HEADINGS, stop=STOP_HEADINGS)
    if not date_lines:
        # CMSによっては見出しを使わず「開催日：」形式で記載するため、明示ラベルを許可。
        date_lines = [x.split("：", 1)[-1].split(":", 1)[-1].strip()
                      for x in lines
                      if re.match(r"^(?:開催日|開催日時|開催期日|開催期間|実施日|実施日時|会期|配信期間|アーカイブ配信期間)\s*[：:]", x)
                      and not any(k in x for k in APPLICATION_DATE_TERMS)]
    else:
        # 同じ開催日時欄の途中に「対象」「定員」等の別見出しが挟まり、
        # その後に第2回の日付が続くCMS対策。明示的な日付+時刻の行だけを
        # 追加し、申込/掲載/更新/予備日などは開催日として拾わない。
        for candidate in lines:
            if candidate in date_lines or is_contingency_date_line(candidate):
                continue
            if any(term in candidate for term in APPLICATION_DATE_TERMS + ("受付", "申込", "申し込み", "応募")):
                continue
            if parse_time_range(candidate)[0] and parse_date_spans(candidate, base_year=published_year, require_year=True):
                date_lines.append(candidate)
    # ニュース形式の告知は開催日見出しがない場合がある。
    # 「12月10日に開催」「12月10日に実施します」等、同じ文中に開催意図が明記された行だけ補う。
    publication_terms = ("公開日", "掲載日", "投稿日", "更新日", "配信日", "発信日", "お知らせ日", "更新", "掲載", "公開")
    event_cues = ("開催します", "開催いたします", "開催されます", "開催予定", "開催する予定",
                  "実施します", "実施いたします", "行います", "行ないます", "開きます", "会期")
    for line in lines:
        if any(term in line for term in publication_terms) or is_contingency_date_line(line):
            continue
        if any(cue in line for cue in event_cues) and parse_date_spans(line, base_year=published_year, require_year=True):
            if line not in date_lines:
                date_lines.append(line)
    # 内容欄などの「2026年12月3日 9時から16時、12月9日 13時から16時、…」を日付ごとの行に分ける。
    for line in lines:
        fragments = expand_yearless_date_fragments(line)
        if fragments and not any(term in line for term in publication_terms) and not is_contingency_date_line(line):
            date_lines = [x for x in date_lines if x != line] + [f for f in fragments if f not in date_lines]
    date_text = " ".join(x for x in date_lines if not is_contingency_date_line(x))
    spans = parse_date_spans(date_text, base_year=published_year, require_year=True)
    # 時刻は開催日時欄だけから取る。申込期間・開館時間を誤って開催時刻にしない。
    is_archive_period = bool(re.search(
        r"アーカイブ(?:配信)?期間|配信期間|見逃し配信|オンデマンド配信|録画配信|動画公開期間|公開期間",
        date_text + " " + " ".join(lines[:80])))
    # アーカイブ/見逃し配信の公開期間は、元講演の時刻やページ内の別時刻を
    # 引き継がず、終日の日付範囲として登録する。
    time_start, time_end = (None, None) if is_archive_period else parse_time_range(date_text)
    # 日ごとに開催時刻が異なる案内に対応し、開催日時欄の各行を個別セッション化。
    # 例: 11/30 13:00～15:00、12/1 10:00～12:00。
    sessions: list[dict[str, Any]] = []
    for date_line in date_lines:
        line_spans = parse_date_spans(date_line, base_year=published_year, require_year=True)
        if not line_spans:
            continue
        line_start, line_end = ((None, None) if is_archive_period else parse_time_range(date_line))
        for line_span in line_spans:
            for daily_span in expand_recurring_spans(date_line, [line_span]):
                sessions.append({"span": daily_span, "start_time": line_start, "end_time": line_end})
    # 日付行に時刻が無く、本文に「各日13時30分~16時30分に開催」とだけある案内（連続講座など）。
    if not is_archive_period and sessions and not any(x.get("start_time") for x in sessions):
        body = norm(" ".join(lines[:200]))
        idx = body.find("各日")
        if idx >= 0:
            each_start, each_end = parse_time_range(body[idx:idx + 40])
            if each_start:
                for x in sessions:
                    x["start_time"], x["end_time"] = each_start, each_end
                if not time_start:
                    time_start, time_end = each_start, each_end
    # 「障害者週間」等は公式カレンダーの日別セルで同一URLが複数日に
    # 登録されることがある。日別の終日セッションが連続している場合だけ、
    # 週間イベントとして1つの期間に戻す。時刻付き/不連続日程は変更しない。
    if (re.search(r"(?:週間|ウィーク)", norm(title), re.I)
            and sessions and all(x.get("start_time") is None and x.get("end_time") is None
                                 and x["span"][0] == x["span"][1] for x in sessions)):
        collapsed = collapse_weekly_period_spans(title, [x["span"] for x in sessions])
        if len(collapsed) == 1:
            spans = collapsed
            sessions = [{"span": collapsed[0], "start_time": None, "end_time": None}]
    # v3.2.28: 本文の行の並びで開催日を読めないページの補助。
    #   (1) 表・定義リストの「開催日」「日程」等の項目（まいぷれ・アリオ等） (2) schema.org Event の JSON-LD（タワーホール等）
    fields = labeled_fields(soup)
    if not spans:
        field_dates = [x for x in _first_field(fields, LABELED_DATE_KEYS) if not is_contingency_date_line(x)]
        field_text = " ".join(field_dates)
        field_spans = parse_date_spans(field_text, base_year=published_year, require_year=True) if field_text else []
        if field_spans:
            spans = field_spans
            date_text = field_text
            time_start, time_end = parse_time_range(field_text)
            if not time_start:
                time_start, time_end = parse_time_range(" ".join(_first_field(fields, ("時間", "開催時間"))))
            sessions = [{"span": sp, "start_time": time_start, "end_time": time_end} for sp in spans]
    if not spans and ld_sessions:
        spans = [x["span"] for x in ld_sessions if x["span"][1] >= TODAY - timedelta(days=1)] or [x["span"] for x in ld_sessions]
        sessions = [{"span": x["span"], "start_time": x["start_time"], "end_time": x["end_time"]} for x in ld_sessions]
        time_start, time_end = sessions[0]["start_time"], sessions[0]["end_time"]
        date_text = " ".join(f"{a.isoformat()}〜{b.isoformat()}" for a, b in spans)
    if spans and not time_start:
        stage_start, stage_end = stage_time_range(" ".join(lines[:120]))
        if stage_start and len(spans) == 1:
            time_start, time_end = stage_start, stage_end
            for x in sessions:
                if not x.get("start_time"):
                    x["start_time"], x["end_time"] = stage_start, stage_end
    venue_text = section_after_heading(lines, VENUE_HEADINGS, stop=ADDRESS_HEADINGS + STOP_HEADINGS)
    address_text = section_after_heading(lines, ADDRESS_HEADINGS, stop=("内容", "対象", "定員", "費用", "料金", "問合せ", "主催", "備考"))
    address_text = clean_location_text(address_text)
    # アクセス案内が住所欄に連結されたサイトでは、住所の先頭部分だけを残す。
    address_text = re.split(r"(?:【(?:電車|バス|車)|(?:電車|バス|車)をご利用の場合|アクセス方法|交通アクセス)", address_text, maxsplit=1)[0].strip()
    if not venue_text:
        field_venue, field_address = split_venue_and_address(_first_field(fields, LABELED_VENUE_KEYS))
        venue_text = field_venue
        if not address_text:
            address_text = field_address or split_venue_and_address(_first_field(fields, LABELED_ADDRESS_KEYS))[1]
    # 「江戸川区立東葛西さくら公園 東京都江戸川区東葛西4-10-1 東京メトロ…」のように会場欄に住所・交通案内が続く場合は分ける（v3.2.28）。
    m_addr = re.search(r"\s(?:東京都)?江戸川区[^\s、。]{2,}?\d[\d\-－丁目番地号]*", venue_text or "")
    if m_addr and m_addr.start() > 0:
        if not address_text:
            address_text = m_addr.group(0).strip()
        venue_text = venue_text[:m_addr.start()].strip()
    venue_reg = lookup_venue(venue_text) or lookup_venue(title) or lookup_venue(" ".join(lines[:100]))
    # 固定施設の専用イベント一覧では、詳細記事に会場欄がないことがある。
    # その場合だけ、取得元に設定した既知の施設会場を住所マスタに結びつける。
    if not venue_reg and not venue_text and default_venue:
        venue_reg = lookup_venue(default_venue)
    venue = venue_text or (venue_reg.get("name") if venue_reg else "") or (default_venue or "")
    address = address_text
    if not address and venue_reg:
        address = venue_reg.get("address", "")
    image_url = pick_detail_image(soup, main, page_url)
    full_text = "\n".join(lines)
    official_url = None
    for a in main.find_all("a", href=True):
        href = urljoin(page_url, a.get("href", "").strip())
        label = norm(a.get_text(" ", strip=True) + " " + a.get("title", ""))
        if ("city.edogawa.tokyo.jp" in urlparse(href).netloc.lower() and
                (any(k in label for k in ("公式", "詳細", "イベントページ", "ホームページ", "開催案内")) or
                 "/event/" in urlparse(href).path.lower() or urlparse(href).path.lower().endswith(".html"))):
            official_url = href
            break
    non_event = is_non_event_page(title, full_text, page_url)
    outside_facility = outside_facility_mention(full_text)
    return {"title": title, "date_text": date_text, "spans": spans, "sessions": sessions,
            "start_time": time_start, "end_time": time_end, "venue": venue,
            "address": address, "image_url": image_url, "text": full_text,
            "official_url": official_url,
            "venue_registry": venue_reg, "is_non_event_page": non_event,
            "outside_facility_mention": outside_facility, "published_year": published_year}


# 図書館サイトのTLSハンドシェイク失敗向けに、段階的に緩めて再試行する（証明書検証は常に有効のまま）。
TLS_FALLBACK_PROFILES = (
    ("TLS1.2/seclevel1", ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_2, "DEFAULT:@SECLEVEL=1", False),
    ("TLS1.0+/seclevel0/legacy", ssl.TLSVersion.TLSv1, ssl.TLSVersion.MAXIMUM_SUPPORTED, "ALL:@SECLEVEL=0", True),
)


class TLS12FallbackAdapter(HTTPAdapter):
    """一部の自治体サイト向けにTLSバージョン/暗号スイートを限定して緩める接続アダプター。"""
    def __init__(self, *args: Any, profile: tuple = TLS_FALLBACK_PROFILES[0], **kwargs: Any) -> None:
        self._profile = profile
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        _name, min_v, max_v, ciphers, legacy = self._profile
        context = ssl.create_default_context()
        context.minimum_version = min_v
        context.maximum_version = max_v
        context.set_ciphers(ciphers)
        if legacy and hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            context.options |= ssl.OP_LEGACY_SERVER_CONNECT
        pool_kwargs["ssl_context"] = context
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)


def fetch_library_tls12(url: str, params: dict[str, Any] | None = None, timeout: int = 20):
    """図書館サイトのTLSハンドシェイク失敗時のみ、設定を段階的に緩めて再取得する。"""
    errors: list[str] = []
    for profile in TLS_FALLBACK_PROFILES:
        session = requests.Session()
        session.headers.update(SESSION.headers)
        session.mount("https://", TLS12FallbackAdapter(profile=profile))
        try:
            response = session.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            response.encoding = response.apparent_encoding or "utf-8"
            fetch_library_tls12.last_profile = profile[0]  # type: ignore[attr-defined]
            return response.text, len(response.content), response.status_code
        except Exception as exc:
            errors.append(f"[{profile[0]}] {type(exc).__name__}: {str(exc)[:160]}")
    raise RuntimeError(" / ".join(errors))


def fetch_text(url: str, params: dict[str, Any] | None = None, timeout: int = 15) -> tuple[str | None, dict[str, Any]]:
    """成功ページを実行中だけキャッシュし、一時的な通信障害のみ1回再試行する。"""
    query = urlencode(sorted((params or {}).items()), doseq=True)
    cache_key = url + ("?" + query if query else "")
    with _FETCH_CACHE_LOCK:
        cached = _FETCH_CACHE.get(cache_key)
    if cached:
        body, cached_meta = cached
        return body, {**cached_meta, "cache_hit": True}

    meta = {"url": url, "http_status": None, "bytes": 0, "error": None,
            "attempts": 0, "cache_hit": False}
    transient_statuses = {429, 500, 502, 503, 504}
    for attempt in range(2):
        meta["attempts"] = attempt + 1
        try:
            r = SESSION.get(url, params=params, timeout=timeout)
            meta["http_status"] = r.status_code
            if r.status_code in transient_statuses and attempt == 0:
                time.sleep(0.5)
                continue
            r.raise_for_status()
            r.encoding = r.apparent_encoding or "utf-8"
            body = r.text
            meta["bytes"] = len(r.content)
            with _FETCH_CACHE_LOCK:
                _FETCH_CACHE[cache_key] = (body, dict(meta))
            return body, meta
        except Exception as e:
            meta["error"] = f"{type(e).__name__}: {e}"
            if "library.city.edogawa.tokyo.jp" in (urlparse(url).hostname or "") and isinstance(e, requests.exceptions.SSLError):
                try:
                    body, size, code = fetch_library_tls12(url, params=params, timeout=timeout)
                    meta.update({"http_status": code, "bytes": size, "error": None,
                                 "tls_fallback": (lambda p: p if isinstance(p, str) else "TLS1.2")(
                                     getattr(fetch_library_tls12, "last_profile", None))})
                    with _FETCH_CACHE_LOCK:
                        _FETCH_CACHE[cache_key] = (body, dict(meta))
                    return body, meta
                except Exception as tls_error:
                    meta["tls_fallback_error"] = f"{type(tls_error).__name__}: {tls_error}"
            if attempt == 0 and (meta.get("http_status") is None or meta.get("http_status") in transient_statuses):
                time.sleep(0.5)
                continue
            return None, meta
    return None, meta


def _calendar_day(td) -> int | None:
    text = norm(td.get_text(" ", strip=True))
    m = re.match(r"^(\d{1,2})(?:\s*日|\D|$)", text)
    if m and 1 <= int(m.group(1)) <= 31:
        return int(m.group(1))
    for node in td.find_all(["span", "div", "p", "a", "strong"]):
        m = re.fullmatch(r"(\d{1,2})(?:日)?", norm(node.get_text(" ", strip=True)))
        if m and 1 <= int(m.group(1)) <= 31:
            return int(m.group(1))
    return None


def clean_title(title: str) -> str:
    t = norm(title)
    t = re.sub(r"^(?:\d{1,2}月\d{1,2}日?\s*)+", "", t)
    t = re.sub(r"\s*(?:開催のお知らせ|イベント情報)$", "", t)
    return t.strip(" ・|｜")


# 会場座標の補完。住所は国土地理院住所検索API、施設名のみの場合はNominatimを利用。
_GEOCODE_CACHE: dict[str, dict[str, Any]] = {}
_GEOCODE_CACHE_LOADED = False
_GEOCODE_LAST_NOMINATIM = 0.0
GEOCODE_STATS = {"cache_hits": 0, "gsi_queries": 0, "nominatim_queries": 0,
                 "success": 0, "failed": 0, "outside": 0}

def _load_geocode_cache() -> None:
    global _GEOCODE_CACHE_LOADED
    if _GEOCODE_CACHE_LOADED:
        return
    _GEOCODE_CACHE_LOADED = True
    try:
        data = json.loads(GEOCODE_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _GEOCODE_CACHE.update(data)
    except Exception:
        pass

COORD_CHECK_MAX_QUERIES = 150   # 1回の実行で、住所の再照合のために新規に問い合わせる件数の上限（結果は geocoding_cache.json に保存）
COORD_MISMATCH_KM = 0.8          # 住所から求めた位置と、使っている座標がこれ以上離れていたら住所側を採用する


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def address_query(value: str) -> str | None:
    """検索用の住所（丁目・番まで含むものだけ）。「東葛西9丁目3番地3号」→「東京都江戸川区東葛西9-3-3」"""
    t = norm(value).translate(_KANJI_DIGITS)
    m = re.search(r"江戸川区\s*([^\d\s（）()]+?)\s*(\d+)\s*(?:丁目|-|‐|－)\s*(\d+)(?:\s*(?:番地|番|-|‐|－)\s*(\d+))?", t)
    if not m:
        return None
    return f"東京都江戸川区{m.group(1)}{m.group(2)}-{m.group(3)}" + (f"-{m.group(4)}" if m.group(4) else "")


def validate_event_coordinates(events: list[Event], geocode: Any = None,
                               max_queries: int = COORD_CHECK_MAX_QUERIES) -> dict[str, Any]:
    """出力する全イベントの座標を、住所から求めた位置と突き合わせる。大きくずれていれば住所側を採用する。

    台帳の概算座標(legacy_approximate)・CSVの緯度経度・施設名の別名一致による取り違えなど、座標の出所に依らず
    「住所と座標が食い違う」ケースを検出して直す（例: アリオ葛西、えどがわエコセンター）。住所が丁目・番まで
    特定できないイベント、複数会場イベント、位置を取得できなかった住所はそのままにする。
    """
    geocode = geocode or geocode_edogawa_location
    report: dict[str, Any] = {"events_checked": 0, "addresses_queried": 0, "unverifiable_addresses": 0,
                              "corrected": 0, "samples": []}
    cache: dict[str, tuple[float, float] | None] = {}
    for ev in sorted(events, key=lambda e: (e.address, e.title, e.start_date)):
        if ev.latitude is None or ev.longitude is None or ev.multi_venue:
            continue
        query = address_query(ev.address)
        if not query:
            continue
        report["events_checked"] += 1
        if query not in cache:
            if report["addresses_queried"] >= max_queries:
                cache[query] = None
            else:
                report["addresses_queried"] += 1
                lat, lon, _provider = geocode(query)
                cache[query] = (lat, lon) if lat is not None and lon is not None else None
                if cache[query] is None:
                    report["unverifiable_addresses"] += 1
        found = cache[query]
        if not found:
            continue
        km = haversine_km(ev.latitude, ev.longitude, found[0], found[1])
        if km > COORD_MISMATCH_KM:
            if len(report["samples"]) < 40:
                report["samples"].append({"title": ev.title[:40], "address": ev.address[:40], "old": [ev.latitude, ev.longitude],
                                          "new": [found[0], found[1]], "km": round(km, 2)})
            ev.latitude, ev.longitude = found
            ev.coordinate_quality = "address_geocoded_gsi"
            report["corrected"] += 1
    return report


def _inside_edogawa_bounds(lat: float, lon: float) -> bool:
    # 区の外周を囲む安全側の検索範囲。行政区名も別途照合する。
    return 35.58 <= lat <= 35.80 and 139.80 <= lon <= 139.95

def geocode_edogawa_location(address: str, venue: str = "") -> tuple[float | None, float | None, str | None]:
    """江戸川区内と行政区名まで確認できた座標だけ返す。失敗時はNone。"""
    global _GEOCODE_LAST_NOMINATIM
    _load_geocode_cache()
    raw_address = norm(address)
    raw_venue = norm(venue)
    # 区のイベント詳細欄に混入する「ホームページ」「アクセス」以降のリンク文字列を除去。
    clean_address = re.split(r"(?:ホームページ|アクセス方法|関連リンク|地図)", raw_address, maxsplit=1)[0].strip(" ・,、")
    clean_venue = re.split(r"(?:講師|出演者|主催|ホームページ|アクセス)", raw_venue, maxsplit=1)[0].strip(" ・,、")
    query = clean_address or (f"東京都江戸川区{clean_venue}" if clean_venue else "")
    if not query or contains_outside_region(query):
        return None, None, None
    key = _compact_address(query)
    cached = _GEOCODE_CACHE.get(key)
    if cached:
        GEOCODE_STATS["cache_hits"] += 1
        if cached.get("municipality") == "江戸川区":
            return float(cached["lat"]), float(cached["lon"]), cached.get("provider", "geocoding_cache")
        return None, None, None
    # GSI住所検索は日本国内住所の無償API。返却住所に江戸川区を含む候補だけ採用。
    if "江戸川区" in query:
        try:
            GEOCODE_STATS["gsi_queries"] += 1
            r = SESSION.get("https://msearch.gsi.go.jp/address-search/AddressSearch",
                            params={"q": query}, timeout=12)
            r.raise_for_status()
            candidates = r.json()
            for item in candidates if isinstance(candidates, list) else []:
                title = norm(item.get("properties", {}).get("title", ""))
                coords = item.get("geometry", {}).get("coordinates", [])
                # 「東京都江戸川区」だけの行政区域代表点は会場座標として採用しない。
                if "江戸川区" not in title or len(coords) < 2 or not re.search(r"\d|丁目", title):
                    continue
                lon, lat = float(coords[0]), float(coords[1])
                if _inside_edogawa_bounds(lat, lon):
                    value = {"lat": lat, "lon": lon, "municipality": "江戸川区", "provider": "GSI"}
                    _GEOCODE_CACHE[key] = value
                    GEOCODE_STATS["success"] += 1
                    return lat, lon, "GSI"
                GEOCODE_STATS["outside"] += 1
        except Exception:
            pass
    # 施設名のみの会場はNominatimで検索。公開APIの利用規約に従い毎秒1件以下に制限。
    if raw_venue:
        try:
            wait = 1.1 - (time.monotonic() - _GEOCODE_LAST_NOMINATIM)
            if wait > 0:
                time.sleep(wait)
            _GEOCODE_LAST_NOMINATIM = time.monotonic()
            GEOCODE_STATS["nominatim_queries"] += 1
            r = SESSION.get("https://nominatim.openstreetmap.org/search",
                            params={"q": f"{clean_venue}, 江戸川区, 東京都, 日本", "format": "jsonv2",
                                    "addressdetails": 1, "limit": 5, "countrycodes": "jp"}, timeout=15,
                            headers={"User-Agent": "EdogawaEventCalendar/3.2.1 (https://github.com/shulavan/games)"})
            r.raise_for_status()
            for item in (r.json() if isinstance(r.json(), list) else []):
                ad = item.get("address", {})
                municipality = " ".join(str(ad.get(k, "")) for k in
                                         ("city", "borough", "city_district", "town", "municipality"))
                lat, lon = float(item["lat"]), float(item["lon"])
                if "江戸川区" in municipality and _inside_edogawa_bounds(lat, lon):
                    value = {"lat": lat, "lon": lon, "municipality": "江戸川区", "provider": "Nominatim"}
                    _GEOCODE_CACHE[key] = value
                    GEOCODE_STATS["success"] += 1
                    return lat, lon, "Nominatim"
                GEOCODE_STATS["outside"] += 1
        except Exception:
            pass
    GEOCODE_STATS["failed"] += 1
    return None, None, None

def save_geocode_cache() -> None:
    if _GEOCODE_CACHE:
        try:
            GEOCODE_CACHE_FILE.write_text(json.dumps(_GEOCODE_CACHE, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

def expand_yearless_date_fragments(line: str) -> list[str]:
    """「2026年12月3日(木)9時00分から16時00分、12月9日(水)13時00分から16時00分」のように、
    2つ目以降の日付に年が無い1行を、年付きの断片（日付+時刻ごと）に分ける。条件を満たさなければ空。"""
    t = norm(line)
    parts = re.split(r"[、,，]\s*(?=\d{1,2}月\s*\d{1,2}日)", t)
    if len(parts) < 2:
        return []
    year: int | None = None
    prev_month = 0
    out: list[str] = []
    for part in parts:
        ym = re.search(r"(\d{4})年\s*(\d{1,2})月", part)
        mm = re.match(r"\s*(\d{1,2})月\s*\d{1,2}日", part)
        if ym:
            year, prev_month = int(ym.group(1)), int(ym.group(2))
        elif mm and year:
            month = int(mm.group(1))
            if month < prev_month:
                year += 1
            prev_month = month
            part = f"{year}年{part.strip()}"
        else:
            return []
        if not parse_time_range(part)[0]:
            return []
        out.append(part)
    return out


def expand_recurring_spans(text: str, spans: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """開催可能日を1日単位に展開。定期開催・既知の休館日/休講日も反映する。

    全N回は開始日から数えた総開催回数として扱い、過去分を数えた後に
    今日以降だけを返す。期間イベントは日ごとのVEVENTに分割する。
    """
    t = str(text or "")
    normalized = norm(t)
    if not spans:
        return []
    spans = [span for span in spans if valid_event_span(span)[0]]
    if not spans:
        return []
    weekdays = {"月": 0, "火": 1, "水": 2, "木": 3, "金": 4, "土": 5, "日": 6}
    excluded_weekdays: set[int] = set()
    # 「月曜日定休」「休館日は月曜日」「毎週月曜休館」など明記された休みだけ除外。
    for m in re.finditer(r"([月火水木金土日])曜(?:日)?(?:は|が|を)?(?:定休|休館|休業|休講|休み)", normalized):
        excluded_weekdays.add(weekdays[m.group(1)])
    for m in re.finditer(r"(?:定休日|休館日|休業日|休講日)\s*(?:は|：|:)?\s*([月火水木金土日])曜(?:日)?", normalized):
        excluded_weekdays.add(weekdays[m.group(1)])

    # 「休館日：2026年12月28日～2027年1月4日」など明示された日付休止期間。
    excluded_dates: set[date] = set()
    for line in re.split(r"[\n\r。;；]", t):
        marker = re.search(r"休館日|休業日|定休日|休講日|休暇期間|開催しない|開催なし|お休み|休み", line)
        if not marker:
            continue
        # 休みを示す語より後ろの日付だけを休止日として読む。
        # 「開催期間12/1～5、休館日12/3」の開催期間全体を誤って消さない。
        date_text = line[marker.end():].lstrip(" ：:はが")
        closed_spans = parse_date_spans(date_text)
        if not closed_spans:
            # 「2026年12月3日は休館日」のように日付が休み語の直前にある表記。
            before = line[:marker.start()]
            m_before = re.search(r"((?:20\d{2}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日?)\s*(?:は|が)?\s*$", before)
            if m_before:
                closed_spans = parse_date_spans(m_before.group(1))
        for a, b in closed_spans:
            if (b - a).days > 62:
                continue
            d = a
            while d <= b:
                excluded_dates.add(d)
                d += timedelta(days=1)

    start, end = spans[0]
    count_m = re.search(r"全\s*(\d+)\s*回", normalized)
    total_limit = int(count_m.group(1)) if count_m else None
    # 「休暇期間を除く」とだけ記載され、休暇の日付が公開されていない場合、
    # 全N回を開始日から機械的に数えると開催期間の後半を誤って消してしまう。
    # その場合は終了日まで曜日を展開し、公式に特定できた休止日だけ除外する。
    unspecified_breaks = bool(re.search(r"(?:夏季|冬季|春季)?休暇期間(?:中)?は除く|休業期間(?:中)?は除く", normalized))
    if unspecified_breaks:
        total_limit = None
    recurrence_dates: list[date] | None = None

    weekly = re.search(r"毎週\s*([月火水木金土日])曜", normalized)
    nth_monthly = re.search(r"(?:毎月\s*)?第([1-5])\s*([月火水木金土日])曜", normalized)
    if weekly:
        target = weekdays[weekly.group(1)]
        first = start + timedelta(days=(target - start.weekday()) % 7)
        recurrence_dates = []
        d = first
        while d <= end and (total_limit is None or len(recurrence_dates) < total_limit):
            if d.weekday() not in excluded_weekdays and d not in excluded_dates:
                recurrence_dates.append(d)
            d += timedelta(days=7)
    elif nth_monthly:
        nth, target = int(nth_monthly.group(1)), weekdays[nth_monthly.group(2)]
        recurrence_dates = []
        y, mo = start.year, start.month
        while date(y, mo, 1) <= end and (total_limit is None or len(recurrence_dates) < total_limit):
            first = date(y, mo, 1)
            d = first + timedelta(days=(target - first.weekday()) % 7 + 7 * (nth - 1))
            if d.month == mo and start <= d <= end and d.weekday() not in excluded_weekdays and d not in excluded_dates:
                recurrence_dates.append(d)
            mo += 1
            if mo == 13:
                y, mo = y + 1, 1

    if recurrence_dates is not None:
        return [(d, d) for d in recurrence_dates if d >= TODAY]

    # 単なる開始日～終了日の期間は、毎日開催と明記されていない限り
    # 期間イベント1件のまま保持する。休館日/休業日が明示された場合だけ
    # その日を除外するために日別化し、「毎日開催」等の明示がある場合も日別化する。
    explicitly_daily = bool(re.search(r"毎日|期間中(?:は)?(?:毎日)?開催|連日開催|連日実施", normalized))
    # 短い明示的な開催日範囲（例: 11/27～29、12/1から5日まで開催）は
    # 従来どおり日別レコードにする。長期間の「開催期間」だけが記載された
    # 案内は、日々の開催が確認できないため一つの期間イベントとして保持する。
    has_explicit_session_wording = bool(
        re.search(r"展示(?:会)?|公演|(?:イベント|講座|教室).{0,12}(?:開催|実施)|から.{0,12}まで開催", normalized)
    ) and not bool(re.search(r"開催期間", normalized))
    all_short_ranges = all((b - a).days <= 7 for a, b in spans)
    if (not explicitly_daily and not excluded_weekdays and not excluded_dates
            and not (all_short_ranges and has_explicit_session_wording)):
        return sorted(set((a, b) for a, b in spans if b >= TODAY), key=lambda x: x[0])
    expanded: list[tuple[date, date]] = []
    for a, b in spans:
        d = a
        while d <= b:
            if d >= TODAY and d.weekday() not in excluded_weekdays and d not in excluded_dates:
                expanded.append((d, d))
            d += timedelta(days=1)
    return sorted(set(expanded), key=lambda x: x[0])

def registered_venues_in_text(text: str) -> list[dict[str, Any]]:
    """Return unique registered facilities explicitly mentioned in a text block."""
    value = norm(text)
    found: dict[str, dict[str, Any]] = {}
    for alias in sorted(VENUES, key=len, reverse=True):
        if alias and alias in value:
            reg = dict(VENUES[alias])
            name = norm(reg.get("name", alias))
            if name:
                found.setdefault(name, reg)
    return _collapse_same_facility(list(found.values()))


def _collapse_same_facility(regs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同じ施設が別名で台帳に重複登録されている場合（手動台帳 + オープンデータ施設一覧など）を1件にまとめる。

    住所が同一、名称が包含関係、または座標がほぼ同一（約100m以内）なら同一施設。
    これをしないと、1会場のイベントが「複数会場」と誤判定されて地図ピン・住所が消える。
    """
    kept: list[dict[str, Any]] = []
    for reg in regs:
        name = norm(reg.get("name", ""))
        addr = _compact_address(reg.get("address", ""))
        lat, lon = reg.get("latitude"), reg.get("longitude")
        duplicate = False
        for other in kept:
            oname = norm(other.get("name", ""))
            oaddr = _compact_address(other.get("address", ""))
            olat, olon = other.get("latitude"), other.get("longitude")
            same_addr = bool(addr and oaddr and addr == oaddr)
            same_name = bool(name and oname and (name in oname or oname in name))
            near = None not in (lat, lon, olat, olon) and abs(lat - olat) < 0.001 and abs(lon - olon) < 0.001
            if same_addr or same_name or near:
                duplicate = True
                break
        if not duplicate:
            kept.append(reg)
    return kept


def detect_multi_venue_event(title: str, venue: str, address: str, description: str) -> tuple[bool, list[dict[str, Any]]]:
    """Detect events whose venue field describes multiple ward venues or ward-wide venues."""
    combined = " ".join((norm(title), norm(venue), norm(address), norm(description)))
    location_text = " ".join((norm(title), norm(venue), norm(address)))
    # 施設名を数えるのは「会場・住所欄」だけ。説明文の問合せ先・主催者・関連リンクに出る施設名
    # （例: 会場=グリーンパレス、問合せ=鹿骨健康サポートセンター）を会場として数えると、
    # 1会場のイベントが「複数会場」と誤判定され、地図ピンと住所が消える。
    registered = registered_venues_in_text(" ".join((venue, address)))
    venue_parts = [x for x in re.split(r"[、,，;/／]", norm(venue))
                   if norm(x) and len(norm(x)) <= 30 and not re.search(r"ください|ます|です|ので|ため|場合|にて|ご参加", norm(x))]
    if len(registered) >= 2 and address_key(address) and len(venue_parts) < 2:
        # 「タワーホール船堀3階 えどがわエコセンター多目的ルーム」のように、1つの会場名の中に別の施設名（主催団体・
        # 入居施設）が含まれる場合は、住所が一致する施設を会場とする。
        anchored = [r for r in registered if address_key(r.get("address", "")) == address_key(address)]
        if len(anchored) == 1:
            registered = anchored
    if len(registered) >= 2:
        return True, registered
    registered_any = registered or registered_venues_in_text(" ".join((venue, address, description)))
    ward_wide_markers = ("区内各館", "区内各図書館", "区立図書館", "各図書館", "区内各所",
                         "複数会場", "複数の会場", "各会場", "区内各施設", "区内各銭湯")
    if registered_any and any(x in location_text for x in ward_wide_markers):
        return True, registered_any
    # 会場欄が「、」区切りで複数ある場合は、説明文の「区内5会場」等も裏付けとして使う。
    # ただし住所が1つの登録施設と一致し、その施設内の部屋を並べただけ（「…4階集会室401、料理講習室」）なら1会場。
    key = address_key(address)
    same_building = bool(key) and len([r for r in registered_any if address_key(r.get("address", "")) == key]) == 1 \
        and len(registered) <= 1
    if registered_any and len(venue_parts) >= 2 and not same_building \
            and ("区内" in combined or re.search(r"\d+\s*会場", combined)):
        return True, registered_any
    # Known ward-wide public campaigns whose source text describes multiple activities.
    if ("障害者週間" in title and "図書館" in combined and
            any(x in combined for x in ("ライトアップ", "展示", "区内"))):
        return True, registered
    if ("スタンプラリー" in title and "図書館" in combined and
            re.search(r"\d+\s*館", combined) and re.search(r"\d+\s*店", combined)):
        return True, registered
    return False, registered


def make_event(title: str, span: tuple[date, date], venue: str, address: str, url: str,
               source: str, category: str = "地域イベント", default_venue: str | None = None,
               start_time: str | None = None, end_time: str | None = None,
               image_url: str | None = None, description: str = "", priority: int = 4,
               lat: float | None = None, lon: float | None = None,
               allow_multi_venue: bool = True) -> Event | None:
    if is_application_closed(title) or is_annual_overview_page(title, url) or is_non_event_page(title, description, url):
        return None
    if is_members_only_event(title, description, source):
        return None  # 会員・関係者向けの行事は区民向けカレンダーに載せない
    venue = clean_location_text(venue)
    # v3.2.36: 本文の行が会場欄に入り込んだもの（「本館3階 空の広場 ※カメラは各自ご持参ください。…」
    # 「マイクの有無 手話通訳 マグロ 12:00〜…」）は、施設の既定の会場名にする（場所IDが付かず、表示も崩れていた）。
    if default_venue and venue and (len(venue) > 40 or re.search(r"※|日時|\d{1,2}:\d{2}|マイク|手話通訳|ご持参|下段に", venue)):
        room = re.match(r"^(本館|別館|[^\s※]{1,12}?(?:\d+階|ホール|会議室|広場|ルーム))\s", venue)
        venue = f"{default_venue} {room.group(1)}" if room and default_venue not in room.group(1) else default_venue
    address = clean_location_text(address)
    description = clean_description_text(description)
    if outside_facility_mention(description) or outside_facility_mention(venue) or outside_facility_mention(address):
        return None
    multi_venue, matched_venues = detect_multi_venue_event(title, venue, address, description) if allow_multi_venue else (False, [])
    valid_span, _span_reason = valid_event_span(span)
    if not valid_span:
        return None
    if multi_venue:
        # A single pin would falsely imply that every activity occurs at one facility.
        # Retain the event, but intentionally omit LOCATION address and GEO coordinates.
        if matched_venues and any("江戸川区" not in norm(x.get("address", "")) for x in matched_venues):
            return None
        if len(matched_venues) >= 2 and len([x for x in re.split(r"[、,，;/／]", venue) if norm(x)]) >= 2:
            venue_display = venue          # 会場欄に複数の場所が並んでいる場合はそのまま表示
        elif len(matched_venues) >= 2:
            venue_display = "江戸川区内複数会場（詳細は説明参照）"   # 会場欄は1か所だけでも、区内各所で行う催し（障害者週間など）
        else:
            venue_display = "江戸川区内複数会場（詳細は説明参照）"
        if not any(x in " ".join((venue, address, description)) for x in ("江戸川区", "区内", "江戸川")):
            return None
        if url and urlparse(url).scheme.lower() not in ("http", "https"):
            return None
        return Event(title=clean_title(title), start_date=span[0].isoformat(), end_date=span[1].isoformat(),
                     venue=norm(venue_display), address="", url=url, category=category,
                     source=source, source_urls=[url] if url else [], start_time=start_time,
                     end_time=end_time, image_url=image_url, latitude=None, longitude=None,
                     coordinate_quality="multi_venue_no_single_point", priority=priority,
                     description=description, verified_location=True, multi_venue=True)
    ok, registry, _why = verify_edogawa_location(address, venue, default_venue=default_venue)
    if not ok:
        return None
    # 公開ソース由来のURLでも、出力するリンク・画像はHTTP(S)だけに制限する。
    if url and urlparse(url).scheme.lower() not in ("http", "https"):
        return None
    if image_url and is_site_chrome_image(image_url):
        image_url = None  # サイト共通のロゴ等はイベント画像として出力しない
    if image_url:
        image_parsed = urlparse(str(image_url).strip())
        if image_parsed.scheme.lower() not in ("http", "https") or not image_parsed.netloc:
            image_url = None
    if registry:
        venue = venue or registry.get("name", "")
        address = address or registry.get("address", "")
        if lat is None: lat = registry.get("latitude")
        if lon is None: lon = registry.get("longitude")
        quality = registry.get("coordinate_quality") if lat is not None and lon is not None else None
    else:
        quality = "csv_coordinates" if lat is not None and lon is not None else None
    # 座標がない会場は住所ジオコーディングで補完。解決できなければイベント自体を掲載しない。
    if lat is None or lon is None:
        lat, lon, geocode_provider = geocode_edogawa_location(address, venue)
        if lat is None or lon is None:
            return None
        quality = f"geocoded_{geocode_provider}"
    # 行政区内の住所でも、外れた座標・片側だけの座標は安全側に除外。
    if lat is None or lon is None or not _inside_edogawa_bounds(float(lat), float(lon)):
        return None
    return Event(title=clean_title(title), start_date=span[0].isoformat(), end_date=span[1].isoformat(),
                 venue=norm(venue), address=norm(address), url=url, category=category,
                 source=source, source_urls=[url] if url else [], start_time=start_time,
                 end_time=end_time, image_url=image_url, latitude=lat, longitude=lon,
                 coordinate_quality=quality, priority=priority, description=description,
                 verified_location=True)


def diagnose_rejection(title: str, span: tuple[date, date], venue: str, address: str, url: str,
                       description: str = "", default_venue: str | None = None, source: str = "") -> str:
    """make_event が None を返した理由を make_event と同じ判定順で分類する（集計専用・副作用なし）。"""
    if is_application_closed(title):
        return "application_closed"
    if is_annual_overview_page(title, url):
        return "annual_overview_page"
    if is_non_event_page(title, description, url):
        return "non_event_page"
    if is_members_only_event(title, description, source):
        return "members_only"
    v, a, d = clean_location_text(venue), clean_location_text(address), clean_description_text(description)
    if outside_facility_mention(d) or outside_facility_mention(v) or outside_facility_mention(a):
        return "outside_facility_mention"
    ok_span, span_reason = valid_event_span(span)
    if not ok_span:
        return span_reason  # past_event / date_too_far / abnormally_long_event / invalid_date_range
    multi, _matched = detect_multi_venue_event(title, v, a, d)
    if multi:
        return "multi_venue_rejected"
    ok_loc, _reg, why = verify_edogawa_location(a, v, default_venue=default_venue)
    if not ok_loc:
        return "location_unverified:" + str(why)[:40]
    if url and urlparse(url).scheme.lower() not in ("http", "https"):
        return "bad_url_scheme"
    return "geocode_failed_or_out_of_bounds"


def event_key(ev: Event) -> str:
    raw = "|".join((norm(ev.title).casefold(), ev.start_date, ev.end_date,
                    norm(ev.venue).casefold(), ev.start_time or "", ev.end_time or ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _title_fingerprint(value: str) -> str:
    t = norm(value).casefold()
    t = re.sub(r"[（(【\[]?(?:令和|平成|昭和)?[0-9０-９]{1,4}年[0-9０-９]{1,2}月[0-9０-９]{1,2}日?(?:[^）)】\]]*)[）)】\]]?", "", t)
    t = re.sub(r"[【】\[\]（）()「」『』・･,，。:：!！?？&＆\s　]+", "", t)
    t = re.sub(r"(?:を開催します|開催いたします|開催されます|開催のお知らせ|イベント情報|イベント|開催)", "", t)
    return t


def _source_rank(ev: Event) -> int:
    source = norm(ev.source + " " + ev.category)
    # AIで読んだ区の資料（SDGs一覧PDF等）はカテゴリが「区公式」でも区公式カレンダーより下位にする（v3.2.32）。
    # 同じ催しが区公式カレンダーにもあれば、区公式カレンダーの記録を残して空欄だけ補う。
    if "手入力" in ev.source:          # 人が確認して載せた催し（manual_events.json）は区公式と同じ扱い
        return 0
    if norm(ev.source).startswith(("AI資料", "AI告知文")):
        return 1 if "区公式" in source else 3
    if "江戸川区公式イベントカレンダー" in source or ("区公式" in source and "オープンデータ" not in source):
        return 0
    if "オープンデータ" in source or "OpenData" in source:
        return 1
    if "まいぷれ" in source or "地域" in source:
        return 2
    return 3


_CHROME_IMAGE_RE = re.compile(
    r"(?:/shared/(?:site_rn/)?images/|/site_rn/|/icon/|[/_-](?:logo|icon|btn|button|banner|dummy|noimage|"
    r"no_image|default|spacer|pixel|1x1|loading|spinner|placeholder|brand|(?:co_)?go_?top|page_?top|totop|bnr_?partner|teamicon|twitter|facebook|instagram|youtube|tweet|share|social|x_?icon|sdgs\d*|sns_\w+|qr\w*)(?:[._/-]|\d|$)"
    r"|/(?:tw|fb|x|line|ig|insta|sns)\.(?:gif|png|svg|jpe?g)(?:[?#]|$)"   # 鶴岡市の tw.gif 等のSNSアイコン（v3.2.28）
    r"|/img/bigbanner/)", re.I)                                              # アリオの一覧上部バナー（別イベントの告知画像）


def is_site_chrome_image(url: str | None) -> bool:
    """サイト共通のロゴ・アイコン・ボタン・SNSバナー等（イベント固有の画像ではないもの）。"""
    return bool(url) and bool(_CHROME_IMAGE_RE.search(str(url)))


def pick_detail_image(soup: BeautifulSoup, main: Any, page_url: str) -> str | None:
    """詳細ページからイベント固有の画像を選ぶ。

    優先順位: 本文中の画像（CMS添付 /images/<ページID>/ を最優先）→ 共通画像でない og:image → なし。
    og:image はサイト共通ロゴが入っているページが多い（江戸川区公式は logo.png）ため最後に回す。
    """
    candidates: list[tuple[int, int, str]] = []
    if "mypl.net" in urlparse(page_url).netloc.lower():      # まいぷれは og:image がイベント固有の画像
        og = soup.find("meta", property="og:image")
        if og and og.get("content") and not is_site_chrome_image(og["content"]):
            return urljoin(page_url, og["content"].strip())
    for img in main.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        if not src or str(src).startswith("data:"):
            continue
        url = urljoin(page_url, str(src).strip())
        if is_site_chrome_image(url) or not re.search(r"\.(?:jpe?g|png|webp|gif)(?:\?|#|$)|/image\.php\?", url, re.I):
            continue
        try:
            width, height = int(img.get("width") or 0), int(img.get("height") or 0)
        except ValueError:
            width = height = 0
        if (0 < width < 80) or (0 < height < 80):
            continue
        is_cms_attachment = bool(re.search(r"/images/\d+/", url))
        alt = norm(img.get("alt", ""))
        # 「みんなで筋トレロゴマーク」のようにイベント固有のロゴは採用する。CMS添付(/images/<ページID>/)以外だけ「ロゴ」を除外。
        if re.search(r"QR|バナー|アイコン|ボタン", alt, re.I) or (not is_cms_attachment and "ロゴ" in alt):
            continue
        candidates.append((0 if is_cms_attachment else 1, len(candidates), url))
    if candidates:
        return min(candidates)[2]
    og = soup.find("meta", property="og:image")
    if og and og.get("content"):
        url = urljoin(page_url, og["content"].strip())
        if not is_site_chrome_image(url):
            return url
    return None


def _is_generic_image(url: str | None) -> bool:
    return not url or is_site_chrome_image(url)


IMAGE_BACKFILL_MAX = 60  # 1回の実行で画像補完のために取得する詳細ページの上限


def fetch_image_for_page(url: str) -> str | None:
    """詳細ページを取得して、イベント固有の画像を1枚選ぶ。取得・解析に失敗したらNone。"""
    try:
        html, _meta = fetch_text(url, timeout=15)
        if not html:
            return None
        soup = BeautifulSoup(html, "html.parser")
        for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
            el.decompose()
        main = soup.find("main") or soup.find("article") or soup.body or soup
        return pick_detail_image(soup, main, url)
    except Exception:  # 画像は付加情報。失敗してもイベント自体は出力する
        return None


def backfill_images(events: list[Event], max_fetch: int = IMAGE_BACKFILL_MAX) -> dict[str, int]:
    """一覧・CSV・PDF等で画像を取れなかったイベントに、詳細ページからイベント固有の画像を補う。"""
    feeds = _feed_urls()
    titles_by_url: dict[str, set[str]] = {}
    for ev in events:
        titles_by_url.setdefault(ev.url, set()).add(_title_fingerprint(ev.title))
    urls: list[str] = []
    for ev in sorted(events, key=lambda e: (e.start_date, e.title)):
        if len(titles_by_url.get(ev.url, ())) > 1:
            continue   # 一覧・月間予定表のURL（BUSHBASH・スピアーズ等）。先頭の画像は別の催しのものなので補完しない
        if ev.image_url or not ev.url or urlparse(ev.url).scheme.lower() not in ("http", "https"):
            continue
        if urlparse(ev.url).path.lower().endswith((".pdf", ".csv", ".ics")) or normalize_event_url(ev.url) in feeds:
            continue
        if ev.url not in urls:
            urls.append(ev.url)
    urls = urls[:max_fetch]
    found: dict[str, str] = {}
    if urls:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for url, image in zip(urls, pool.map(fetch_image_for_page, urls)):
                if image:
                    found[url] = image
    filled = 0
    for ev in events:
        if not ev.image_url and ev.url in found:
            ev.image_url = found[ev.url]
            filled += 1
    return {"attempted": len(urls), "pages_with_image": len(found), "events_filled": filled}


def _is_city_official_url(value: str) -> bool:
    host = urlparse(value or "").netloc.lower()
    return host.endswith("city.edogawa.tokyo.jp")


def _official_url_basename(value: str) -> str:
    if not _is_city_official_url(value):
        return ""
    return urlparse(value).path.rstrip("/").rsplit("/", 1)[-1].casefold()


def _official_source(ev: Event) -> bool:
    label = norm(ev.source + " " + ev.category)
    return "区公式" in label and "オープンデータ" not in label


def _same_place(a: Event, b: Event) -> bool:
    """同じ場所か（住所・会場名・座標のいずれかで判定）。"""
    aa, ab = _compact_address(a.address), _compact_address(b.address)
    if aa and ab and (aa in ab or ab in aa or difflib.SequenceMatcher(None, aa, ab).ratio() >= 0.80):
        return True
    va, vb = norm(a.venue).casefold(), norm(b.venue).casefold()
    if va and vb and (difflib.SequenceMatcher(None, va, vb).ratio() >= 0.80
                      or (min(len(va), len(vb)) >= 4 and (va in vb or vb in va))):
        return True
    ra, rb = lookup_venue(a.venue), lookup_venue(b.venue)
    if ra and rb and ra.get("name") == rb.get("name"):
        return True
    if None not in (a.latitude, a.longitude, b.latitude, b.longitude):
        return haversine_km(a.latitude, a.longitude, b.latitude, b.longitude) <= 0.3
    return False


def official_covers(a: Event, b: Event) -> bool:
    """区公式の催しと、施設・商業施設等が同じ催しを短い名前で載せたものか（v3.2.28）。

    例: 区公式「江戸川区障害者週間イベント みんなで楽しむふれあいフェスタ2026inアリオ葛西」と
        アリオ葛西「ふれあいフェスタ」（同じ日・同じ場所、短い方の題名が長い方に含まれる）。
    区公式が片方にあるときだけ使う（区公式同士・民間同士の短い題名の一致では統合しない）。
    """
    if a.start_date != b.start_date or (_source_rank(a) == 0) == (_source_rank(b) == 0):
        return False
    if _source_rank(a) == 0 and _source_rank(b) == 0:
        return False
    if a.multi_venue or b.multi_venue:
        return False
    ta, tb = _title_fingerprint(a.title), _title_fingerprint(b.title)
    if not ta or not tb:
        return False
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(shorter) < 5 or shorter not in longer:
        # 「第2回江戸川区文化芸術祭 音楽祭」と「第47回 江戸川区音楽祭」: 回数・年・区名を外した核（音楽祭）で比べる。
        ca, cb = _core_title(a.title), _core_title(b.title)
        cs, cl = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
        # 「…ふれあいフェスタ2026」と「…みんなで楽しむふれあいフェスタ2026inアリオ葛西」、
        # 「新川さくら館 いきいきひろば健康講座」と「100歳になってもしっかり歩く『いきいきひろば健康講座』」のように
        # 片方に修飾語が入る場合は、共通部分が6文字以上かつ短い方の半分以上なら同じ催しとみなす（同日・同じ場所が条件）。
        common = difflib.SequenceMatcher(None, ta, tb, autojunk=False).find_longest_match(0, len(ta), 0, len(tb)).size
        if not ((len(cs) >= 3 and cs in cl) or (common >= 6 and common >= 0.5 * len(shorter))):
            return False
    if a.start_time and b.start_time and a.start_time != b.start_time:
        return False
    return _same_place(a, b)


def _core_title(title: str) -> str:
    t = _title_fingerprint(title)
    t = re.sub(r"第\d+回|20\d{2}年?(?:度)?|令和\d+年度?|江戸川区|えどがわ|江戸川", "", t)
    return t


def _facility_matches(a: Event, b: Event) -> bool:
    """v3.2.39: 施設サイトの催しと別の出どころの同じ催し（「桂小右治の会」と「第15回 桂小右治勉強会」）。
    同じ日・同じ開始時刻（両方あり）・同じ場所で、題名の核の共通部分が4文字以上かつ短い方の半分以上。"""
    if not (a.source in FACILITY_SOURCE_NAMES or b.source in FACILITY_SOURCE_NAMES):
        return False
    if a.multi_venue or b.multi_venue:
        return False
    fac, other = (a, b) if a.source in FACILITY_SOURCE_NAMES else (b, a)
    inside_period = (other.start_date < other.end_date and fac.start_date == fac.end_date
                     and other.start_date <= fac.start_date <= other.end_date and not other.start_time)
    if not inside_period and (a.start_date != b.start_date or not (a.start_time and b.start_time)
                              or a.start_time != b.start_time):
        return False
    ca, cb = _core_title(a.title), _core_title(b.title)
    if not ca or not cb:
        return False
    common = difflib.SequenceMatcher(None, ca, cb, autojunk=False).find_longest_match(0, len(ca), 0, len(cb)).size
    short, long_ = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    similar = (len(short) >= 3 and short in long_) or (common >= 4 and common >= 0.5 * len(short))
    return similar and _same_place(a, b)


def _events_are_same(a: Event, b: Event) -> bool:
    if official_covers(a, b) or _facility_matches(a, b):
        return True
    # v3.2.36: 同じ会期・同じ時刻・同じ場所で、題名の片方がもう片方を含む（関口美術館の公式サイトと artscape の
    # 「印象派の夜明け前 バルビゾン派」「…バルビゾン派 Barbizon」）。出どころ・優先度に関係なく1件にする。
    if (a.start_date, a.end_date, a.start_time) == (b.start_date, b.end_date, b.start_time) \
            and not a.multi_venue and not b.multi_venue:
        fa, fb = _title_fingerprint(a.title), _title_fingerprint(b.title)
        short, long_ = (fa, fb) if len(fa) <= len(fb) else (fb, fa)
        if len(short) >= 6 and short in long_ and _same_place(a, b):
            return True
    # 同一の正規化イベントURLかつ同じ開催日なら情報源横断で統合。
    # 同日複数回開催で双方の時刻が異なる場合は別イベントとして保持する。
    urls_a, urls_b = event_url_set(a), event_url_set(b)
    shared = urls_a.intersection(urls_b)
    # PDF・CSV等の1つの資料に多くの催しが載る場合、URLが同じでも別の催し（v3.2.32: SDGs一覧PDFの3件が
    # 「ボランティアフェスティバル」に吸収されていた）。資料URLだけが共通なら、題名の一致も条件にする。
    if shared and all(re.search(r"\.(?:pdf|csv|xlsx?|ics)(?:$|[?#])", u, re.I) for u in shared):
        fa, fb = _title_fingerprint(a.title), _title_fingerprint(b.title)
        if not (fa and fb and (fa == fb or difflib.SequenceMatcher(None, fa, fb).ratio() >= 0.78)):
            shared = set()
    if shared and a.start_date == b.start_date:
        if a.start_time and b.start_time and a.start_time != b.start_time:
            return False
        # 同一URL・同日・同開始時刻で終了時刻だけ違う場合は情報源間の表記差として同一視する。
        # （別イベント扱いにすると同じUIDのVEVENTが2件できる。）開始時刻が未確定のときだけ終了時刻差を別扱い。
        if not (a.start_time and b.start_time) and a.end_time and b.end_time and a.end_time != b.end_time:
            return False
        # 同一情報源が1つのURL（月間予定表など）に複数イベントを載せる場合、タイトルが違えば別イベント。
        if a.source == b.source:
            fa, fb = _title_fingerprint(a.title), _title_fingerprint(b.title)
            if fa and fb and fa != fb and difflib.SequenceMatcher(None, fa, fb).ratio() < 0.78:
                return False
        return True
    if a.start_date != b.start_date:
        return False
    # 区公式URLのフルパス/ショートパス差を吸収。末尾ファイル名だけで確定せず、
    # 同日・タイトル一致も必須にして別ページの誤統合を防ぐ。
    official_names_a = {_official_url_basename(x) for x in (a.source_urls + ([a.url] if a.url else []))}
    official_names_b = {_official_url_basename(x) for x in (b.source_urls + ([b.url] if b.url else []))}
    official_names_a.discard(""); official_names_b.discard("")
    ta, tb = _title_fingerprint(a.title), _title_fingerprint(b.title)
    title_ratio = difflib.SequenceMatcher(None, ta, tb).ratio() if ta and tb else 0.0
    same_official_file = bool(official_names_a.intersection(official_names_b))
    if same_official_file and title_ratio >= 0.78:
        if a.start_time and b.start_time and a.start_time != b.start_time:
            return False
        if a.end_time and b.end_time and a.end_time != b.end_time:
            return False
        return True
    # 区公式ページ同士で同日・同タイトル、住所が軽微な表記差だけの場合も統合。
    # 会場名が明確に異なるケースは除外する。
    if _official_source(a) and _official_source(b) and title_ratio >= 0.94:
        va, vb = norm(a.venue).casefold(), norm(b.venue).casefold()
        if va and vb and va != vb and difflib.SequenceMatcher(None, va, vb).ratio() < 0.90:
            return False
        aa, ab = _compact_address(a.address), _compact_address(b.address)
        if aa and ab and difflib.SequenceMatcher(None, aa, ab).ratio() >= 0.90:
            if a.start_time and b.start_time and a.start_time != b.start_time:
                return False
            if a.end_time and b.end_time and a.end_time != b.end_time:
                return False
            return True
    # 同日・同一タイトルの施設横断重複を統合する。
    # 区公式と区内施設等で会場表記が異なる場合でも、タイトルが完全一致し、
    # 両方に明示された開催時刻が食い違わなければ同一イベント候補とする。
    # 時刻が双方にある場合の不一致は、同日複数回開催の可能性があるため別扱い。
    if ta and ta == tb:
        if a.start_time and b.start_time and a.start_time != b.start_time:
            return False
        if a.end_time and b.end_time and a.end_time != b.end_time:
            return False
        if _source_rank(a) != _source_rank(b):
            return True
    # 公式側が短い名称、まいぷれ側が副題（例:「＆ミニミニ動物園」）付きの名称でも、
    # 同日・同時刻・同会場/住所であれば同一イベントとして扱う。短いタイトルは
    # 10文字以上かつ長い側の70%以上を占める場合に限定し、類似イベントの誤統合を抑える。
    if ta and tb and min(len(ta), len(tb)) >= 10:
        shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if longer.startswith(shorter) or shorter in longer:
            if len(shorter) / len(longer) >= 0.65:
                if a.start_time and b.start_time and a.start_time != b.start_time:
                    return False
                if a.end_time and b.end_time and a.end_time != b.end_time:
                    return False
                aa, ab = _compact_address(a.address), _compact_address(b.address)
                va, vb = norm(a.venue).casefold(), norm(b.venue).casefold()
                same_place = (aa and ab and difflib.SequenceMatcher(None, aa, ab).ratio() >= 0.80) or (va and vb and difflib.SequenceMatcher(None, va, vb).ratio() >= 0.80)
                if same_place:
                    return True
    if _compact_address(a.address) and _compact_address(b.address):
        if _compact_address(a.address) != _compact_address(b.address):
            return False
    elif norm(a.venue).casefold() != norm(b.venue).casefold():
        return False
    if a.start_time and b.start_time and a.start_time != b.start_time:
        return False
    ta, tb = _title_fingerprint(a.title), _title_fingerprint(b.title)
    if not ta or not tb:
        return False
    return ta == tb or difflib.SequenceMatcher(None, ta, tb).ratio() >= 0.88


# 連続イベント(時刻あり)の扱い:
#  * この日数以内: 1日1レコードに分割（休館日を除き、最終日の早じまい等を反映）
#  * これを超える長期展示: 時刻付きの1本にせず終日の期間イベントにし、開館時間は説明に記載
MULTIDAY_SPLIT_MAX_DAYS = 31
_WEEKDAYS = "月火水木金土日"
# 「祝日の場合は開館」判定用（2026〜2027年のみ。範囲外は祝日扱いしない）
JP_HOLIDAYS = {date(*x) for x in (
    (2026, 1, 1), (2026, 1, 12), (2026, 2, 11), (2026, 2, 23), (2026, 3, 20), (2026, 4, 29), (2026, 5, 3),
    (2026, 5, 4), (2026, 5, 5), (2026, 5, 6), (2026, 7, 20), (2026, 8, 11), (2026, 9, 21), (2026, 9, 22),
    (2026, 9, 23), (2026, 10, 12), (2026, 11, 3), (2026, 11, 23),
    (2027, 1, 1), (2027, 1, 11), (2027, 2, 11), (2027, 2, 23), (2027, 3, 21), (2027, 3, 22), (2027, 4, 29),
    (2027, 5, 3), (2027, 5, 4), (2027, 5, 5), (2027, 7, 19), (2027, 8, 11), (2027, 9, 20), (2027, 9, 23),
    (2027, 10, 11), (2027, 11, 3), (2027, 11, 23))}


def _md_to_date(month: int, day: int, anchor: date) -> date | None:
    try:
        cand = date(anchor.year, month, day)
        if cand < anchor - timedelta(days=200):
            cand = date(anchor.year + 1, month, day)
        return cand
    except ValueError:
        return None


def closure_rules(text: str, anchor: date) -> tuple[set[int], set[date], bool]:
    """本文から休館曜日・休館日・「祝日は開館」を抽出する。 -> (曜日番号, 休館日, 祝日開館)"""
    t = norm(text)
    weekdays: set[int] = set()
    dates: set[date] = set()
    holiday_open = False
    for m in re.finditer(r"([月火水木金土日])曜日?\s*(?:は)?\s*(?:休館|休園|休み|定休)", t):
        weekdays.add(_WEEKDAYS.index(m.group(1)))
    for m in re.finditer(r"(?:休館日|休園日|定休日|休場日|休館)[::\s]*([^\n]{0,60})", t):
        seg = m.group(1)
        # 日付に添えた曜日「12月29日(火曜日)」を毎週の休館曜日と取り違えない
        seg_weekly = re.sub(r"\d{1,2}月\d{1,2}日", "", re.sub(r"\([^)]*\)", "", seg))
        for w in re.findall(r"([月火水木金土日])曜", seg_weekly):
            weekdays.add(_WEEKDAYS.index(w))
        for r in re.finditer(r"(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?\s*(?:~|〜|から|-)\s*(?:(\d{1,2})月)?(\d{1,2})日", seg):
            a = _md_to_date(int(r.group(1)), int(r.group(2)), anchor)
            b = _md_to_date(int(r.group(3) or r.group(1)), int(r.group(4)), anchor)
            if a and b and a <= b and (b - a).days <= 31:
                dates.update(a + timedelta(days=i) for i in range((b - a).days + 1))
        for r in re.finditer(r"(\d{1,2})月(\d{1,2})日", seg):
            one = _md_to_date(int(r.group(1)), int(r.group(2)), anchor)
            if one:
                dates.add(one)
        if "祝" in seg and ("開館" in seg or "開園" in seg or "開場" in seg):
            holiday_open = True
    return weekdays, dates, holiday_open


def _hhmm(h: str, m: str | None) -> str | None:
    h_i, m_i = int(h), int(m or 0)
    return f"{h_i:02d}:{m_i:02d}" if 0 <= h_i <= 24 and 0 <= m_i < 60 else None


def day_time_overrides(text: str, first: date, last: date) -> dict[date, tuple[str | None, str | None]]:
    """「最終日は17時まで」「13日は16時まで」「初日は13時から」等の日別の例外 -> {日: (開始, 終了)}（Noneは変更なし）。"""
    t = norm(text)
    out: dict[date, tuple[str | None, str | None]] = {}
    m = re.search(r"最終日(?:は|の)?\s*(?:午後)?(\d{1,2})時(?:(\d{1,2})分)?\s*(?:まで|閉場|閉会|閉館|終了)", t)
    if m and _hhmm(m.group(1), m.group(2)):
        out[last] = (None, _hhmm(m.group(1), m.group(2)))
    m = re.search(r"初日(?:は|の)?\s*(?:午後)?(\d{1,2})時(?:(\d{1,2})分)?\s*(?:から|開始|開場|開館)", t)
    if m and _hhmm(m.group(1), m.group(2)):
        out[first] = (_hhmm(m.group(1), m.group(2)), None)
    for r in re.finditer(r"(\d{1,2})日[(（]?[日月火水木金土]?[)）]?\s*(?:は|のみ)\s*(?:午後)?(\d{1,2})時(?:(\d{1,2})分)?\s*(?:まで|閉場|閉会|閉館|終了)", t):
        hh = _hhmm(r.group(2), r.group(3))
        for n in range((last - first).days + 1):
            day = first + timedelta(days=n)
            if hh and day.day == int(r.group(1)):
                out[day] = (None, hh)
    return out


def split_multiday_timed(events: list[Event]) -> list[Event]:
    """時刻付きの連続イベントを、日ごとの時刻・休館日に合わせて整える。"""
    import dataclasses
    result: list[Event] = []
    for ev in events:
        sd, ed = date.fromisoformat(ev.start_date), date.fromisoformat(ev.end_date)
        if not (ev.start_time and ev.end_time):
            result.append(ev)
            continue
        overrides = day_time_overrides(ev.description, sd, ed)
        if sd == ed:  # 単日: 「13日は16時まで」等の例外だけ反映
            st, et = overrides.get(sd, (None, None))
            if et and et > ev.start_time:
                ev = dataclasses.replace(ev, end_time=et)
            result.append(ev)
            continue
        weekdays, closed_dates, holiday_open = closure_rules(ev.description, sd)
        days = (ed - sd).days + 1
        if days > MULTIDAY_SPLIT_MAX_DAYS:
            note = f"【開催時間】{ev.start_time}〜{ev.end_time}（期間中の毎日）"
            if weekdays:
                note += f" 休館: 毎週{''.join(_WEEKDAYS[i] for i in sorted(weekdays))}曜日"
            result.append(dataclasses.replace(ev, start_time=None, end_time=None, description=note + "\n" + ev.description))
            continue
        for n in range(days):
            day = sd + timedelta(days=n)
            if day < TODAY:
                continue
            if day in closed_dates or (day.weekday() in weekdays and not (holiday_open and day in JP_HOLIDAYS)):
                continue
            st, et = overrides.get(day, (None, None))
            st, et = st or ev.start_time, et or ev.end_time
            if et <= st:
                st, et = ev.start_time, ev.end_time
            result.append(dataclasses.replace(ev, start_date=day.isoformat(), end_date=day.isoformat(),
                                              start_time=st, end_time=et))
    return result


def merge_events(events: Iterable[Event]) -> list[Event]:
    """URL・開催日単位で統合。公式HTMLの開催情報とCSV個別画像を優先して良いとこ取り。"""
    merged: list[Event] = []
    for ev in sorted(events, key=lambda e: (_source_rank(e), e.priority, e.start_date, e.title)):
        ev.venue = clean_location_text(ev.venue)
        ev.address = clean_location_text(ev.address)
        ev.description = clean_description_text(ev.description)
        if is_application_closed(ev.title) or is_annual_overview_page(ev.title, ev.url):
            continue
        match = next((old for old in merged if _events_are_same(old, ev)), None)
        if match is None:
            merged.append(ev)
            continue
        match.source_urls = sorted(set(match.source_urls + ev.source_urls + ([match.url] if match.url else []) + ([ev.url] if ev.url else [])))
        # HTML公式を優先して日時・会場・本文を採用。公式HTMLがなければ既存の高品質情報を維持。
        if _source_rank(ev) < _source_rank(match):
            match.title = ev.title or match.title
            match.category = ev.category or match.category
            match.source = ev.source or match.source
            match.url = ev.url or match.url
            match.venue = ev.venue or match.venue
            match.address = ev.address or match.address
            match.start_time = ev.start_time or match.start_time
            match.end_time = ev.end_time or match.end_time
            match.description = ev.description or match.description
            if ev.latitude is not None and ev.longitude is not None:
                match.latitude, match.longitude = ev.latitude, ev.longitude
                match.coordinate_quality = ev.coordinate_quality
            match.priority = min(match.priority, ev.priority)
        else:
            # 会期（複数日・終日）の記録に、1日分の記録の時刻を入れない（v3.2.39: 施設サイトの日別記録）
            period_keeper = match.start_date != match.end_date and ev.start_date == ev.end_date
            if not match.start_time and ev.start_time and not period_keeper: match.start_time = ev.start_time
            if not match.end_time and ev.end_time and not period_keeper: match.end_time = ev.end_time
            if not match.venue and ev.venue: match.venue = ev.venue
            if not match.address and ev.address: match.address = ev.address
            if not match.description and ev.description: match.description = ev.description
            if (match.latitude is None or match.longitude is None) and ev.latitude is not None and ev.longitude is not None:
                match.latitude, match.longitude = ev.latitude, ev.longitude
                match.coordinate_quality = ev.coordinate_quality
            match.priority = min(match.priority, ev.priority)
        # If any source establishes that the event spans multiple venues, never
        # let a single-venue duplicate reintroduce a misleading map pin.
        if match.multi_venue or ev.multi_venue:
            match.multi_venue = True
            match.latitude = None
            match.longitude = None
            match.coordinate_quality = "multi_venue_no_single_point"
            match.address = ""
            if "複数会場" not in match.venue and "複数会場" not in ev.venue:
                match.venue = "江戸川区内複数会場（詳細は説明参照）"
            elif "複数会場" in ev.venue:
                match.venue = ev.venue
            if ev.description and ev.description not in match.description:
                match.description = (match.description + "\n" + ev.description).strip()[:4000]
        # 個別チラシ画像を優先し、logo.png等の汎用画像は個別画像で置換。
        if not _is_generic_image(ev.image_url) and _is_generic_image(match.image_url):
            match.image_url = ev.image_url
        elif not match.image_url and ev.image_url:
            match.image_url = ev.image_url
        # 期間表記が異なる場合は開催日の独立性を守り、終了日をむやみに拡張しない。
        # v3.2.2以降は原則1日単位VEVENTなので、同日統合後も開催日を維持。
    return sorted(merged, key=lambda e: (e.start_date, e.start_time or "99:99", e.priority, e.title))


def _parse_csv_reader(raw: str):
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")), dialect=dialect)
    return reader, (reader.fieldnames or [])


def _map_csv_columns(headers: list[str]) -> dict[str, str | None]:
    normalized = {norm(h).casefold(): h for h in headers}
    mapped: dict[str, str | None] = {}
    for field_name, aliases in CSV_ALIASES.items():
        match = next((normalized[norm(a).casefold()] for a in aliases
                      if norm(a).casefold() in normalized), None)
        if not match:
            for h in headers:
                hn = norm(h).casefold()
                # 列名の一部一致は誤割当てを生みやすい列では禁止し、固有名を優先する。
                if field_name == "address" and ("コード" in hn or "町字id" in hn):
                    continue
                if field_name == "url" and ("画像" in hn or "予約" in hn):
                    continue
                if field_name == "image" and "ホームページ" in hn:
                    continue
                if any(norm(a).casefold() in hn for a in aliases if len(a) >= 3):
                    match = h
                    break
        mapped[field_name] = match
    # よくあるCMSの英語camelCase/列名の揺れを補完。内容値は推測せずヘッダー名だけで判定。
    if not mapped.get("title"):
        mapped["title"] = next((h for h in headers if "event" in norm(h).casefold()
                                and any(x in norm(h).casefold() for x in ("title", "name"))), None)
    if not mapped.get("start"):
        mapped["start"] = next((h for h in headers if ("start" in norm(h).casefold() and "date" in norm(h).casefold())
                                or norm(h).casefold() in ("eventdate", "event_date")), None)
    if not mapped.get("end"):
        mapped["end"] = next((h for h in headers if "end" in norm(h).casefold() and "date" in norm(h).casefold()), None)
    if not mapped.get("venue"):
        mapped["venue"] = next((h for h in headers if any(x in norm(h).casefold() for x in ("venue", "place", "facility"))), None)
    return mapped


def _csv_date_span(start_raw: str, end_raw: str) -> tuple[date, date] | None:
    starts = parse_date_spans(start_raw, include_past=True) if start_raw else []
    ends = parse_date_spans(end_raw, include_past=True) if end_raw else []
    if starts:
        start_date = starts[0][0]
        end_date = ends[-1][1] if ends else starts[-1][1]
        if end_date < start_date:
            return None
        if end_date <= TODAY + timedelta(days=550):
            return start_date, end_date
    combined = parse_date_spans(" ".join(x for x in (start_raw, end_raw) if x), include_past=True)
    return combined[0] if combined else None


def parse_csv_source(url: str, name: str, priority: int = 1,
                     suppress_urls: set[str] | None = None) -> tuple[list[Event], dict[str, Any]]:
    raw, meta = fetch_text(url, timeout=30)
    status = {"name": name, **meta, "status": "failed", "candidate_rows": 0,
              "accepted": 0, "detail_lookups": 0, "rejected": {}, "headers": []}
    if raw is None:
        status["error"] = meta.get("error") or "download_failed"
        return [], status
    reader, headers = _parse_csv_reader(raw)
    status["headers"] = headers
    mapped = _map_csv_columns(headers)
    status["mapped_columns"] = mapped
    if not mapped.get("title") or not (mapped.get("start") or mapped.get("end")):
        status["status"] = "schema_unrecognized"
        status["error"] = "イベント名または開催日列を特定できません。既存データは上書きしません。"
        return [], status

    events: list[Event] = []
    detail_cache: dict[str, dict[str, Any]] = {}
    suppress = {normalize_event_url(x) for x in (suppress_urls or set())}
    suppress.discard("")
    status["suppressed_official_html_rows"] = 0
    for row in reader:
        status["candidate_rows"] += 1
        def get(k: str) -> str:
            col = mapped.get(k)
            return norm(row.get(col, "")) if col else ""

        title, venue, address = get("title"), get("venue"), get("address")
        start_raw, end_raw = get("start"), get("end")
        span = _csv_date_span(start_raw, end_raw)
        if not title or not span:
            status["rejected"]["no_title_or_date"] = status["rejected"].get("no_title_or_date", 0) + 1
            samples = status.setdefault("row_samples", {}).setdefault("no_title_or_date", [])
            if len(samples) < 3:  # 列対応の不具合調査用: 実際に読めた値を残す
                samples.append({"title": title[:30], "start_raw": start_raw[:40], "end_raw": end_raw[:40],
                                "title_col": mapped.get("title"), "start_col": mapped.get("start")})
            continue

        municipality = get("city")
        municipality_code = re.sub(r"\D", "", get("city_code"))
        prefecture = get("pref")
        if municipality and "江戸川区" not in municipality:
            status["rejected"]["municipality_not_edogawa"] = status["rejected"].get("municipality_not_edogawa", 0) + 1
            continue
        if municipality_code and municipality_code != "131237":
            status["rejected"]["municipality_code_not_edogawa"] = status["rejected"].get("municipality_code_not_edogawa", 0) + 1
            continue
        if prefecture and "東京都" not in prefecture:
            status["rejected"]["prefecture_not_tokyo"] = status["rejected"].get("prefecture_not_tokyo", 0) + 1
            continue
        if (municipality and "江戸川区" in municipality or municipality_code == "131237") and address and "江戸川区" not in address:
            address = "東京都江戸川区" + address

        url_v = get("url") or url
        if normalize_event_url(url_v) in suppress:
            status["suppressed_official_html_rows"] += 1
            status["rejected"]["official_html_has_same_detail_url"] = status["rejected"].get("official_html_has_same_detail_url", 0) + 1
            continue
        image = get("image") or None
        description = get("description")
        # 詳細URLがある場合は、会場情報の有無にかかわらず取得する。
        # CSVの期間値が募集期間・掲載期間だったり、実際の開催日が本文に
        # 個別記載されていたりするため、詳細HTMLの日付・時刻を優先する。
        if url_v != url and url_v.startswith(("https://", "http://")) and url_v not in detail_cache and status["detail_lookups"] < 1000:
            dhtml, dmeta = fetch_text(url_v, timeout=12)
            status["detail_lookups"] += 1
            if dhtml:
                detail_cache[url_v] = extract_detail(dhtml, url_v)
            else:
                detail_cache[url_v] = {"error": dmeta.get("error")}
        detail = detail_cache.get(url_v, {})
        if detail:
            venue = venue or detail.get("venue", "")
            address = address or detail.get("address", "")
            image = image or detail.get("image_url")
            description = " ".join(x for x in (description, detail.get("text", "")[:2000]) if x)
            if detail.get("title") and not is_non_event_page(detail.get("title", ""), url=url_v):
                title = detail["title"]
            if detail.get("spans"):
                span = detail["spans"][0] if len(detail["spans"]) == 1 else span
        # CSV座標は緯度経度の両方が存在し、住所が区内と確認できるときだけ採用。
        try:
            lat = float(get("lat")) if get("lat") else None
            lon = float(get("lon")) if get("lon") else None
        except ValueError:
            lat = lon = None
        external_name = outside_facility_mention(" ".join((title, venue, address, description)))
        if external_name:
            key = "outside_facility_mention:" + external_name
            status["rejected"][key] = status["rejected"].get(key, 0) + 1
            continue
        if is_non_event_page(title, description, url_v):
            status["rejected"]["non_event_page"] = status["rejected"].get("non_event_page", 0) + 1
            continue
        time_s, time_e = get("start_time") or None, get("end_time") or None
        if not (time_s and time_e):
            time_s, time_e = parse_time_range(start_raw + " " + end_raw)
        csv_schedule_text = " ".join((description, start_raw, end_raw))
        # 詳細HTMLに開催日が明記されている場合はCSVの期間値より優先する。
        # 複数の個別日程はそれぞれ独立したVEVENTとして扱い、日ごとの時刻も保持。
        detail_sessions = detail.get("sessions", []) if detail else []
        detail_spans = detail.get("spans", []) if detail else []
        # 落語会・寄席は複数日開催に見えても、CSVの開始日～終了日が公演日程とは限らない。
        # 詳細ページから実際の開催日が取れなかった期間行は、連続帯として誤登録せず保留する。
        if (span[0] != span[1] and re.search(r"落語会|寄席", title)
                and not detail_sessions and not detail_spans):
            status["rejected"]["multi_day_performance_without_explicit_sessions"] = status["rejected"].get("multi_day_performance_without_explicit_sessions", 0) + 1
            continue
        if detail_sessions:
            expanded_spans = [item["span"] for item in detail_sessions]
        elif detail_spans:
            expanded_spans = expand_recurring_spans(detail.get("text", ""), detail_spans)
            if detail.get("start_time"):
                time_s = detail.get("start_time")
            if detail.get("end_time"):
                time_e = detail.get("end_time")
        # 詳細ページがないCSV行は、明示された定期規則だけを日別展開する。
        # 単なる開始日・終了日は募集/掲載期間の可能性があるため日別に水増ししない。
        elif re.search(r"毎週\s*[月火水木金土日]曜|(?:毎月\s*)?第[1-5]\s*[月火水木金土日]曜", norm(csv_schedule_text)):
            expanded_spans = expand_recurring_spans(csv_schedule_text, [span])
        else:
            # 期間の途中から取得した場合は、過去分を切り落として残日程を示す。
            # ただし、期間を日別イベントへ機械展開することはしない。
            if span[1] < TODAY:
                expanded_spans = []
                _record_rejection(status, "past_event", title)
            else:
                expanded_spans = [(max(span[0], TODAY), span[1])]
        for event_span in expanded_spans:
            session = next((item for item in detail_sessions if item["span"] == event_span), None)
            event_time_s = session.get("start_time") if session else time_s
            event_time_e = session.get("end_time") if session else time_e
            ev = make_event(title, event_span, venue, address, url_v, name,
                            category="区公式オープンデータ", default_venue=None,
                            start_time=event_time_s, end_time=event_time_e, image_url=image,
                            description=description, priority=(9 if len(expanded_spans) > 1 or span[0] != span[1] else priority), lat=lat, lon=lon)
            if ev:
                events.append(ev)
                status["accepted"] += 1
            else:
                _record_rejection(status, diagnose_rejection(title, event_span, venue, address, url_v, description), title)
    status["status"] = "ok" if events else "zero_valid_rows"
    return events, status


def parse_venue_catalog(url: str, name: str) -> dict[str, Any]:
    """東京都OpenDataの会場/公共施設CSVを会場辞書へ反映する。区内住所を確認できる行だけ採用。"""
    raw, meta = fetch_text(url, timeout=30)
    status = {"name": name, **meta, "status": "failed", "candidate_rows": 0,
              "accepted": 0, "headers": [], "rejected": {}}
    if raw is None:
        status["error"] = meta.get("error") or "download_failed"
        return status
    reader, headers = _parse_csv_reader(raw)
    status["headers"] = headers
    # 施設データセットごとの名称・住所・座標名の揺れに対応
    normalized = {norm(h).casefold(): h for h in headers}
    def find_col(candidates: tuple[str, ...]) -> str | None:
        for a in candidates:
            if norm(a).casefold() in normalized:
                return normalized[norm(a).casefold()]
        for h in headers:
            hn = norm(h).casefold()
            if any(norm(a).casefold() in hn for a in candidates if len(a) >= 4):
                return h
        return None
    c_name = find_col(("施設名", "施設名称", "場所名称", "会場名", "会場名称", "イベント会場名",
                       "図書館名", "公園名", "学校名", "施設の名称", "名称", "name"))
    c_addr = find_col(("所在地_連結表記", "所在地", "住所", "施設所在地", "会場住所", "所在地住所", "住所（所在地）", "address"))
    if c_addr and ("コード" in norm(c_addr) or "町字id" in norm(c_addr)):
        c_addr = next((h for h in headers if ("連結表記" in norm(h) or norm(h) in ("所在地", "住所"))), None)
    c_city = find_col(("市区町村名", "市町村名", "自治体名", "city_name", "city"))
    c_code = find_col(("市区町村コード", "全国地方公共団体コード", "localgov_code", "city_code"))
    c_lat = find_col(("緯度", "latitude", "lat", "緯度（世界測地系）", "緯度(WGS84)"))
    c_lon = find_col(("経度", "longitude", "lon", "lng", "経度（世界測地系）", "経度(WGS84)"))
    if not c_addr:
        c_addr = next((h for h in headers if "住所" in norm(h) or "所在地" in norm(h)), None)
    if not c_lat:
        c_lat = next((h for h in headers if "緯度" in norm(h) or "latitude" in norm(h).casefold()), None)
    if not c_lon:
        c_lon = next((h for h in headers if "経度" in norm(h) or "longitude" in norm(h).casefold()), None)
    status["mapped_columns"] = {"name": c_name, "address": c_addr, "city": c_city,
                                "city_code": c_code, "lat": c_lat, "lon": c_lon}
    if not c_name or not c_addr:
        status["status"] = "schema_unrecognized"
        return status
    for row in reader:
        status["candidate_rows"] += 1
        name_value = norm(row.get(c_name, ""))
        address = norm(row.get(c_addr, ""))
        city = norm(row.get(c_city, "")) if c_city else ""
        code = re.sub(r"\D", "", norm(row.get(c_code, ""))) if c_code else ""
        if city and "江戸川区" not in city:
            status["rejected"]["municipality_not_edogawa"] = status["rejected"].get("municipality_not_edogawa", 0) + 1
            continue
        if code and code != "131237":
            status["rejected"]["municipality_code_not_edogawa"] = status["rejected"].get("municipality_code_not_edogawa", 0) + 1
            continue
        if "江戸川区" not in address and (city or code == "131237" or not city and not code):
            # この2つのCSVは江戸川区単位の公式データセット。自治体列が省略された行のみ区名を補う。
            address = "東京都江戸川区" + address
        if not name_value or "江戸川区" not in address or contains_outside_region(address):
            status["rejected"]["location_not_verified"] = status["rejected"].get("location_not_verified", 0) + 1
            continue
        try:
            lat = float(norm(row.get(c_lat, ""))) if c_lat else None
            lon = float(norm(row.get(c_lon, ""))) if c_lon else None
        except ValueError:
            lat = lon = None
        # あり得ない座標は捨て、住所情報は保持する
        if lat is not None and lon is not None and not (35.5 <= lat <= 35.9 and 139.7 <= lon <= 140.0):
            lat = lon = None
        prev = VENUES.get(name_value)
        if prev and prev.get("place_id") and prev.get("latitude") is not None and prev.get("longitude") is not None \
                and prev.get("coordinate_quality") == "edogawa_places_verified":
            # v3.2.35: 区オープンデータ・双六のデータで確かめた位置は、CSVの座標（約460mずれた古い座標の行がある）で上書きしない
            if not prev.get("address") and address:
                prev["address"] = address
        else:
            VENUES[name_value] = {"name": name_value, "address": address,
                                  "latitude": lat, "longitude": lon,
                                  "coordinate_quality": "tokyo_open_data" if lat is not None and lon is not None else "address_verified_no_coordinate"}
            if prev and prev.get("place_id"):
                VENUES[name_value]["place_id"] = prev["place_id"]
        status["accepted"] += 1
    status["status"] = "ok" if status["accepted"] else "zero_valid_rows"
    return status

def _same_host(candidate: str, base: str) -> bool:
    try:
        c, b = urlparse(candidate).hostname, urlparse(base).hostname
        return bool(c and b and (c == b or c.endswith("." + b) or b.endswith("." + c)))
    except Exception:
        return False


def fetch_detail_job(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    html, meta = fetch_text(item["url"], timeout=item.get("timeout", 12))
    if not html:
        return item, {"error": meta.get("error"), "http_status": meta.get("http_status")}
    return item, {**extract_detail(html, item["url"], default_venue=item.get("default_venue")),
                  "http_status": meta.get("http_status"), "bytes": meta.get("bytes")}


def detail_fetch_ok(detail: dict[str, Any] | None) -> bool:
    """詳細ページ取得の成否。http_statusは404/500でも入るため、本文取得(bytes)とerror無しで判定する。"""
    return bool(detail) and bool(detail.get("bytes")) and not detail.get("error")


def parse_city_calendar(months: int = 12) -> tuple[list[Event], dict[str, Any]]:
    """月表示(type=1)に加え、折りたたみを含む一覧表示(type=2)からも詳細URLを集める。"""
    status = {"name": "江戸川区公式イベントカレンダー", "status": "running", "months": [],
              "candidate_urls": 0, "detail_success": 0, "accepted": 0, "rejected": {},
              "calendar_view_links": 0, "list_view_links": 0,
              "calendar_months_successful": 0, "calendar_months_requested": months,
              "day_detail_pages_requested": 0, "day_detail_pages_success": 0,
              "day_detail_event_links": 0}
    candidates: dict[str, dict[str, Any]] = {}
    day_detail_pages: dict[str, date] = {}
    for i in range(months):
        y = TODAY.year + (TODAY.month - 1 + i) // 12
        m = (TODAY.month - 1 + i) % 12 + 1
        for site_id, site_label in CITY_CALENDAR_SITES:
            for view_type in (1, 2):
                html, meta = fetch_text(CITY_BASE, params={"type": str(view_type), "year": y,
                                                            "month": m, "siteid": str(site_id)}, timeout=18)
                status["months"].append({"year": y, "month": m, "siteid": site_id,
                                         "site_label": site_label, "type": view_type,
                                         "http_status": meta.get("http_status"),
                                         "bytes": meta.get("bytes"), "error": meta.get("error")})
                if not html:
                    continue
                soup = BeautifulSoup(html, "html.parser")
                # type=1の日別セルは信頼できる開催日情報として保持
                if view_type == 1:
                    for td in soup.find_all("td"):
                        day = _calendar_day(td)
                        if not day:
                            continue
                        try:
                            current = date(y, m, day)
                        except ValueError:
                            continue
                        if current < TODAY:
                            continue
                        for a in td.find_all("a", href=True):
                            href = a.get("href", "").strip()
                            if not href:
                                continue
                            title = clean_title(a.get_text(" ", strip=True))
                            full = urljoin(CITY_BASE, href)
                            if "calendar.cgi" in href:
                                # 日別「もっと見る」はtype=3。5件表示の先にある全イベントを取得する。
                                q = parse_qs(urlparse(full).query)
                                if q.get("type", [""])[0] == "3":
                                    try:
                                        dd = date(int(q.get("year", [str(y)])[0]),
                                                  int(q.get("month", [str(m)])[0]),
                                                  int(q.get("day", [str(day)])[0]))
                                        if dd >= TODAY:
                                            day_detail_pages[full] = dd
                                    except (TypeError, ValueError):
                                        pass
                                continue
                            if not title or len(title) < 3 or any(k in title for k in EXCLUDED_TEXT) or is_non_event_page(title, url=full):
                                continue
                            path = urlparse(full).path
                            if not _same_host(full, CITY_BASE) or not ("/event/" in path or path.endswith(".html")):
                                continue
                            rec = candidates.setdefault(full, {"url": full, "title": title, "dates": set(),
                                                                "listed_spans": [], "listed_start_time": None,
                                                                "listed_end_time": None, "image": None})
                            rec["dates"].add(current)
                            status["calendar_view_links"] += 1
                            if not rec.get("image"):
                                img = td.find("img")
                                if img:
                                    src = img.get("src") or img.get("data-src")
                                    if src:
                                        rec["image"] = urljoin(CITY_BASE, src)
                else:
                    # type=2は「もっと見る」の先も含む一覧。本文の日付文字列は掲載日混在のため開催日の根拠に使わない。
                    for a in soup.find_all("a", href=True):
                        href = a.get("href", "").strip()
                        if not href:
                            continue
                        title = clean_title(a.get_text(" ", strip=True))
                        full = urljoin(CITY_BASE, href)
                        if "calendar.cgi" in href:
                            q = parse_qs(urlparse(full).query)
                            if q.get("type", [""])[0] == "3":
                                try:
                                    dd = date(int(q.get("year", [str(y)])[0]),
                                              int(q.get("month", [str(m)])[0]),
                                              int(q.get("day", ["0"])[0]))
                                    if dd >= TODAY:
                                        day_detail_pages[full] = dd
                                except (TypeError, ValueError):
                                    pass
                            continue
                        if not title or len(title) < 3 or any(k in title for k in EXCLUDED_TEXT) or is_non_event_page(title, url=full):
                            continue
                        path = urlparse(full).path
                        if not _same_host(full, CITY_BASE) or not ("/event/" in path or path.endswith(".html")):
                            continue
                        candidates.setdefault(full, {"url": full, "title": title, "dates": set(),
                                                      "listed_spans": [], "listed_start_time": None,
                                                      "listed_end_time": None, "image": None})
                        status["list_view_links"] += 1
    # 各日のtype=3は、一覧で省略された6件目以降も含む完全な日別リスト。
    status["day_detail_pages_requested"] = len(day_detail_pages)
    def read_day_page(entry):
        page_url, page_date = entry
        page_html, meta = fetch_text(page_url, timeout=16)
        return page_url, page_date, page_html, meta
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(read_day_page, entry) for entry in day_detail_pages.items()]
        for fut in as_completed(futures):
            page_url, page_date, page_html, meta = fut.result()
            if not page_html:
                status.setdefault("day_detail_failures", []).append({"url": page_url, "error": meta.get("error")})
                continue
            status["day_detail_pages_success"] += 1
            day_soup = BeautifulSoup(page_html, "html.parser")
            for a in day_soup.find_all("a", href=True):
                href = a.get("href", "").strip()
                raw = norm(a.get_text(" ", strip=True))
                if not href or not raw or len(raw) < 3:
                    continue
                full = urljoin(page_url, href)
                path = urlparse(full).path
                # v3.2.38: 日別ページにはサイト共通のヘッダー/フッターリンク（トップページ等）も含まれる。
                # 個別イベントは必ず /event/ 配下なので、それ以外（index.html等）は候補にしない。
                if not _same_host(full, CITY_BASE) or "/event/" not in path or is_site_top_url(full):
                    continue
                # 日別詳細リンクのテキストには開催日・時刻が記載される。開催日だけを採用。
                m_date = re.search(r"20\d{2}年\d{1,2}月\d{1,2}日", raw)
                title = raw[:m_date.start()].strip(" ・|｜") if m_date else clean_title(raw)
                title = clean_title(title)
                if not title or len(title) < 3 or any(k in title for k in EXCLUDED_TEXT) or is_non_event_page(title, url=full):
                    continue
                rec = candidates.setdefault(full, {"url": full, "title": title, "dates": set(),
                                                    "listed_spans": [], "listed_start_time": None,
                                                    "listed_end_time": None, "image": None})
                spans_from_day = parse_date_spans(raw)
                if spans_from_day:
                    rec["listed_spans"].extend(spans_from_day)
                else:
                    rec["dates"].add(page_date)
                ts, te = parse_time_range(raw)
                if ts and not rec.get("listed_start_time"):
                    rec["listed_start_time"], rec["listed_end_time"] = ts, te
                status["day_detail_event_links"] += 1
    status["candidate_urls"] = len(candidates)
    status["day_detail_page_failures"] = len(status.get("day_detail_failures", []))
    status["day_detail_coverage_ratio"] = (
        round(status["day_detail_pages_success"] / status["day_detail_pages_requested"], 3)
        if status["day_detail_pages_requested"] else 1.0
    )
    site_coverage = {}
    for site_id, site_label in CITY_CALENDAR_SITES:
        ok_months = {(x["year"], x["month"]) for x in status["months"]
                     if x.get("siteid") == site_id and x.get("http_status") == 200}
        site_coverage[str(site_id)] = {"label": site_label, "months_successful": len(ok_months),
                                       "months_requested": months}
    status["site_coverage"] = site_coverage
    primary_months = {(x["year"], x["month"]) for x in status["months"]
                      if x.get("siteid") == 6 and x.get("http_status") == 200}
    status["calendar_months_successful"] = len(primary_months)
    jobs = [{"url": u, "title": x["title"], "default_venue": None} for u, x in candidates.items()]
    details: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(fetch_detail_job, it) for it in jobs]
        for fut in as_completed(futures):
            item, data = fut.result()
            details[item["url"]] = data

    events: list[Event] = []
    for url, item in candidates.items():
        d = details.get(url, {})
        if detail_fetch_ok(d):
            status["detail_success"] += 1
        else:
            status["detail_failed"] = status.get("detail_failed", 0) + 1
        title = d.get("title") or item["title"]
        if (d.get("is_non_event_page") and d.get("title")) or is_non_event_page(title, d.get("text", ""), url):
            status["rejected"]["non_event_page"] = status["rejected"].get("non_event_page", 0) + 1
            continue
        external_name = d.get("outside_facility_mention") or outside_facility_mention(d.get("text", ""))
        if external_name:
            status["rejected"]["outside_facility_mention:" + external_name] = status["rejected"].get("outside_facility_mention:" + external_name, 0) + 1
            continue
        venue, address = d.get("venue") or "", d.get("address") or ""
        reg = d.get("venue_registry") or lookup_venue(f"{venue} {title}")
        if not venue and reg:
            venue = reg.get("name", "")
        if not address and reg:
            address = reg.get("address", "")
        ok, _, reason = verify_edogawa_location(address, venue)
        if not ok:
            status["rejected"][reason] = status["rejected"].get(reason, 0) + 1
            continue
        # 詳細の開催日を優先。詳細ページが開催日を持たないときだけ、type=1日付セルを利用。
        spans = d.get("spans") or sorted(set(item.get("listed_spans", [])))
        if not spans:
            spans = [(x, x) for x in sorted(item["dates"])]
        spans, is_week_period = normalize_calendar_candidate_spans(title, spans, d.get("text", ""))
        event_start_time = d.get("start_time") or item.get("listed_start_time")
        if is_week_period:
            event_start_time = None
        event_end_time = d.get("end_time") or item.get("listed_end_time")
        if is_week_period:
            event_end_time = None
        was_multi_day_or_multi_date = len(spans) > 1 or any(a != b for a, b in spans)
        for span in spans:
            if span[1] < TODAY:
                continue
            span_start, span_end = event_start_time, event_end_time
            session = next((x for x in (d.get("sessions") or []) if x["span"] == span), None)
            if session and not is_week_period and (session.get("start_time") or session.get("end_time")):
                span_start, span_end = session.get("start_time"), session.get("end_time")  # 日ごとに時刻が違う案内
            elif (session and not is_week_period and span[0] != span[1]
                  and any(x.get("start_time") for x in (d.get("sessions") or []))):
                # 「11/30 12時から12/11 15時」のような期間行には日別の営業時間が無い。
                # 内容欄の別行事（12/3 9時〜16時等）の時刻を全日に流用しない（終日の期間イベントにする）。
                span_start = span_end = None
            ev = make_event(title, span, venue, address, url, "江戸川区公式イベントカレンダー",
                            category="区公式", start_time=span_start, end_time=span_end,
                            image_url=d.get("image_url") or item.get("image"), priority=(9 if len(spans) > 1 or was_multi_day_or_multi_date else 1),
                            description=d.get("text", "")[:2000])
            if ev:
                events.append(ev); status["accepted"] += 1
            else:
                status["rejected"]["outside_or_unverified_location"] = status["rejected"].get("outside_or_unverified_location", 0) + 1
    if events:
        status["status"] = "ok"
    elif status["calendar_months_successful"] == 0:
        status["status"] = "calendar_fetch_failed"
    elif not candidates:
        status["status"] = "no_event_candidates"
    elif not status["detail_success"]:
        status["status"] = "detail_fetch_failed"
    else:
        status["status"] = "zero_valid_events"
    return events, status

def discover_feed_urls(soup: BeautifulSoup, base_url: str) -> list[str]:
    """RSS/Atom feed links, if the source publishes them. Same-host only."""
    found: list[str] = []
    for tag in soup.find_all("link", href=True):
        rel = tag.get("rel", [])
        rel_text = " ".join(rel) if isinstance(rel, list) else str(rel)
        typ = norm(tag.get("type", "")).lower()
        href = tag.get("href", "").strip()
        if "alternate" in rel_text.lower() and any(x in typ for x in ("rss", "atom", "xml")):
            full = urljoin(base_url, href)
            if _same_host(full, base_url) and full not in found:
                found.append(full)
    for tag in soup.find_all("a", href=True):
        href = tag.get("href", "").strip()
        if re.search(r"(?:^|/)(?:feed|rss|atom)(?:[./?]|$)", href, re.I):
            full = urljoin(base_url, href)
            if _same_host(full, base_url) and full not in found:
                found.append(full)
    return found[:5]


def parse_feed_entries(xml_text: str, base_url: str) -> list[dict[str, str]]:
    """Extract RSS 2.0 / Atom entry title and detail URL; never use feed publication date as event date."""
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError:
        return []
    out: list[dict[str, str]] = []
    for node in root.iter():
        local = node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""
        if local not in ("item", "entry"):
            continue
        title = ""
        link = ""
        description = ""
        for child in list(node):
            child_name = child.tag.rsplit("}", 1)[-1].lower() if isinstance(child.tag, str) else ""
            if child_name == "title" and child.text:
                title = norm(child.text)
            elif child_name == "link":
                link = child.attrib.get("href", "") or (child.text or "")
            elif child_name in ("description", "summary", "content", "encoded") and child.text:
                description = norm(BeautifulSoup(child.text, "html.parser").get_text(" ", strip=True))
        full = urljoin(base_url, link.strip()) if link else ""
        if title and full and _same_host(full, base_url):
            out.append({"title": title, "url": full, "context": description[:1200], "time_text": ""})
    return out

def parse_listing_source(cfg: dict[str, Any]) -> tuple[list[Event], dict[str, Any]]:
    name, url = cfg["name"], cfg["url"]
    html, meta = fetch_text(url, timeout=cfg.get("timeout", 16))
    status = {"name": name, **meta, "status": "failed", "total_links": 0,
              "same_site_links": 0, "candidate_links": 0,
              "detail_success": 0, "accepted": 0, "rejected": {}}
    if not html:
        status["error"] = meta.get("error")
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style"]):
        el.decompose()
    candidates: dict[str, dict[str, Any]] = {}
    feed_urls = discover_feed_urls(soup, url)
    status["feed_urls"] = feed_urls
    status["feed_candidates"] = 0
    for feed_url in feed_urls:
        feed_raw, feed_meta = fetch_text(feed_url, timeout=12)
        status.setdefault("feed_checks", []).append({"url": feed_url, **feed_meta})
        if not feed_raw:
            continue
        for entry in parse_feed_entries(feed_raw, url):
            if entry["url"] not in candidates and not is_non_event_page(entry["title"], entry.get("context", ""), entry["url"]) and (cfg.get("accept_all_detail_links") or
                    any(w in (entry["title"] + " " + entry["context"]) for w in EVENT_WORDS)):
                candidates[entry["url"]] = entry
                status["feed_candidates"] += 1
    all_anchors = soup.find_all("a", href=True)
    status["total_links"] = len(all_anchors)
    for a in all_anchors:
        href = a.get("href", "").strip()
        title = clean_title(a.get_text(" ", strip=True))
        if not href or href.startswith(("#", "mailto:")) or not title or len(title) < 3:
            continue
        if any(k in title for k in EXCLUDED_TEXT) or is_non_event_page(title):
            continue
        full = urljoin(url, href)
        if is_non_event_page(title, url=full):
            continue
        if not _same_host(full, url) or full.rstrip("/") == url.rstrip("/"):
            continue
        path = urlparse(full).path.lower()
        if path.endswith((".pdf", ".jpg", ".png", ".jpeg", ".zip")):
            continue
        if cfg.get("link_pattern") and not re.search(cfg["link_pattern"], full):
            continue
        parent = a.find_parent(["article", "li", "tr", "section", "div"]) or a.parent
        context = norm(parent.get_text(" ", strip=True)) if parent else title
        if cfg.get("context_ancestors"):
            for ancestor in a.parents:
                if getattr(ancestor, "name", None) in ("body", "html"):
                    break
                candidate_context = norm(ancestor.get_text(" ", strip=True))
                if (candidate_context and len(candidate_context) <= 2500
                        and parse_date_spans(candidate_context) and lookup_venue(candidate_context)):
                    context = candidate_context
                    parent = ancestor
                    break
        time_el = parent.find("time") if parent else None
        time_text = norm(time_el.get("datetime", "") + " " + time_el.get_text(" ", strip=True)) if time_el else ""
        if not any(w in (title + " " + context) for w in EVENT_WORDS) and not cfg.get("accept_all_detail_links"):
            # 候補化されなかったリンクを可視化（以前は黙って捨てていた）。施設の独自用語の取りこぼし調査用。
            status["skipped_without_event_word"] = status.get("skipped_without_event_word", 0) + 1
            samples = status.setdefault("skipped_samples", [])
            if len(samples) < 8:
                samples.append(title[:40])
            continue
        candidates.setdefault(full, {"url": full, "title": title, "context": context[:1200], "time_text": time_text})
    status["candidate_links"] = len(candidates)
    selected = list(candidates.values())[:cfg.get("max_details", 60)]
    status["truncated_candidates"] = max(0, len(candidates) - len(selected))
    jobs = [{"url": x["url"], "title": x["title"], "default_venue": cfg.get("default_venue")} for x in selected]
    details: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(fetch_detail_job, it) for it in jobs]
        for fut in as_completed(futures):
            item, data = fut.result()
            details[item["url"]] = data
    events: list[Event] = []
    for rec in selected:
        d = details.get(rec["url"], {})
        if detail_fetch_ok(d):
            status["detail_success"] += 1
        else:
            status["detail_failed"] = status.get("detail_failed", 0) + 1
        title = rec["title"] if cfg.get("prefer_listing_title") else (d.get("title") or rec["title"])
        # 詳細ページに見出しが無い（題名が空）だけで「イベントではない」としない（レクリエーション公園で全13件が除外されていた）
        if ((d.get("is_non_event_page") and d.get("title") and not cfg.get("prefer_listing_title"))
                or is_non_event_page(title, d.get("text", ""), rec["url"])):
            _record_rejection(status, "non_event_page", title)
            continue
        external_name = d.get("outside_facility_mention") or outside_facility_mention(d.get("text", ""))
        if external_name:
            _record_rejection(status, "outside_facility_mention:" + external_name, title)
            continue
        # 一覧カードの<time>は記事公開日・更新日である場合が多いため、開催日として流用しない。
        # 詳細ページに開催日が明示されていない場合は、安全側に倒して除外する。
        spans = d.get("spans") or []
        if not spans and cfg.get("date_from_context"):
            spans = parse_date_spans(rec.get("context", ""), base_year=d.get("published_year"))
        if not spans:
            _record_rejection(status, no_date_reason(d.get("text", "")), title)
            _queue_ai_candidate(status, cfg, title, rec["url"], d.get("text", ""))
            continue
        was_multi_day_or_multi_date = len(spans) > 1 or any(a != b for a, b in spans)
        spans = expand_recurring_spans(d.get("text", "") + " " + rec.get("context", ""), spans)
        if cfg.get("require_public_keyword") and not any(k in f"{title} {rec['context']} {d.get('text', '')}" for k in cfg["require_public_keyword"]):
            _record_rejection(status, "not_public_event_keyword", title)
            continue
        venue, address = d.get("venue") or "", d.get("address") or ""
        if not venue:
            r = lookup_venue(f"{title} {rec['context']}")
            if r:
                venue = r.get("name", "")
        if not venue and cfg.get("venue_from_context"):
            r = lookup_venue(rec.get("context", "")) or lookup_library_venue(rec.get("context", ""))
            if r:
                venue, address = r.get("name", ""), r.get("address", "")
        ok, _, reason = verify_edogawa_location(address, venue, default_venue=cfg.get("default_venue"))
        if not ok:
            _record_rejection(status, reason, title)
            continue
        for span in spans:
            ev = make_event(title, span, venue, address, rec["url"], name,
                            category=cfg.get("category", "地域イベント"), default_venue=cfg.get("default_venue"),
                            start_time=d.get("start_time"), end_time=d.get("end_time"),
                            image_url=d.get("image_url"), priority=(9 if len(spans) > 1 or was_multi_day_or_multi_date else cfg.get("priority", 4)),
                            description=d.get("text", "")[:2000])
            if ev:
                if d.get("official_url"):
                    ev.source_urls = sorted(set(ev.source_urls + [d["official_url"]]))
                events.append(ev); status["accepted"] += 1
            else:
                _record_rejection(status, diagnose_rejection(title, span, venue, address, rec["url"],
                                                             d.get("text", "")[:2000], cfg.get("default_venue")), title)
    if events:
        status["status"] = "ok"
    elif not candidates:
        status["status"] = "no_event_candidates"
    elif not status["detail_success"]:
        status["status"] = "detail_fetch_failed"
    else:
        status["status"] = "zero_valid_events"
    return events, status


LIBRARY_BRANCH_ALIASES = {
    "篠崎子ども": "篠崎子ども図書館", "清新町": "清新町コミュニティ図書館",
    "鹿骨": "鹿骨コミュニティ図書館", "西葛西": "西葛西図書館",
    "東葛西": "東葛西図書館", "小松川": "小松川図書館",
    "松江": "松江図書館", "東部": "東部図書館", "中央": "中央図書館",
    "葛西": "葛西図書館", "小岩": "小岩図書館", "篠崎": "篠崎図書館",
}

def lookup_library_venue(context: str) -> dict[str, Any] | None:
    value = norm(context)
    for branch, full_name in sorted(LIBRARY_BRANCH_ALIASES.items(), key=lambda x: len(x[0]), reverse=True):
        if branch in value:
            reg = lookup_venue(full_name)
            if reg:
                return reg
    return None



def _status_for_direct_source(name: str, url: str) -> dict[str, Any]:
    return {"name": name, "url": url, "status": "failed", "candidate_links": 0,
            "detail_success": 0, "accepted": 0, "rejected": {}}


# 規則では開催日を読めなかった記事を、AI(Gemini)の告知文解釈に回す施設サイト。
AI_FALLBACK_SOURCES = frozenset({"葛西臨海公園", "葛西海浜公園", "魔法の文学館", "TRXフリーマーケット", "江戸川まいぷれ",
                                 "篠崎公園", "大島小松川公園", "江戸川レクリエーション公園", "新川さくら館"})
AI_CANDIDATES_PER_SOURCE = 8


def _queue_ai_candidate(status: dict[str, Any], cfg: dict[str, Any], title: str, url: str, text: str,
                        venue: str | None = None) -> None:
    """日付を規則で読めなかった記事を、AI解釈の候補として保持する（実行はscrape_allの最後にまとめて行う）。"""
    if cfg.get("name") not in AI_FALLBACK_SOURCES and not cfg.get("ai"):
        return
    queue = status.setdefault("ai_candidates", [])
    if len(queue) >= AI_CANDIDATES_PER_SOURCE or not text or not re.search(r"\d", text):
        return
    queue.append({"source": cfg.get("name", ""), "title": title, "url": url, "text": norm(text)[:3000],
                  "venue": venue or cfg.get("default_venue") or "", "category": cfg.get("category", "区内公共・文化"),
                  "priority": cfg.get("priority", 3)})


def no_date_reason(text: str) -> str:
    """日付を取れなかった理由の細分化。月日だけ書かれていれば「年なし日付」として区別する。"""
    t = norm(text)
    # 「2026年11月28日」のように年付きの日付（掲載日など）は含めず、「12月5日」「12/5」だけを年なし日付とみなす
    year_less = re.search(r"(?<![年\d])\d{1,2}月\s*\d{1,2}日|(?<![\d/])\d{1,2}/\d{1,2}(?![\d/])", t)
    return "date_without_year" if year_less else "no_event_date"


def _record_rejection(status: dict[str, Any], reason: str, sample: str | None = None) -> None:
    status["rejected"][reason] = status["rejected"].get(reason, 0) + 1
    if sample:  # 原因調査用に理由ごとの例を最大3件だけ残す
        bucket = status.setdefault("rejected_samples", {}).setdefault(reason, [])
        if len(bucket) < 3:
            bucket.append(sample[:80])


def _append_direct_event(events: list[Event], status: dict[str, Any], *, title: str,
                         spans: list[tuple[date, date]], venue: str, url: str,
                         source: str, start_time: str | None = None,
                         end_time: str | None = None, description: str = "",
                         image_url: str | None = None, priority: int = 3, address_hint: str = "",
                         category: str | None = None, keep_room: bool = False) -> None:
    title = clean_title(title)
    if not title or is_non_event_page(title, description, url):
        _record_rejection(status, "non_event_or_empty_title", title)
        return
    if not spans:
        _record_rejection(status, "no_event_date", title)
        return
    reg = lookup_venue_for(venue, address_hint) if address_hint else lookup_venue(venue)
    actual_venue = reg.get("name", venue) if reg else venue
    if keep_room and reg:
        # v3.2.39: 施設サイトの「グリーンパレス 本館1階ロビー」等は部屋名まで残す（場所IDは施設名で付く）
        room = norm(venue)
        for alias in sorted({reg.get("alias", ""), reg.get("name", "")}, key=len, reverse=True):
            if alias and alias in room:
                room = room.replace(alias, "", 1).strip(" 　・,、")
                break
        else:
            room = ""
        if room and len(room) <= 20:
            actual_venue = f"{reg.get('name', venue)} {room}"
    address = address_hint or (reg.get("address", "") if reg else "")
    ok, _, reason = verify_edogawa_location(address, actual_venue)
    if not ok:
        _record_rejection(status, reason, title)
        return
    for span in spans:
        if span[1] < TODAY:
            _record_rejection(status, "past_event", title)
            continue
        ev = make_event(title, span, actual_venue, address, url, source,
                        category=category or ("区内公共・文化" if "文化センター" in source else
                                 ("区内公共・図書館" if "図書館" in source else
                                  ("区公式" if "催しもの" in source else
                                   ("スポーツ" if "陸上" in source else "区内公共・環境")))),
                        default_venue=actual_venue, start_time=start_time,
                        end_time=end_time, image_url=image_url,
                        description=description[:2000], priority=priority)
        if ev:
            events.append(ev)
            status["accepted"] += 1
        else:
            _record_rejection(status, diagnose_rejection(title, span, actual_venue, address, url,
                                                         description[:2000], actual_venue, source), title)


def _pdf_card_texts(page) -> tuple[list[str], int, int]:
    """Extract text grouped by visual card rectangles, not PyMuPDF text blocks.

    The official PDF is laid out as two-column boxed cards. PyMuPDF often returns
    the blue title strip, body copy, date, venue and footer as separate text blocks.
    The old parser incorrectly required all fields to occur in one block.
    """
    blocks = []
    for block in page.get_text("blocks", sort=True):
        if len(block) >= 5 and isinstance(block[4], str) and norm(block[4]):
            preserved = "\n".join(norm(line) for line in block[4].replace("\u3000", " ").splitlines() if norm(line))
            blocks.append((tuple(float(x) for x in block[:4]), preserved))
    page_rect = page.rect
    rect_candidates = []
    try:
        for drawing in page.get_drawings():
            for item in drawing.get("items", []):
                if not item or item[0] != "re":
                    continue
                rect = item[1]
                width, height = float(rect.width), float(rect.height)
                area = width * height
                if width >= 150 and height >= 55 and area >= 9000 and area < page_rect.width * page_rect.height * 0.70:
                    rect_candidates.append((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)))
    except Exception:
        rect_candidates = []
    # Keep only outer card rectangles. Header bars and inner panels are nested.
    outer = []
    for rect in sorted(rect_candidates, key=lambda r: (r[2]-r[0])*(r[3]-r[1]), reverse=True):
        x0,y0,x1,y1 = rect
        if any(x0 >= a-1 and y0 >= b-1 and x1 <= c+1 and y1 <= d+1 for a,b,c,d in outer):
            continue
        outer.append(rect)
    cards = []
    used = set()
    for rect in outer:
        x0,y0,x1,y1 = rect
        selected = []
        for i,(bbox,txt) in enumerate(blocks):
            bx0,by0,bx1,by1 = bbox
            cx,cy=(bx0+bx1)/2,(by0+by1)/2
            if x0-2 <= cx <= x1+2 and y0-2 <= cy <= y1+2:
                selected.append((by0,bx0,txt)); used.add(i)
        text = "\n".join(x[2] for x in sorted(selected))
        if text and re.search(r"【(?:日時|日程)】", text) and re.search(r"【(?:場所|集合場所)】", text):
            cards.append(text)
    # Fallback for PDFs without vector card frames: merge nearby blocks in the
    # same column around each date/place pair, preserving a separate title block.
    if not cards:
        for i,(bbox,txt) in enumerate(blocks):
            if not re.search(r"【(?:日時|日程)】", txt):
                continue
            x0,y0,x1,y1=bbox; cx=(x0+x1)/2
            related=[]
            for j,(bb,t) in enumerate(blocks):
                bx0,by0,bx1,by1=bb; bc=(bx0+bx1)/2
                same_column = abs(bc-cx) < max(90, page_rect.width*0.18)
                if same_column and y0-125 <= by0 <= y0+190:
                    related.append((by0,bx0,t))
            text="\n".join(x[2] for x in sorted(related))
            if re.search(r"【(?:場所|集合場所)】", text):
                cards.append(text)
    # De-duplicate overlapping rectangle/fallback results.
    unique=[]; seen=set()
    for text in cards:
        key=re.sub(r"\s+","",text)
        if key and key not in seen:
            seen.add(key); unique.append(text)
    return unique, len(blocks), len(outer)


def _pdf_day_end_time_overrides(text: str, span: tuple[date, date]) -> dict[date, str]:
    """Extract explicit per-day closing-time exceptions printed in PDF cards."""
    overrides: dict[date, str] = {}
    pattern = re.compile(r"(?<!\d)(\d{1,2})\s*日(?:[月火水木金土日](?:曜日)?)?\s*(?:は|のみ|については)\s*(\d{1,2})\s*時(?:\s*(\d{1,2})\s*分?)?\s*まで")
    for match in pattern.finditer(norm(text)):
        day, hour, minute = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
        try:
            target = date(span[0].year, span[0].month, day)
        except ValueError:
            continue
        if span[0] <= target <= span[1] and 0 <= hour <= 24 and 0 <= minute < 60:
            overrides[target] = f"{hour:02d}:{minute:02d}"
    return overrides


def parse_bulletin_pdf() -> tuple[list[Event], dict[str, Any]]:
    """区公式『催しもの情報』PDFをイベントカード単位で解析する。"""
    name = "江戸川区公式・催しもの情報PDF"
    url = "https://www.city.edogawa.tokyo.jp/edg/event/event.pdf"
    status = _status_for_direct_source(name, url)
    events: list[Event] = []
    try:
        response = SESSION.get(url, timeout=25, headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
        status.update({"http_status": response.status_code, "bytes": len(response.content),
                       "content_type": response.headers.get("Content-Type", "")})
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise ValueError("PDF signature missing")
        import fitz
        doc = fitz.open(stream=response.content, filetype="pdf")
    except Exception as exc:
        status.update({"status": "fetch_or_pdf_error", "error": f"{type(exc).__name__}: {exc}"})
        return events, status

    status.update({"pages": len(doc), "blocks_seen": 0, "cards_seen": 0,
                   "date_place_cards": 0, "unparsed_cards": 0, "card_rectangles": 0,
                   "rejection_samples": []})
    seen: set[tuple[str, str, str]] = set()
    for page_no, page in enumerate(doc, start=1):
        cards, block_count, rect_count = _pdf_card_texts(page)
        status["blocks_seen"] += block_count
        status["cards_seen"] += len(cards)
        status["card_rectangles"] += rect_count
        for raw in cards:
            text = norm(raw.replace("\u3000", " "))
            if not text or len(text) > 2600:
                continue
            text = era_to_western(text)
            text = re.sub(r"(?<!\d)([1-9])年(?=\s*\d{1,2}月)",
                          lambda m: f"{2018 + int(m.group(1))}年", text)
            date_matches = list(re.finditer(r"【(?:日時|日程)】", text))
            place_matches = list(re.finditer(r"【(?:場所|集合場所)】", text))
            if len(date_matches) != 1 or len(place_matches) != 1:
                continue
            status["date_place_cards"] += 1
            date_match = re.search(r"【(?:日時|日程)】\s*(.+?)(?=【(?:場所|集合場所)】)", text)
            place_match = re.search(r"【(?:場所|集合場所)】\s*(.+?)(?=【|$)", text)
            if not date_match or not place_match:
                continue
            date_text = date_match.group(1)
            spans = parse_date_spans(date_text, include_past=True)
            if not spans:
                _record_rejection(status, "pdf_date_unparsed")
                status["unparsed_cards"] += 1
                status["rejection_samples"].append({"page": page_no, "reason": "pdf_date_unparsed", "text": text[:260]})
                continue
            place_text = norm(place_match.group(1))
            venue_matches = registered_venues_in_text(place_text)
            unique_venues = {norm(x.get("name", "")) for x in venue_matches if x.get("name")}
            venue = next(iter(unique_venues)) if len(unique_venues) == 1 else ""
            if not venue:
                _record_rejection(status, "pdf_venue_unregistered_or_ambiguous")
                status["unparsed_cards"] += 1
                status["rejection_samples"].append({"page": page_no, "reason": "pdf_venue_unregistered_or_ambiguous", "text": text[:260]})
                continue
            lines = [norm(x) for x in raw.splitlines() if norm(x)]
            candidates = []
            for line in lines:
                if (len(line) < 4 or len(line) > 110 or
                    re.match(r"^(?:【|☎|電話|FAX|費用|定員|対象|申し込み|申込|後援主管部署|日時|日程|場所|集合場所|内容|出演|問)", line) or
                    re.search(r"(?:03-\d{4}-\d{4}|090-\d{4}-\d{4}|@|https?://)", line)):
                    continue
                if re.search(r"(?:します|行います|ご覧ください|お問い合わせください)[。.]?$", line):
                    continue
                candidates.append(line)
            title_pattern = r"第\s*\d+回|フェス|祭|寄席|書展|書道展|美術展|作品展|写真展|絵画展|展示即売会|展覧会|展示会|大会|コンサート|講座|教室|相談会|発表会|イベント|体験"
            title_options = list(candidates)
            # Some PDF title strips wrap the event name across two separate lines.
            for i, line in enumerate(candidates[:-1]):
                nxt = candidates[i + 1]
                if (re.search(r"第\s*\d+回", line) and len(nxt) <= 35
                        and not re.search(r"(?:します|行います|ご覧ください)$", nxt)
                        and not re.match(r"^(?:【|☎|電話|FAX|費用|定員|対象|申込|後援主管部署)", nxt)):
                    title_options.append(line + " " + nxt)
            title = max(title_options, key=lambda x: (bool(re.search(title_pattern, x)), min(len(x), 70)), default="")
            title = clean_title(title)
            if not title or not re.search(title_pattern, title) or is_non_event_page(title, text, url):
                _record_rejection(status, "pdf_title_unresolved")
                status["unparsed_cards"] += 1
                status["rejection_samples"].append({"page": page_no, "reason": "pdf_title_unresolved", "text": text[:320]})
                continue
            start_time, end_time = parse_time_range(date_text)
            fingerprint = (title, str(spans), venue)
            if fingerprint in seen:
                _record_rejection(status, "duplicate_pdf_block")
                continue
            seen.add(fingerprint)
            # If the card specifies a different closing time on one day (for
            # example, the final exhibition day), split the period into daily
            # VEVENTs so the exception is not hidden by one shared end time.
            day_overrides: dict[date, str] = {}
            for span in spans:
                day_overrides.update(_pdf_day_end_time_overrides(text, span))
            if day_overrides:
                for span in spans:
                    current = span[0]
                    while current <= span[1]:
                        _append_direct_event(events, status, title=title, spans=[(current, current)], venue=venue,
                                             url=url, source=name, start_time=start_time,
                                             end_time=day_overrides.get(current, end_time),
                                             description=text[:2200], priority=2)
                        current += timedelta(days=1)
            else:
                _append_direct_event(events, status, title=title, spans=spans, venue=venue,
                                     url=url, source=name, start_time=start_time,
                                     end_time=end_time, description=text[:2200], priority=2)
    doc.close()
    status["status"] = "ok" if events else ("zero_valid_events" if status.get("date_place_cards") else "no_parseable_event_cards")
    status["coverage_note"] = "PDFの枠線内にある複数テキストブロックをイベントカード単位で結合し、日時・場所・タイトルを対応付け。解析保留は理由とサンプルをsource_status.jsonへ記録。"
    return events, status


def monitor_annual_events_page() -> dict[str, Any]:
    """季節表現のみの年間行事ページは監視対象とし、日付を推測して登録しない。"""
    name = "江戸川区・区内の主な年間イベント（監視のみ）"
    url = "https://www.city.edogawa.tokyo.jp/e004/sports/kankomidokoro/event/index.html"
    html, meta = fetch_text(url, timeout=18)
    status = {"name": name, "url": url, **meta, "status": "failed",
              "candidate_links": 0, "exact_date_links": 0, "seasonal_only_links": 0,
              "accepted": 0, "mode": "monitor_only_no_date_inference"}
    if not html:
        status["error"] = meta.get("error")
        return status
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        title = clean_title(a.get_text(" ", strip=True))
        if not title or is_non_event_page(title, url=a["href"]):
            continue
        status["candidate_links"] += 1
        detail = norm(a.parent.get_text(" ", strip=True) if a.parent else title)
        if re.search(r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日|\d{1,2}月\s*\d{1,2}日", detail):
            status["exact_date_links"] += 1
        elif re.search(r"\d{1,2}月(?:上旬|中旬|下旬)|季節|頃", detail):
            status["seasonal_only_links"] += 1
    status["status"] = "ok" if status["candidate_links"] else "no_event_candidates"
    status["note"] = "年間行事ページは『5月上旬』等の概略時期を示すため、開催日が個別に確定した詳細ページを確認するまでVEVENT化しない。"
    return status


def cultural_center_offsite_venue(url: str) -> str | None:
    """休館中特別公演の詳細ページから「会場」を読む（例: 小松川さくらホール（東大島駅より徒歩約10分））。"""
    html, _meta = fetch_text(url, timeout=15)
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    lines = [norm(x) for x in soup.get_text("\n").split("\n") if norm(x)]
    for i, line in enumerate(lines):
        if line.strip("：:") == "会場" and i + 1 < len(lines):
            return re.split(r"[（(]", lines[i + 1], maxsplit=1)[0].strip() or None
        if line.startswith(("会場：", "会場:")):
            return re.split(r"[（(]", line[3:], maxsplit=1)[0].strip() or None
    return None


def parse_cultural_center_calendar(months: int = 12) -> tuple[list[Event], dict[str, Any]]:
    """総合文化センターの月間カレンダー表を直接読む。記事リンクを総当たりしない。"""
    name = "総合文化センター・月間カレンダー"
    base = "https://edogawa-bunkacenter.jp/calendar/"
    status = _status_for_direct_source(name, base)
    events: list[Event] = []
    year, month = TODAY.year, TODAY.month
    for offset in range(max(1, months)):
        y, m = year + (month - 1 + offset) // 12, (month - 1 + offset) % 12 + 1
        page_url = f"{base}{y}/{m:02d}/"
        html, meta = fetch_text(page_url, timeout=18)
        status.setdefault("month_checks", []).append({"url": page_url, **meta})
        if not html:
            continue
        status["calendar_months_successful"] = status.get("calendar_months_successful", 0) + 1
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.find_all("tr"):
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) < 4:
                continue
            day_text = norm(cells[0].get_text(" ", strip=True))
            title_cell = cells[2]
            title = norm(title_cell.get_text(" ", strip=True))
            # 一覧の題名に付く札（主催共催公演・終了しました・〇月〇日より先行発売開始・絶賛販売中 等）を外す
            title = re.sub(r"主催共催公演|共催公演|主催公演|終了しました|絶賛(?:発売|販売)中[!！]?|完売(?:御礼)?[!！]?|"
                           r"\d{1,2}月\d{1,2}日より(?:先行)?(?:発売|販売|出品申込受付|申込受付|受付)開始", "", title)
            title = norm(title)
            # 2026年4月〜2027年11月は改修で休館中。「休館中特別公演」は他会場で開くので除外しない（v3.2.28）。
            if not title or "休演" in title or "イベント掲載" in title or ("休館" in title and "公演" not in title):
                continue
            if re.search(r"作品募集|出演者募集|出品者募集", title):
                continue                                # 募集の告知（開始日は申込開始日で、催しの日ではない）
            day_match = re.search(r"\d{1,2}", day_text)
            if not day_match:
                continue
            try:
                event_day = date(y, m, int(day_match.group()))
            except ValueError:
                continue
            time_text = norm(cells[3].get_text(" ", strip=True))
            start = None
            # 「14:00開演（13:30開場）」では開演時刻のみを採用。
            mt = re.search(r"(\d{1,2})[:：](\d{2})\s*開演", time_text)
            if mt:
                start = f"{int(mt.group(1)):02d}:{mt.group(2)}"
            else:
                mt = re.search(r"(\d{1,2})[:：](\d{2})", time_text)
                if mt:
                    start = f"{int(mt.group(1)):02d}:{mt.group(2)}"
            link = title_cell.find("a", href=True)
            detail_url = urljoin(page_url, link["href"]) if link else page_url
            image = None
            img = title_cell.find("img", src=True)
            if img:
                image = urljoin(page_url, img["src"])
            venue = "江戸川区総合文化センター"
            if "休館中" in title and detail_url != page_url and TODAY <= event_day <= TODAY + timedelta(days=MAX_EVENT_DISPLAY_DAYS):
                venue = cultural_center_offsite_venue(detail_url) or ""
                if not venue:
                    _record_rejection(status, "offsite_venue_unknown", title)
                    continue
            _append_direct_event(events, status, title=title, spans=[(event_day, event_day)],
                                 venue=venue, url=detail_url,
                                 source=name, start_time=start, description=title, image_url=image)
    status["status"] = "ok" if events else ("calendar_fetch_failed" if not status.get("calendar_months_successful") else "zero_valid_events")
    return events, status


def parse_ecocenter_detail(html: str) -> dict[str, str]:
    """エコセンターのイベント詳細ページから、日付欄・会場欄を読む。（会場はエコセンター固定ではない）

    例: 日付「2026年12月06日（日）9時50分から12時」、会場「清澄庭園（江東区清澄3-3-9）」（区外 → 除外）
    """
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    lines = [norm(x) for x in soup.get_text("\n").split("\n") if norm(x)]
    labels = ("日付", "募集人数", "会場", "地図", "費用", "持ち物", "お申し込み方法", "対象", "定員", "集合")
    fields: dict[str, str] = {}
    for i, line in enumerate(lines):
        if line in ("日付", "会場") and line not in fields:
            chunk: list[str] = []
            for nxt in lines[i + 1:i + 6]:
                if nxt in labels or nxt.startswith("集合"):
                    break
                chunk.append(nxt)
            fields[line] = " ".join(chunk)
    if "日付" not in fields or "会場" not in fields:
        # ラベルと値が同じ要素・同じ行にあるレイアウト（「日付 2026年12月06日（日）…」）にも対応する。
        flat = " ".join(lines)
        stop = r"(?=\s(?:募集人数|会場|地図|費用|持ち物|お申し込み方法|対象|定員|集合)|$)"
        if "日付" not in fields:
            m = re.search(r"日付\s*[:：]?\s*(.+?)" + stop, flat)
            if m:
                fields["日付"] = m.group(1)
        if "会場" not in fields:
            m = re.search(r"会場\s*[:：]?\s*(.+?)" + stop, flat)
            if m:
                fields["会場"] = m.group(1)
    out = {"date_text": fields.get("日付", "")}
    venue_text = fields.get("会場", "")
    if venue_text:
        m = re.match(r"^(.*?)[（(]([^）)]*)[）)]", venue_text)
        out["venue"] = norm(m.group(1)) if m else norm(venue_text)
        out["address"] = norm(m.group(2)) if m else ""
    return out


def parse_ecocenter_listing() -> tuple[list[Event], dict[str, Any]]:
    """エコセンターのイベント一覧。日付付き一覧タイトルを開催日根拠にする。"""
    name = "えどがわエコセンター"
    url = "https://edogawa-ecocenter.jp/event/all/"
    status = _status_for_direct_source(name, url)
    html, meta = fetch_text(url, timeout=20)
    status.update(meta)
    events: list[Event] = []
    if not html:
        status["error"] = meta.get("error")
        return events, status
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find("main") or soup.find(id=re.compile(r"main|content", re.I)) or soup
    for a in main.find_all("a", href=True):
        title = clean_title(a.get_text(" ", strip=True))
        if not title:
            continue
        context_node = a.find_parent(["li", "article", "div"]) or a.parent
        context = norm(context_node.get_text(" ", strip=True)) if context_node else title
        date_text = title + " " + context
        # 一覧の「YYYY年M月D日」表記だけを日付の根拠とする。
        spans = parse_date_spans(date_text)
        if not spans:
            continue
        status["candidate_links"] += 1
        title = re.sub(r"^(?:20\d{2}年)?\s*\d{1,2}月\d{1,2}日\s*", "", title)
        if not title:
            _record_rejection(status, "date_only_link")
            continue
        detail_url = urljoin(url, a["href"])
        start, end = parse_time_range(context)
        image = None
        img = a.find("img") or (context_node.find("img") if context_node else None)
        if img and img.get("src"):
            image = urljoin(url, img["src"])
        if not image or is_site_chrome_image(image):
            image = None  # 一覧にサムネイルが無い（詳細ページ側に画像がある）→ 後段の画像補完で詳細ページから取得
        # 会場は詳細ページの「会場」欄を使う（清澄庭園など区外開催のイベントが多い）。
        detail_html, _detail_meta = fetch_text(detail_url, timeout=15)
        info = parse_ecocenter_detail(detail_html) if detail_html else {}
        if not info.get("venue"):
            _record_rejection(status, "venue_unknown_detail_unavailable", title)
            samples = status.setdefault("detail_samples", [])
            if len(samples) < 3:  # 詳細ページのレイアウトが想定と違う場合の調査用
                samples.append({"url": detail_url[-40:], "fetched": bool(detail_html), "fields": info})
            continue
        if info.get("date_text"):
            detail_start, detail_end = parse_time_range(info["date_text"])
            start, end = detail_start or start, detail_end or end
        venue_text = info["venue"]
        address_hint = info.get("address", "")
        if address_hint and "江戸川区" not in address_hint and not address_hint.startswith("東京都江戸川"):
            address_hint = ("東京都" + address_hint) if not address_hint.startswith("東京都") else address_hint
        _append_direct_event(events, status, title=title, spans=spans,
                             venue=venue_text, url=detail_url, address_hint=address_hint,
                             source=name, start_time=start, end_time=end,
                             description=context, image_url=image)
    status["status"] = "ok" if events else "zero_valid_events"
    return events, status


def parse_library_event_listing() -> tuple[list[Event], dict[str, Any]]:
    """図書館の一覧テーブル/カードから館名・開催日・時刻・タイトルを直接抽出。"""
    name = "江戸川区立図書館"
    url = "https://www.library.city.edogawa.tokyo.jp/toshow/event/"
    status = _status_for_direct_source(name, url)
    html, meta = fetch_text(url, timeout=20)
    status.update(meta)
    events: list[Event] = []
    if not html:
        status["error"] = meta.get("error")
        return events, status
    soup = BeautifulSoup(html, "html.parser")
    # 現行一覧は「館名/カテゴリ/日時/タイトル」の繰り返しブロック。
    for a in soup.find_all("a", href=True):
        title = clean_title(a.get_text(" ", strip=True))
        if not title or is_non_event_page(title, url=a["href"]):
            continue
        node = a.find_parent(["tr", "li", "article", "dl", "div"]) or a.parent
        best = node
        for ancestor in a.parents:
            if getattr(ancestor, "name", None) in ("body", "html"):
                break
            txt = norm(ancestor.get_text(" ", strip=True))
            if len(txt) > 1800:
                break
            if "館名" in txt and ("日時" in txt or re.search(r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日", txt)):
                best = ancestor
                break
        context = norm(best.get_text(" ", strip=True)) if best else title
        if not re.search(r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日", context):
            continue
        venue_reg = lookup_library_venue(context)
        if not venue_reg:
            _record_rejection(status, "unknown_library_branch")
            continue
        # 日付と時刻は一覧行に限って採用。詳細ページの掲載日を開催日と誤認しない。
        spans = parse_date_spans(context)
        if not spans:
            continue
        start, end = parse_time_range(context)
        detail_url = urljoin(url, a["href"])
        status["candidate_links"] += 1
        _append_direct_event(events, status, title=title, spans=spans,
                             venue=venue_reg.get("name", ""), url=detail_url,
                             source=name, start_time=start, end_time=end,
                             description=context)
    status["status"] = "ok" if events else "zero_valid_events"
    return events, status


def parse_athletics_news_listing(max_details: int = 100) -> tuple[list[Event], dict[str, Any]]:
    """陸上競技場のお知らせ記事を追跡。記事公開日は開催日として使わない。"""
    name = "江戸川陸上競技場"
    url = "https://www.edogawa-3field.jp/athletics/category/athletics-news/"
    status = _status_for_direct_source(name, url)
    html, meta = fetch_text(url, timeout=20)
    status.update(meta)
    events: list[Event] = []
    if not html:
        status["error"] = meta.get("error")
        return events, status
    soup = BeautifulSoup(html, "html.parser")
    candidates: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        title = clean_title(a.get_text(" ", strip=True))
        href = urljoin(url, a["href"])
        if not title or not _same_host(href, url) or "/athletics/" not in urlparse(href).path:
            continue
        if href.rstrip("/") == url.rstrip("/") or is_non_event_page(title, url=href):
            continue
        # 記事本文のURL形状のみ。カテゴリ・施設ページやKintone申込リンクは除外。
        if re.search(r"/(?:category|tag|page)/", urlparse(href).path):
            continue
        if href not in candidates:
            candidates[href] = title
    # v3.2.31: 一覧HTMLから記事リンクを拾えない（ナビだけが候補になる）ため、WordPressのカテゴリRSSを先に使う。
    feed_url = url.rstrip("/") + "/feed/"
    feed_raw, feed_meta = fetch_text(feed_url, timeout=15)
    status["feed_check"] = {"url": feed_url, **feed_meta}
    feed_items: dict[str, str] = {}
    if feed_raw:
        for entry in parse_feed_entries(feed_raw, url):
            if entry.get("url") and entry.get("title") and not is_non_event_page(entry["title"], url=entry["url"]):
                feed_items[entry["url"]] = clean_title(entry["title"])
    status["feed_candidates"] = len(feed_items)
    candidates = {**feed_items, **{k: v for k, v in candidates.items() if k not in feed_items}}
    status["candidate_links"] = len(candidates)
    selected = list(candidates.items())[:max_details]
    status["truncated_candidates"] = max(0, len(candidates) - len(selected))
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_detail_job, {"url": u, "title": t, "default_venue": "スピアーズえどりくフィールド"}): (u, t)
                   for u, t in selected}
        for fut in as_completed(futures):
            u, listed_title = futures[fut]
            try:
                _, detail = fut.result()
            except Exception:
                detail = {}
            if detail_fetch_ok(detail):
                status["detail_success"] += 1
            else:
                status["detail_failed"] = status.get("detail_failed", 0) + 1
            title = detail.get("title") or listed_title
            if (detail.get("is_non_event_page") and detail.get("title")) or is_non_event_page(title, detail.get("text", ""), u):
                _record_rejection(status, "non_event_page", title)
                continue
            spans = detail.get("spans") or []
            if not spans:
                _record_rejection(status, no_date_reason(detail.get("text", "")), title)
                _queue_ai_candidate(status, {"name": "江戸川陸上競技場", "category": "区内スポーツ", "priority": 4,
                                             "ai": True}, title, u, detail.get("text", ""), "江戸川陸上競技場")
                continue
            # 公開日だけでなく「開催日」「実施日」等から抽出された開催日がある記事に限定。
            _append_direct_event(events, status, title=title, spans=spans,
                                 venue="江戸川陸上競技場", url=u,
                                 source=name, start_time=detail.get("start_time"),
                                 end_time=detail.get("end_time"),
                                 description=detail.get("text", ""),
                                 image_url=detail.get("image_url"), priority=4)
    status["status"] = "ok" if events else ("detail_fetch_failed" if not status["detail_success"] and selected else "zero_valid_events")
    return events, status



# ---------------------------------------------------------------------------
# v3.2.39: 施設サイトのイベント（開催場所からの発信）。区公式と同じ催しは統合され、区公式の空欄
# （時刻・画像・会場の部屋等）を施設側の値で補う。区公式に無い催し（教室・ロビー展示等）はそのまま載る。
# ---------------------------------------------------------------------------
FACILITY_CATEGORY = "区内公共・文化"
FACILITY_SOURCE_NAMES = ("グリーンパレス", "しのざき文化プラザ", "ひらい圓藏亭", "文化スポーツプラザ",
                         "タワーホール船堀・主催公演")


def _facility_year(month: int, day: int) -> date | None:
    """年の書かれていない「12月9日」「1月17日」を、今日から近い年の日付にする（半年以上前なら翌年）。"""
    for y in (TODAY.year, TODAY.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            return None
        if d >= TODAY - timedelta(days=180):
            return d
    return None


_FAC_TIME = re.compile(r"(午前|午後)?\s*(\d{1,2})\s*(?:時\s*(?:(\d{1,2})\s*分|半)?|:(\d{2}))")


def _facility_times(text: str) -> tuple[str | None, str | None]:
    """「午後2時から午後3時30分まで」「14:30～16:00」「午後7時から」→ (開始, 終了)。申込行には使わない。"""
    t = norm(text)
    found = []
    for m in _FAC_TIME.finditer(t):
        h = int(m.group(2))
        mi = int(m.group(3) or m.group(4) or (30 if "半" in m.group(0) else 0))
        if m.group(1) == "午後" and h < 12:
            h += 12
        if 0 <= h <= 23 and 0 <= mi < 60:
            found.append((m.start(), f"{h:02d}:{mi:02d}"))
    if not found:
        return None, None
    start = found[0][1]
    end = None
    if len(found) > 1 and re.search(r"から|～|〜|~|-|－", t[found[0][0]:found[1][0] + 1]):
        end = found[1][1]
        if end <= start:
            end = None
    return start, end


_FAC_DATE = re.compile(
    r"(?:(?P<y1>20\d{2})\s*年\s*)?(?P<m1>\d{1,2})\s*月\s*(?P<d1>\d{1,2})\s*日"
    r"|(?P<y2>20\d{2})/(?P<m2>\d{1,2})/(?P<d2>\d{1,2})"
    r"|(?<![\d/:])(?P<m3>\d{1,2})/(?P<d3>\d{1,2})(?![\d/:])"
    r"|(?<![\d月/第:])(?P<d4>\d{1,2})\s*日")


def _facility_dates(text: str) -> list[date]:
    """「12月9日（水曜日）、10日（木曜日）」「2027年1月9日」「2027/1/15、2/19」→ 日付の一覧（年なしは推定）。"""
    t = norm(text)
    out: list[date] = []
    year = month = None
    for m in _FAC_DATE.finditer(t):
        g = m.groupdict()
        y = g["y1"] or g["y2"]
        mo = g["m1"] or g["m2"] or g["m3"]
        d = g["d1"] or g["d2"] or g["d3"] or g["d4"]
        if y:
            year = int(y)
        if mo:
            month = int(mo)
        if month is None:
            continue
        try:
            if year and not mo and not y:
                dd = date(year, month, int(d))
            elif y:
                dd = date(year, month, int(d))
            elif year:
                dd = date(year + (1 if month < (out[-1].month if out else month) else 0), month, int(d))
            else:
                dd = _facility_year(month, int(d))
        except ValueError:
            dd = None
        if dd and dd not in out:
            out.append(dd)
            year = dd.year
    return out


def _fac_event(events, status, *, title, day_or_span, venue, url, source, start=None, end=None,
               image=None, description="", priority=2, address=""):
    span = day_or_span if isinstance(day_or_span, tuple) else (day_or_span, day_or_span)
    if span[1] > TODAY + timedelta(days=MAX_EVENT_DISPLAY_DAYS + 31):
        return  # 掲載期間（60日）より先は数えない
    before = status["accepted"]
    _append_direct_event(events, status, title=title, spans=[span], venue=venue, url=url, source=source,
                         start_time=start, end_time=end, description=description or title,
                         image_url=image, priority=priority, address_hint=address, category=FACILITY_CATEGORY,
                         keep_room=True)
    return status["accepted"] > before


# --- グリーンパレス（WordPress The Events Calendar の REST API ＋ 催事案内ページ） -------------------
GREEN_PALACE_BASE = "https://www.green-palace.jp"
GREEN_PALACE_SKIP_CATEGORIES = {"休館", "休館日"}


def green_palace_info_cards(html: str) -> list[dict[str, Any]]:
    """催事案内（/event-info/）のカード: 題名・部屋・日時欄・画像・説明。"""
    soup = BeautifulSoup(html, "html.parser")
    cards = []
    for anchor in soup.select('p.anchor[id^="event-info-"]'):
        body = anchor.find_next_sibling()
        if not body:
            continue
        info = body.find_next_sibling()
        h = body.find(["h4", "h3"])
        if not h:
            continue
        title = norm(h.get_text(" ", strip=True))
        room = ""
        for s in body.stripped_strings:
            s = norm(s)
            if s and s != title:
                room = s if re.search(r"階|ロビー|ホール|室", s) and len(s) <= 20 else ""
                break
        img = body.find("img", src=re.compile(r"/uploads/"))
        desc = norm(" ".join(x for x in body.stripped_strings if norm(x) not in (title, room)))
        info_text = "\n".join(norm(x) for x in info.stripped_strings) if info else ""
        cards.append({"title": title, "room": room, "info": info_text,
                      "image": urljoin(GREEN_PALACE_BASE + "/", img["src"]) if img else None,
                      "description": desc[:600], "url": f"{GREEN_PALACE_BASE}/event-info/#{anchor['id']}"})
    return cards


def _info_value(info: str, *labels: str) -> str:
    lines = [x for x in info.split("\n") if x]
    for i, line in enumerate(lines):
        if line in labels and i + 1 < len(lines):
            return lines[i + 1]
        for lb in labels:
            if line.startswith(lb + "：") or line.startswith(lb + ":"):
                return line[len(lb) + 1:]
    return ""


def green_palace_card_spans(info: str) -> tuple[list[tuple[date, date]], str | None, str | None]:
    """「2026.12.15（火）～12.17（木） 10:00～17:00」「12月25日（金）まで」「2026.12.20（日）12:00～12:45」。"""
    when = _info_value(info, "日時", "期間")
    if not when:
        return [], None, None
    t = norm(when)
    start, end = _facility_times(t)
    m = re.search(r"(20\d{2})\.(\d{1,2})\.(\d{1,2})(?:\s*\([^)]*\))?(?:\s*[～〜~-]\s*(?:(\d{1,2})\.)?(\d{1,2}))?", t)
    if m:
        y = int(m.group(1)); a = date(y, int(m.group(2)), int(m.group(3)))
        if m.group(5):
            mo2 = int(m.group(4) or m.group(2)); b = date(y + (1 if mo2 < a.month else 0), mo2, int(m.group(5)))
            return [(a, b)], start, end
        return [(a, a)], start, end
    m = re.search(r"(\d{1,2})月(\d{1,2})日[^～〜~]*まで", t)
    if m:                                         # 「12月25日（金）まで」: 開始日は書かれていない → 今日から
        b = _facility_year(int(m.group(1)), int(m.group(2)))
        return ([(TODAY, b)] if b and b >= TODAY else []), None, None
    days = _facility_dates(t)
    return [(d, d) for d in days], start, end


def parse_green_palace(months: int = 3) -> tuple[list[Event], dict[str, Any]]:
    name = "グリーンパレス"
    status = _status_for_direct_source(name, GREEN_PALACE_BASE + "/events/month/")
    events: list[Event] = []
    cards: list[dict[str, Any]] = []
    html, meta = fetch_text(GREEN_PALACE_BASE + "/event-info/", timeout=18)
    status["event_info_page"] = {k: meta.get(k) for k in ("http_status", "error")}
    if html:
        cards = green_palace_info_cards(html)
    used_cards: set[str] = set()
    end = TODAY + timedelta(days=MAX_EVENT_DISPLAY_DAYS)
    page, api_ok = 1, False
    while page <= 6:
        body, meta = fetch_text(GREEN_PALACE_BASE + "/wp-json/tribe/events/v1/events",
                                params={"start_date": TODAY.isoformat(), "end_date": end.isoformat(),
                                        "per_page": 50, "page": page}, timeout=18)
        status.setdefault("api_pages", []).append({k: meta.get(k) for k in ("http_status", "error")})
        try:
            data = json.loads(body or "")
        except ValueError:
            break
        api_ok = True
        for item in data.get("events") or []:
            cats = {norm(c.get("name")) for c in item.get("categories") or []}
            title = norm(BeautifulSoup(item.get("title") or "", "html.parser").get_text())
            if cats & GREEN_PALACE_SKIP_CATEGORIES or re.search(r"休館|開館\d", title):
                _record_rejection(status, "closed_day", title)
                continue
            try:
                sd = datetime.fromisoformat(item["start_date"]); ed = datetime.fromisoformat(item["end_date"])
            except (KeyError, ValueError):
                _record_rejection(status, "no_event_date", title)
                continue
            all_day = bool(item.get("all_day"))
            card = next((c for c in cards if _title_fingerprint(c["title"]) and
                         (_title_fingerprint(title) in _title_fingerprint(c["title"])
                          or _title_fingerprint(c["title"]) in _title_fingerprint(title))), None)
            if card:
                used_cards.add(card["title"])
            desc = norm(BeautifulSoup(item.get("description") or "", "html.parser").get_text(" "))
            image = (item.get("image") or {}).get("url") if isinstance(item.get("image"), dict) else None
            venue = "グリーンパレス" + (" " + card["room"] if card and card.get("room") else "")
            st = None if all_day else sd.strftime("%H:%M")
            et = None if all_day else ed.strftime("%H:%M")
            _fac_event(events, status, title=title, day_or_span=(sd.date(), ed.date() if not all_day else (ed - timedelta(seconds=1)).date()),
                       venue=venue, url=item.get("url") or status["url"], source=name, start=st, end=et,
                       image=image or (card or {}).get("image"), description=desc or (card or {}).get("description", ""))
        if not data.get("next_rest_url"):
            break
        page += 1
    status["api_ok"] = api_ok
    # 催事案内にだけある催し（ロビーのクリスマスツリー展示等）
    for card in cards:
        if card["title"] in used_cards:
            continue
        spans, st, et = green_palace_card_spans(card["info"])
        if not spans:
            _record_rejection(status, "no_event_date", card["title"])
            continue
        if re.search(r"終了しました", card["description"]) and spans[-1][1] < TODAY:
            continue
        for span in spans:
            _fac_event(events, status, title=card["title"], day_or_span=span,
                       venue="グリーンパレス" + (" " + card["room"] if card.get("room") else ""),
                       url=card["url"], source=name, start=st, end=et, image=card["image"],
                       description=card["description"])
    status["status"] = "ok" if events else ("fetch_failed" if not api_ok and not cards else "zero_valid_events")
    return events, status


# --- しのざき文化プラザ（月ごとの表 /event/YYYY-MM-01 ＋ 詳細ページ） -----------------------------
SHINOZAKI_BASE = "https://www.shinozaki-bunkaplaza.com"


def shinozaki_month_rows(html: str, year: int, month: int) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        th = tr.find("th")
        m = re.match(r"\s*(\d{1,2})", th.get_text() if th else "")
        if not m:
            continue
        for li in tr.find_all("li"):
            a = li.find("a", href=True)
            if not a:
                continue
            cat = norm(li.find("span").get_text()) if li.find("span") else ""
            rows.append({"date": date(year, month, int(m.group(1))), "title": norm(a.get_text(" ", strip=True)),
                         "category": cat, "url": urljoin(SHINOZAKI_BASE + "/", a["href"])})
    return rows


def shinozaki_detail(html: str) -> dict[str, Any]:
    """詳細ページの本文から 日時/開講時間/会場 と、全日程（連続講座）・日ごとの例外時刻を読む。"""
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "header", "footer", "script", "style", "form"]):
        el.decompose()
    pairs = {}
    for tr in soup.find_all("tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            pairs[norm(th.get_text())] = norm(td.get_text(" ", strip=True))
    text = "\n".join(norm(x) for x in soup.stripped_strings)
    when = next((pairs[k] for k in pairs if re.search(r"開講時間|開催時間|^時間|日時", k)), "")
    if not when:
        m = re.search(r"(?:日時|開催時間|時間)\s*[：:]?\s*([^\n]{3,60})", text)
        when = m.group(1) if m else ""
    start, end = _facility_times(re.split(r"※", when)[0])
    dates = _facility_dates(pairs.get("開講日") or pairs.get("開催日") or "")
    exceptions = {}
    for m in re.finditer(r"(?:(20\d{2})年\s*)?(\d{1,2})月\s*(\d{1,2})日[^\n]{0,8}?のみ[、,]\s*([^\n※]{5,30})", norm(when + " " + text)):
        d = _facility_year(int(m.group(2)), int(m.group(3))) if not m.group(1) else date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            exceptions[d] = _facility_times(m.group(4))
    venue = pairs.get("会場", "")
    venue = re.split(r"[（(]", venue)[0].strip()
    img = soup.find("img", src=re.compile(r"/storage/"))
    og = soup.find("meta", property="og:image")
    desc = norm(" ".join(x for x in text.split("\n")[:60]))
    return {"start": start, "end": end, "dates": dates, "exceptions": exceptions, "venue": venue,
            "image": urljoin(SHINOZAKI_BASE + "/", img["src"]) if img else None, "description": desc[:1500],
            "og_image": og.get("content") if og else None}


def parse_shinozaki_bunka_plaza(months: int = 3) -> tuple[list[Event], dict[str, Any]]:
    name = "しのざき文化プラザ"
    status = _status_for_direct_source(name, SHINOZAKI_BASE + "/event")
    events: list[Event] = []
    rows: list[dict[str, Any]] = []
    for offset in range(months):
        y, m = TODAY.year + (TODAY.month - 1 + offset) // 12, (TODAY.month - 1 + offset) % 12 + 1
        html, meta = fetch_text(f"{SHINOZAKI_BASE}/event/{y}-{m:02d}-01", timeout=18)
        status.setdefault("month_checks", []).append({"month": f"{y}-{m:02d}", **{k: meta.get(k) for k in ("http_status", "error")}})
        if html:
            rows.extend(shinozaki_month_rows(html, y, m))
    status["candidate_links"] = len(rows)
    details: dict[str, dict[str, Any]] = {}
    for url in dict.fromkeys(r["url"] for r in rows if "休館" not in r["title"]):
        html, _meta = fetch_text(url, timeout=15)
        if html:
            details[url] = shinozaki_detail(html)
            status["detail_success"] += 1
    done: set[tuple[str, date]] = set()
    for r in rows:
        if "休館" in r["title"]:
            continue
        d = details.get(r["url"], {})
        days = [r["date"]]
        if r["date"] in (d.get("dates") or []):
            days = d["dates"]                     # 連続講座: 一覧には初日しか出ない
        for day in days:
            if (r["url"], day) in done:
                continue
            done.add((r["url"], day))
            st, et = (d.get("exceptions") or {}).get(day) or (d.get("start"), d.get("end"))
            room = d.get("venue") or ""
            venue = room if "しのざき文化プラザ" in room else ("しのざき文化プラザ " + room if room else "しのざき文化プラザ")
            _fac_event(events, status, title=r["title"], day_or_span=day, venue=venue, url=r["url"], source=name,
                       start=st, end=et, image=d.get("image"), description=d.get("description", ""))
    status["status"] = "ok" if events else ("fetch_failed" if not rows else "zero_valid_events")
    return events, status


# --- ひらい圓藏亭（区のページ: 月ごとの見出し → 催し名 → 日時の段落） -------------------------------
ENZOTEI_URL = "https://www.city.edogawa.tokyo.jp/e026/sports/bunka/hirai_enzotei/event.html"


def enzotei_items(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    root = soup.find(id="tmp_contents") or soup
    items, cur = [], None
    for el in root.find_all(["h3", "h4", "p", "ul"]):
        if el.name == "h3":
            cur = None
            continue
        if el.name == "h4":
            cur = {"title": norm(el.get_text(" ", strip=True)), "lines": []}
            items.append(cur)
            continue
        if cur is None:
            continue
        for br in el.find_all("br"):
            br.replace_with("\n")
        for li in (el.find_all("li") or [el]):
            cur["lines"].extend(norm(x) for x in li.get_text("\n").split("\n") if norm(x))
    return items


def enzotei_sessions(lines: list[str]) -> list[tuple[date, str | None, str | None]]:
    """日時の行（または【水曜日の開催】の下の「時刻行」＋「日付行」）から (日, 開始, 終了)。申込・費用行は読まない。"""
    sessions, cur_time = [], (None, None)
    for line in lines:
        if re.match(r"(申込|費用|出演|講師|対象|演目|定員)\s*[：:]", line):
            continue
        body = re.sub(r"^日時\s*[：:]", "", line)
        has_date = re.search(r"\d{1,2}月\d{1,2}日", body)
        times = _facility_times(body)
        if not has_date:
            if times[0]:
                cur_time = times
            if line.startswith("【"):
                cur_time = (None, None)
            continue
        st, et = times if times[0] else cur_time
        for d in _facility_dates(body):
            sessions.append((d, st, et))
    return sessions


def parse_hirai_enzotei() -> tuple[list[Event], dict[str, Any]]:
    name = "ひらい圓藏亭"
    status = _status_for_direct_source(name, ENZOTEI_URL)
    events: list[Event] = []
    html, meta = fetch_text(ENZOTEI_URL, timeout=18)
    status["http"] = {k: meta.get(k) for k in ("http_status", "error")}
    if not html:
        return events, status
    items = enzotei_items(html)
    status["candidate_links"] = len(items)
    for it in items:
        sessions = enzotei_sessions(it["lines"])
        if not sessions:
            _record_rejection(status, "no_event_date", it["title"])
        desc = " / ".join(x for x in it["lines"] if not x.startswith("申込"))[:600]
        for day, st, et in sessions:
            _fac_event(events, status, title=it["title"], day_or_span=day, venue="ひらい圓藏亭", url=ENZOTEI_URL,
                       source=name, start=st, end=et, description=desc)
    status["status"] = "ok" if events else "zero_valid_events"
    return events, status


# --- 江戸川区文化スポーツプラザ（events.html の 【日 時】【場 所】） ---------------------------------
CSP_URL = "https://culture-sports-plaza.jp/events.html"


def csp_items(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for h in soup.select('h2[id^="E"]'):
        box = h.find_next_sibling()
        if not box:
            continue
        p = box.find("p")
        if p:
            for br in p.find_all("br"):
                br.replace_with("\n")
        lines = [norm(x) for x in (p.get_text("\n") if p else "").split("\n") if norm(x)]
        img = box.find("img", src=True)
        out.append({"id": h.get("id"), "title": norm(h.get_text(" ", strip=True)), "lines": lines,
                    "image": urljoin(CSP_URL, img["src"]) if img else None,
                    "description": norm(box.get_text(" ", strip=True))[:600]})
    return out


def csp_sessions(lines: list[str]) -> tuple[list[tuple[date, str | None, str | None]], str]:
    when, place, sessions = [], "", []
    in_when = False
    for line in lines:
        key = re.match(r"【\s*([^】]+?)\s*】\s*(.*)", line)
        if key:
            label = re.sub(r"\s", "", key.group(1))
            in_when = label == "日時"
            if in_when:
                when.append(key.group(2))
            elif label == "場所":
                place = re.split(r"※", key.group(2))[0].strip()
            continue
        if in_when:
            when.append(line)
    base = (None, None)
    for part in when:
        # 「11月18日（水）14:00～15:00 12月14日（月）15:30～16:30」: 日付ごとに区切って時刻を読む
        chunks = re.split(r"(?<!\d)(?=\d{1,2}月\d{1,2}日)", part)
        for ch in chunks:
            ds = _facility_dates(ch) if re.match(r"\d{1,2}月", ch) else []
            t = _facility_times(re.sub(r"[①②③④⑤]", "", ch))
            if ds:
                if t[0]:
                    base = t
                for d in ds:
                    sessions.append((d, *(t if t[0] else base)))
            elif re.search(r"実施予定\s*\(", ch):         # ※毎月第三金曜日に実施予定(2027/1/15、2/19、3/19)
                inner = re.search(r"\(([^)]*)\)", ch).group(1)
                for d in _facility_dates(inner.replace("/", "/")):
                    sessions.append((d, *base))
    return sessions, place


def parse_culture_sports_plaza() -> tuple[list[Event], dict[str, Any]]:
    name = "文化スポーツプラザ"
    status = _status_for_direct_source(name, CSP_URL)
    events: list[Event] = []
    html, meta = fetch_text(CSP_URL, timeout=18)
    status["http"] = {k: meta.get(k) for k in ("http_status", "error")}
    if not html:
        return events, status
    items = csp_items(html)
    status["candidate_links"] = len(items)
    for it in items:
        sessions, place = csp_sessions(it["lines"])
        if not sessions:
            _record_rejection(status, "no_event_date_or_weekly", it["title"])   # 毎週の一般公開・募集は載せない
            continue
        venue = "江戸川区文化スポーツプラザ" + (" " + place if place else "")
        for day, st, et in sessions:
            _fac_event(events, status, title=it["title"], day_or_span=day, venue=venue,
                       url=f"{CSP_URL}#{it['id']}", source=name, start=st, end=et, image=it["image"],
                       description=it["description"])
    status["status"] = "ok" if events else "zero_valid_events"
    return events, status


# --- タワーホール船堀の主催公演（/eventlist/）。催事予定（/events/list/）は従来の取得元で読む ------------
TOWERHALL_SHUSAI_URL = "https://www.towerhall.jp/eventlist/"


def towerhall_shusai_items(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for box in soup.select(".typebox"):
        h = box.find("h4")
        if not h:
            continue
        text = "\n".join(norm(x) for x in box.stripped_strings)
        when = re.search(r"(?:開催日時|日時)\s*[/／:：]\s*([^\n]+)", text)
        times = re.search(r"開演\s*[/／:：]?\s*(\d{1,2}:\d{2})", text)
        hall = re.search(r"会場\s*[/／:：]\s*([^\n]+)", text)
        img = box.find("img", src=True)
        out.append({"title": norm(h.get_text(" ", strip=True)), "ended": "終了しました" in text,
                    "when": when.group(1) if when else "", "start": times.group(1) if times else None,
                    "hall": hall.group(1) if hall else "", "text": text[:800],
                    "image": urljoin(TOWERHALL_SHUSAI_URL, img["src"]) if img else None})
    return out


def parse_towerhall_shusai() -> tuple[list[Event], dict[str, Any]]:
    name = "タワーホール船堀・主催公演"
    status = _status_for_direct_source(name, TOWERHALL_SHUSAI_URL)
    events: list[Event] = []
    html, meta = fetch_text(TOWERHALL_SHUSAI_URL, timeout=18)
    status["http"] = {k: meta.get(k) for k in ("http_status", "error")}
    if not html:
        return events, status
    items = towerhall_shusai_items(html)
    status["candidate_links"] = len(items)
    for it in items:
        if it["ended"]:
            _record_rejection(status, "ended", it["title"])
            continue
        spans = parse_date_spans(it["when"], require_year=True)
        if not spans:
            _record_rejection(status, "no_event_date", it["title"])
            continue
        hall = re.sub(r"^タワーホール船堀\s*", "", it["hall"])
        for span in spans:
            _fac_event(events, status, title=it["title"], day_or_span=span,
                       venue="タワーホール船堀" + (" " + re.sub(r"^\d+F\s*", "", hall) if hall else ""), url=TOWERHALL_SHUSAI_URL,
                       source=name, start=it["start"], image=it["image"], description=it["text"])
    status["status"] = "ok" if events else "zero_valid_events"
    return events, status


FACILITY_PARSERS = (parse_green_palace, parse_shinozaki_bunka_plaza, parse_hirai_enzotei,
                    parse_culture_sports_plaza, parse_towerhall_shusai)


LISTING_SOURCES = [
    {"name": "葛西海浜公園", "url": "https://kasaikaihinpark.com/event/", "default_venue": "葛西海浜公園", "category": "区内公共・公園", "priority": 2, "max_details": 80},
    {"name": "葛西臨海公園", "url": "https://www.tokyo-park.or.jp/park/kasairinkai/news/index.html", "default_venue": "葛西臨海公園", "category": "区内公共・公園", "priority": 2, "max_details": 80},
    {"name": "篠崎公園", "url": "https://www.tokyo-park.or.jp/park/shinozaki/news/index.html", "default_venue": "篠崎公園", "category": "区内公共・公園", "priority": 2, "max_details": 70},
    {"name": "大島小松川公園", "url": "https://www.tokyo-park.or.jp/park/ojima-komatsugawa/news/index.html", "default_venue": "大島小松川公園", "category": "区内公共・公園", "priority": 2, "max_details": 70},
    {"name": "魔法の文学館", "url": "https://kikismuseum.jp/category/event/", "default_venue": "魔法の文学館", "category": "区内公共・文化", "priority": 2, "max_details": 50},
    {"name": "タワーホール船堀", "url": "https://www.towerhall.jp/events/list/", "default_venue": "タワーホール船堀", "category": "区内公共・文化", "priority": 2, "max_details": 80,
     # 一覧の題名は「定期演奏会」等でイベント語を含まないことが多い。個別催事ページ(/event/tribe_events-NNNN/)は全件読む。
     "accept_all_detail_links": True, "link_pattern": r"/event/tribe_events-\d+"},
    {"name": "葛西臨海水族園", "url": "https://www.tokyo-zoo.net/zoo/kasai/", "default_venue": "葛西臨海水族園", "category": "区内公共・文化", "priority": 2, "max_details": 80},
    {"name": "江戸川レクリエーション公園", "url": "https://edogawa-recreation.com/event/", "default_venue": "総合レクリエーション公園サービスセンター", "category": "区内公共・公園", "priority": 2, "max_details": 100},
    {"name": "新川さくら館", "url": "https://sakurakan-edogawa.jp/topics/", "default_venue": "新川さくら館", "category": "区内公共・文化", "priority": 2, "max_details": 70},
    {"name": "江戸川まいぷれ", "url": "https://edogawa.mypl.net/event/", "default_venue": None, "category": "地域・まいぷれ", "priority": 4, "max_details": 120},
    {"name": "TRXフリーマーケット", "url": "https://trx.jp/", "default_venue": None, "category": "地域・フリーマーケット", "priority": 4, "max_details": 100},
]

SCHOOL_SOURCES = [
    ("都立江戸川高校", "https://www.metro.ed.jp/edogawa-h/news/index.html"),
    ("都立小松川高校", "https://www.metro.ed.jp/komatsugawa-h/news/index.html"),
    ("都立小岩高校", "https://www.metro.ed.jp/koiwa-h/news/index.html"),
    ("都立葛西南高校", "https://www.metro.ed.jp/kasaiminami-h/news/index.html"),
    ("都立紅葉川高校", "https://www.metro.ed.jp/momijigawa-h/news/index.html"),
    ("都立篠崎高校", "https://www.metro.ed.jp/shinozaki-h/news/index.html"),
]


_TSURUOKA_DATE = re.compile(
    r"(\d{1,2})月\s*(\d{1,2})日(?:\s*[（(]([月火水木金土日])[）)])?"
    r"(?:\s*[～〜~－-]\s*(?:(\d{1,2})月\s*)?(\d{1,2})日(?:\s*[（(]([月火水木金土日])[）)])?)?")


TSURUOKA_IMAGE_URL = "https://shulavan.github.io/img/tsuruokabussan.jpg?v=20261208"   # 物産展会場の写真（利用者提供・2026-12-08差し替え。?v= はカレンダーアプリの画像キャッシュ更新用）


def tsuruoka_row_span(date_text: str, fiscal_year: int) -> tuple[date, date] | None:
    """「12月15日(火)～17日(木)」のような年なしの日付を、年度（4月始まり）と曜日から日付にする。"""
    m = _TSURUOKA_DATE.search(norm(date_text))
    if not m:
        return None
    month1, day1, wd1, month2, day2, wd2 = m.groups()

    def resolve(month: int, day: int, weekday: str | None) -> date | None:
        base = fiscal_year if month >= 4 else fiscal_year + 1
        for year in (base, base - 1, base + 1):          # 曜日が合う年を選ぶ（年度の読み違い対策）
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if not weekday or "月火水木金土日"[candidate.weekday()] == weekday:
                return candidate
        return None

    start = resolve(int(month1), int(day1), wd1)
    end = start
    if day2:
        end = resolve(int(month2 or month1), int(day2), wd2)
    if not start or not end or end < start:
        return None
    return start, end


def _tsuruoka_table_events(soup: BeautifulSoup, url: str, status: dict[str, Any]) -> list[Event]:
    """鶴岡市東京事務所の「イベント開催日のお知らせ」表（開催日｜イベント名｜場所）から区内会場の催しを抽出する。"""
    page_text = norm(soup.get_text(" ", strip=True))
    fy_match = re.search(r"令和\s*(\d+)\s*年度", page_text)
    fiscal_year = 2018 + int(fy_match.group(1)) if fy_match else (TODAY.year if TODAY.month >= 4 else TODAY.year - 1)
    out: list[Event] = []
    seen: set[tuple] = set()
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["td"])
        if len(cells) < 3:
            continue
        date_text, name_text, place_text = (norm(c.get_text(" / ", strip=True)) for c in cells[:3])
        span = tsuruoka_row_span(date_text, fiscal_year)
        if not span or not name_text or not place_text:
            continue
        status["candidate_blocks"] += 1
        reg = lookup_venue(place_text)
        if not reg and "船堀駅" in place_text:
            reg = lookup_venue("船堀駅 北口広場")          # 「船堀駅 TOKIビル前広場」等は北口広場の位置で代用（題名には実際の場所名を残す）
        if not reg and "西葛西駅" in place_text:
            reg = lookup_venue("西葛西駅 南口広場")
        if not reg:
            status["rejected"]["venue_not_registered"] = status["rejected"].get("venue_not_registered", 0) + 1
            continue
        names = [x.strip() for x in name_text.split(" / ") if x.strip()]
        head = names[0]
        if "観光物産展" in head:
            head = "鶴岡市 観光物産展" + ("・" + "・".join(names[1:]) if len(names) > 1 else "")
        elif not head.startswith("鶴岡"):
            head = "鶴岡市 " + head
        title = f"{head}（{place_text}）"
        fingerprint = (span, place_text, name_text)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        ev = make_event(title, span, reg.get("name", place_text), reg.get("address", ""), url,
                        "鶴岡市公式・江戸川区内会場", category="友好都市・物産展", image_url=TSURUOKA_IMAGE_URL, priority=4,
                        description="鶴岡市（江戸川区の友好都市）の催し。予定は変更・中止する場合があります。")
        if ev:
            out.append(ev)
            status["accepted"] += 1
        else:
            reason = diagnose_rejection(title, span, reg.get("name", place_text), reg.get("address", ""), url)
            status["rejected"][reason] = status["rejected"].get(reason, 0) + 1
    return out


def parse_tsuruoka_source() -> tuple[list[Event], dict[str, Any]]:
    """鶴岡市ページから、江戸川区内の会場で行う物産展・まつりを抽出（開催日表を優先、無ければ本文から）。"""
    url = "https://www.city.tsuruoka.lg.jp/kanko/kankou-sonota/tokyo01.html"
    html, meta = fetch_text(url, timeout=18)
    status = {"name": "鶴岡市・江戸川区内物産展", **meta, "status": "failed",
              "candidate_blocks": 0, "accepted": 0, "rejected": {}}
    if not html:
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    base_title = norm(h1.get_text(" ", strip=True)) if h1 else "鶴岡市観光物産展"
    # 鶴岡市ページの og:image はXなどの共通アイコン（tw.gif）で物産展固有の画像ではない。利用者撮影の写真を使う（v3.2.28）。
    image_url = TSURUOKA_IMAGE_URL
    out: list[Event] = _tsuruoka_table_events(soup, url, status)
    if status["candidate_blocks"]:
        status["status"] = "ok" if out else "zero_valid_events"
        return out, status
    seen: set[tuple[str, str]] = set()
    for block in soup.find_all(["tr", "li", "p", "div", "section"]):
        text = norm(block.get_text(" ", strip=True))
        if not text or len(text) > 400:
            continue
        has_nishikasai = "西葛西" in text
        has_funabori = "船堀" in text
        if has_nishikasai == has_funabori:
            continue
        venue = "西葛西駅 南口広場" if has_nishikasai else "船堀駅 北口広場"
        spans = parse_date_spans(text)
        if not spans:
            continue
        status["candidate_blocks"] += 1
        reg = lookup_venue(venue)
        if not reg:
            status["rejected"]["venue_not_registered"] = status["rejected"].get("venue_not_registered", 0) + 1
            continue
        was_multi_day_or_multi_date = len(spans) > 1 or any(a != b for a, b in spans)
        spans = expand_recurring_spans(text, spans)
        for span in spans:
            fingerprint = (venue, f"{span[0]}_{span[1]}")
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            display_base_title = base_title
            if "観光物産展" not in display_base_title:
                display_base_title = f"鶴岡市 観光物産展"
            title = f"{display_base_title}（{venue}）"
            ev = make_event(title, span, venue, reg.get("address", ""), url,
                            "鶴岡市公式・江戸川区内会場", category="友好都市・物産展",
                            image_url=image_url, priority=(9 if len(spans) > 1 or was_multi_day_or_multi_date else 4))
            if ev:
                out.append(ev); status["accepted"] += 1
    status["status"] = "ok" if out else ("no_event_candidates" if not status["candidate_blocks"] else "zero_valid_events")
    return out, status



ARIO_KASAI = {"name": "アリオ葛西", "url": "https://kasai.ario.jp/event/", "venue": "アリオ葛西",
              "address": "東京都江戸川区東葛西9-3-3", "category": "商業施設", "priority": 8, "max_details": 40}
# セール・ポイント・クーポン等、来場して参加する催しではない告知（一覧のカテゴリ・題名で判定）。
ARIO_NON_EVENT = re.compile(r"キャンペーン$|^キャンペーン|請求時|%\s*OFF|％\s*OFF|ポイント|クーポン|抽選|くじ|プレゼント|セール|"
                            r"開催告知|割引|おトク|お得|nanaco|LINE|公式SNS|新店|オープン|が更新|サイト「", re.I)


def ario_schedule(html: str, page_url: str) -> dict[str, Any]:
    """アリオ葛西のイベント詳細（.schedule の 日程/時間/場所、og:image）を読む。"""
    soup = BeautifulSoup(html, "html.parser")
    rows: dict[str, str] = {}
    for div in soup.select(".schedule > div"):
        head, text = div.find(class_="heading"), div.find(class_="text")
        if head and text:
            rows[norm(head.get_text(" ", strip=True))] = norm(text.get_text(" ", strip=True))
    title_node = soup.find(class_="titles")
    title_el = title_node.find(class_="title") if title_node else None
    title = norm(title_el.get_text(" ", strip=True)) if title_el else ""
    if not title and soup.title:
        title = norm(re.split(r"[｜|]", soup.title.get_text(" ", strip=True))[0])
    og = soup.find("meta", property="og:image")
    image = urljoin(page_url, og["content"].strip()) if og and og.get("content") else None
    spans: list[tuple[date, date]] = []
    for m in re.finditer(r"(20\d{2})/(\d{1,2})/(\d{1,2})(?:\s*\([^)]*\))?(?:\s*[〜～~-]\s*(20\d{2})/(\d{1,2})/(\d{1,2}))?",
                         rows.get("日程", "")):
        try:
            a = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            b = date(int(m.group(4)), int(m.group(5)), int(m.group(6))) if m.group(4) else a
        except ValueError:
            continue
        if b >= a:
            spans.append((a, b))
    time_text = rows.get("時間", "")
    start, end = parse_time_range(time_text)
    if not start:
        mt = re.search(r"(\d{1,2}):(\d{2})", time_text)    # 「①11:00～ ②14:00～」は最初の回の開始だけ
        if mt:
            start = f"{int(mt.group(1)):02d}:{mt.group(2)}"
    body = soup.find(class_="schedule-block")
    desc_node = body.find_previous("div") if body else None
    description = norm(desc_node.get_text(" ", strip=True))[:600] if desc_node else ""
    return {"title": title, "spans": spans, "start_time": start, "end_time": end, "place": rows.get("場所", ""),
            "image_url": None if is_site_chrome_image(image) else image, "description": description,
            "has_schedule": bool(rows)}


def parse_ario_kasai() -> tuple[list[Event], dict[str, Any]]:
    """アリオ葛西のイベント一覧→詳細ページ（v3.2.28）。

    一覧の日付は「12/05(土)」と年が無いが、詳細ページの「日程」は「2026/12/05(土)」と年付きで書かれている。
    リンク・画像は各イベントの詳細ページ（/event/<ID>/）とその og:image を使う。
    """
    cfg = ARIO_KASAI
    html, meta = fetch_text(cfg["url"], timeout=18)
    status = {"name": cfg["name"], **meta, "status": "failed", "candidate_links": 0, "detail_success": 0,
              "accepted": 0, "rejected": {}, "skipped_non_event": []}
    if not html:
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        url = urljoin(cfg["url"], a["href"].strip())
        m = re.search(r"/event/(\d{6,})/?$", urlparse(url).path)
        if not m or m.group(1) in seen:
            continue
        li = a.find_parent("li") or a
        heading = li.find(class_="heading")
        category = norm(heading.get_text(" ", strip=True)) if heading else ""
        title_el = li.find(class_="title")
        if title_el:
            title = norm(title_el.get_text(" ", strip=True))
        else:   # 題名の要素が無い版: 「見る・作る・買う 12/05(土) ふれあいフェスタ」からカテゴリと日付を外す
            title = norm(a.get_text(" ", strip=True))
            if category and title.startswith(category):
                title = title[len(category):].strip()
            title = re.sub(r"^(?:(?:\d{1,2}/\d{1,2}\s*\([^)]*\)|毎月[^ ]*|〜|～|、)\s*)+", "", title).strip()
        if not title or not heading:
            continue                                    # 一覧上部のバナー（画像だけのリンク）は一覧本体の行で拾う
        seen.add(m.group(1))
        if ARIO_NON_EVENT.search(category) or ARIO_NON_EVENT.search(title) or "毎月" in norm(a.get_text(" ", strip=True)):
            if len(status["skipped_non_event"]) < 15:
                status["skipped_non_event"].append(title[:40])
            continue
        items.append({"url": url.rstrip("/") + "/", "title": title, "category": category})
    status["candidate_links"] = len(items)
    items = items[: cfg["max_details"]]
    events: list[Event] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        pages = list(pool.map(lambda it: fetch_text(it["url"], timeout=15)[0], items))
    for item, page in zip(items, pages):
        if not page:
            _record_rejection(status, "detail_fetch_failed", item["title"])
            continue
        d = ario_schedule(page, item["url"])
        if d["has_schedule"]:
            status["detail_success"] += 1
        if not d["spans"]:
            _record_rejection(status, "no_event_date", item["title"])
            continue
        title = d["title"] or item["title"]
        place = d["place"]
        venue = f"{cfg['venue']} {place}".strip() if place and cfg["venue"] not in place else (place or cfg["venue"])
        for span in d["spans"]:
            if span[1] < TODAY:
                _record_rejection(status, "past_event", title)
                continue
            ev = make_event(title, span, venue, cfg["address"], item["url"], cfg["name"], category=cfg["category"],
                            default_venue=cfg["venue"], start_time=d["start_time"], end_time=d["end_time"],
                            image_url=d["image_url"], priority=cfg["priority"],
                            description=(d["description"] or title)[:2000])
            if ev:
                events.append(ev)
                status["accepted"] += 1
            else:
                _record_rejection(status, diagnose_rejection(title, span, venue, cfg["address"], item["url"]), title)
    status["status"] = "ok" if events else ("no_event_candidates" if not items else "zero_valid_events")
    return events, status


# ---- v3.2.28: スポーツ（えどりく開催分のみ）・映画（船堀シネパル） --------------------------------------
EDORIKU_NAMES = re.compile(r"えどりく|江戸川区陸上競技場|江戸川陸上競技場")
EDORIKU_VENUE = "江戸川区陸上競技場（スピアーズえどりくフィールド）"
EDORIKU_ADDRESS = "東京都江戸川区清新町2-1-1"


def _match_block_info(text: str) -> tuple[date | None, str | None]:
    """試合1件分の文字列から日付と開始時刻を読む（「2027 01.16 Sat / 14:30」「2027.01.16」「2027年1月16日」）。"""
    t = norm(text)
    m = (re.search(r"(20\d{2})\s*[./年]?\s*(\d{1,2})\s*[./月]\s*(\d{1,2})", t))
    if not m:
        return None, None
    try:
        day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, None
    times = [x for x in re.findall(r"(?<![\d.])((?:[01]?\d|2[0-3]):[0-5]\d)(?!\d)", t) if x not in ("00:00", "0:00")]
    kickoff = f"{int(times[0].split(':')[0]):02d}:{times[0].split(':')[1]}" if times else None
    if "未定" in t and not times:
        kickoff = None
    return day, kickoff


# リーグワンのチームロゴ画像名（teamIcon/team_ml/<slug>.png）→ チーム名。alt が空のページ向け。
LEAGUEONE_TEAM_SLUGS = {
    "bluerevs": "静岡ブルーレヴズ", "verblitz": "トヨタヴェルブリッツ", "steelers": "コベルコ神戸スティーラーズ",
    "dynaboars": "三菱重工相模原ダイナボアーズ", "wildknights": "埼玉パナソニックワイルドナイツ",
    "eagles": "横浜キヤノンイーグルス", "lupus": "東芝ブレイブルーパス東京", "bravelupus": "東芝ブレイブルーパス東京",
    "heat": "栃木ホンダヒート", "sungoliath": "東京サントリーサンゴリアス", "blackrams": "リコーブラックラムズ東京",
    "drocks": "浦安D-Rocks", "d-rocks": "浦安D-Rocks", "liners": "花園近鉄ライナーズ",
}


def _spears_opponent(block: Any) -> str:
    text = norm(block.get_text(" ", strip=True))
    for img in block.find_all("img"):
        label = norm(img.get("alt", "") or img.get("title", ""))
        if label and "スピアーズ" not in label and "クボタ" not in label and "ロゴ" not in label:
            return label
        slug = re.sub(r"\.(?:png|jpe?g|svg|gif|webp)$", "", str(img.get("src", "")).rsplit("/", 1)[-1].lower())
        for key, team in LEAGUEONE_TEAM_SLUGS.items():
            if key in slug:
                return team
    for team in dict.fromkeys(LEAGUEONE_TEAM_SLUGS.values()):
        if team in text:
            return team
    return ""


def parse_spears_edoriku() -> tuple[list[Event], dict[str, Any]]:
    """クボタスピアーズ船橋・東京ベイの試合日程から、えどりく（江戸川区陸上競技場）開催分だけを取る。"""
    name = "クボタスピアーズ（えどりく開催）"
    season = TODAY.year if TODAY.month >= 7 else TODAY.year - 1       # 2026-27シーズンのページは /calendar/2026/
    url = f"https://www.kubota-spears.com/calendar/{season}/"
    html, meta = fetch_text(url, timeout=18)
    status = {"name": name, "url": url, **meta, "status": "failed", "candidate_rows": 0, "accepted": 0, "rejected": {}}
    if not html:
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "script", "style"]):
        el.decompose()
    events: list[Event] = []
    seen: set[tuple[date, str | None]] = set()
    for hit in soup.find_all(string=EDORIKU_NAMES):
        node = hit.parent
        block = None
        for anc in [node] + list(node.parents):          # 日付を1つだけ含む最小の祖先＝試合1件分
            if getattr(anc, "name", None) in (None, "body", "html", "[document]"):
                break
            text = anc.get_text(" ", strip=True)
            dates = re.findall(r"20\d{2}\s*[./年]?\s*\d{1,2}\s*[./月]\s*\d{1,2}", norm(text))
            if len(dates) == 1:
                block = anc
            elif len(dates) > 1:
                break
        if block is None:
            _record_rejection(status, "match_block_not_found", norm(hit)[:40])
            continue
        status["candidate_rows"] += 1
        text = norm(block.get_text(" ", strip=True))
        day, kickoff = _match_block_info(text)
        if not day or (day, kickoff) in seen:
            continue
        seen.add((day, kickoff))
        opponent = _spears_opponent(block)
        league = "NTT ジャパンラグビー リーグワン" if "リーグワン" in text or "league-one" in str(block) else "ラグビー"
        title = f"クボタスピアーズ船橋・東京ベイ vs {opponent}" if opponent else "クボタスピアーズ船橋・東京ベイ ホームゲーム"
        if day < TODAY:
            _record_rejection(status, "past_event", title)
            continue
        ev = make_event(title, (day, day), EDORIKU_VENUE, EDORIKU_ADDRESS, url, name, category="スポーツ観戦",
                        default_venue="江戸川区陸上競技場", start_time=kickoff, end_time=None, priority=4,
                        description=f"{league}（キックオフ {kickoff or '時刻未定'}）。会場: スピアーズえどりくフィールド（江戸川区陸上競技場）")
        if ev:
            events.append(ev); status["accepted"] += 1
        else:
            _record_rejection(status, diagnose_rejection(title, (day, day), EDORIKU_VENUE, EDORIKU_ADDRESS, url), title)
    status["status"] = "ok" if events else ("no_event_candidates" if not status["candidate_rows"] else "zero_valid_events")
    return events, status


CINEPAL_URL = "https://www.towerhall.jp/movie/"
CINEPAL_VENUE = "船堀シネパル（タワーホール船堀）"


def parse_cinepal() -> tuple[list[Event], dict[str, Any]]:
    """船堀シネパルの上映作品。作品ごとに上映期間（【12月4日(金)～12月24日(木)】）の期間イベントを1件作り、
    上映時刻（①10時30分 ②13時40分…）は説明に入れる（毎日同じ時刻で上映回が複数あるため、日ごと・回ごとには分けない）。

    v3.2.31: 見出しで区切る方式では一部の作品しか取れなかったため、上映期間の文字列を起点に、
    直前の見出し＝作品名、期間の後ろ（次の見出しまで）＝上映時刻、直前の画像＝ポスター、として読む。
    """
    name = "船堀シネパル（映画）"
    html, meta = fetch_text(CINEPAL_URL, timeout=18)
    status = {"name": name, "url": CINEPAL_URL, **meta, "status": "failed", "candidate_rows": 0, "accepted": 0, "rejected": {}}
    if not html:
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style"]):
        el.decompose()
    period_re = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*[（(]\s*([月火水木金土日])[^）)]*[）)]\s*[～〜~ー－-]\s*"
                           r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日\s*[（(]\s*([月火水木金土日])")
    heading_names = ["h1", "h2", "h3", "h4", "h5"]
    events: list[Event] = []
    seen_titles: set[str] = set()
    for node in soup.find_all(string=lambda x: bool(x) and any(c in x for c in "～〜~ー－")):
        text = norm(node)
        m = period_re.search(text)
        if not m or "【" not in text + norm(getattr(node.parent, "get_text", lambda *a, **k: "")(" ")):
            continue
        head = node.find_previous(heading_names)
        if not head:
            continue
        title = norm(head.get_text(" ", strip=True))
        if not title or title in seen_titles:
            continue
        status["candidate_rows"] += 1
        mo1, d1, w1, mo2, d2, w2 = m.groups()
        y1 = year_from_weekday(int(mo1), int(d1), w1)
        y2 = year_from_weekday(int(mo2 or mo1), int(d2), w2)
        if not y1 or not y2:
            _record_rejection(status, "period_year_unknown", title)
            continue
        start, end = date(y1, int(mo1), int(d1)), date(y2, int(mo2 or mo1), int(d2))
        if end < start or end < TODAY:
            _record_rejection(status, "no_period_or_ended", title)
            continue
        seen_titles.add(title)
        # 期間の後ろ〜次の見出しまでの文字から上映時刻・上映時間を読む
        tail_parts, links = [], []
        for el in node.next_elements:
            if getattr(el, "name", None) in heading_names:
                break
            if getattr(el, "name", None) == "a" and el.get("href"):
                links.append((norm(el.get_text(" ", strip=True)), urljoin(CINEPAL_URL, el["href"])))
            elif isinstance(el, str):
                tail_parts.append(el)
                if len(tail_parts) > 400:
                    break
        tail = norm(" ".join(tail_parts))
        shows = list(dict.fromkeys(f"{int(h):02d}:{mi}" for h, mi in
                                   re.findall(r"(?<!\d)(\d{1,2})\s*時\s*(\d{2})\s*分", tail)))
        runtime = re.search(r"(?<![時\d])(\d{2,3})\s*分", tail)
        # ポスター: 作品名の見出し〜上映期間の間の画像。無ければ見出しの直前の画像（その間に別の見出しが無いもの）
        image = None
        for el in head.next_elements:
            if el is node:
                break
            if getattr(el, "name", None) == "img" and el.get("src") and not is_site_chrome_image(el["src"]):
                image = urljoin(CINEPAL_URL, el["src"])
                break
        if not image:
            prev = head.find_previous("img")
            if (prev and prev.get("src") and not is_site_chrome_image(prev["src"])
                    and prev.find_next(heading_names) is head):
                image = urljoin(CINEPAL_URL, prev["src"])
        official = next((u for label, u in links if "公式" in label), None)
        desc = "上映時刻: " + (" / ".join(shows) if shows else "公式ページをご確認ください")
        if runtime:
            desc += f"（上映時間 {runtime.group(1)}分）"
        desc += "\n上映時刻・期間は変更になる場合があります。タワーホール船堀の休館日（年末年始など）は上映がありません。"
        if official:
            desc += f"\n作品公式サイト: {official}"
        ev = make_event(title, (start, end), CINEPAL_VENUE, "", CINEPAL_URL, name, category="映画",
                        default_venue="タワーホール船堀", image_url=image, priority=5, description=desc)
        if ev:
            events.append(ev); status["accepted"] += 1
        else:
            _record_rejection(status, diagnose_rejection(title, (start, end), CINEPAL_VENUE, "", CINEPAL_URL), title)
    # v3.2.33: 実ページで3作品中1作品しか取れなかった（期間の文字が複数の要素に分かれている等）。
    # ページ全体の行から「【 期間 】」を探し、直前の見出し（h1〜h5の文字と一致する行）を作品名とする方式でも読む。
    full = BeautifulSoup(html, "html.parser")
    heading_texts = {norm(h.get_text(" ", strip=True)) for h in full.find_all(heading_names) if norm(h.get_text(" ", strip=True))}
    lines = [norm(x) for x in full.get_text("\n").split("\n") if norm(x)]
    joined = "\n".join(lines)
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos); pos += len(line) + 1
    status["period_texts"] = []
    for m in re.finditer(r"【\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*[（(]\s*([月火水木金土日])[^）)]*[）)]\s*[～〜~ー－-]\s*"
                         r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日\s*[（(]\s*([月火水木金土日])[^】]*】", joined):
        status["period_texts"].append(m.group(0).replace("\n", " ")[:40])
        idx = max(i for i, off in enumerate(offsets) if off <= m.start())
        title = next((lines[j] for j in range(idx - 1, max(-1, idx - 12), -1) if lines[j] in heading_texts), "")
        if not title or title in seen_titles or re.search(r"上映|スケジュール|作品|シネパル|映画", title) and len(title) <= 8:
            continue
        mo1, d1, w1, mo2, d2, w2 = m.groups()
        y1, y2 = year_from_weekday(int(mo1), int(d1), w1), year_from_weekday(int(mo2 or mo1), int(d2), w2)
        if not y1 or not y2:
            continue
        start, end = date(y1, int(mo1), int(d1)), date(y2, int(mo2 or mo1), int(d2))
        if end < start or end < TODAY:
            continue
        seen_titles.add(title)
        status["candidate_rows"] += 1
        tail = joined[m.end(): m.end() + 300]
        nxt = min([tail.find("\n" + h + "\n") for h in heading_texts if tail.find("\n" + h + "\n") > 0] or [len(tail)])
        tail = tail[:nxt]
        shows = list(dict.fromkeys(f"{int(h):02d}:{mi}" for h, mi in
                                   re.findall(r"(?<!\d)(\d{1,2})\s*時\s*(\d{2})\s*分", tail)))
        runtime = re.search(r"(?<![時\d])(\d{2,3})\s*分", tail)
        head = next((h for h in full.find_all(heading_names) if norm(h.get_text(" ", strip=True)) == title), None)
        image = None
        if head is not None:
            nxt_img, prev_img = head.find_next("img"), head.find_previous("img")
            if nxt_img and nxt_img.get("src") and not is_site_chrome_image(nxt_img["src"]) and nxt_img.find_previous(heading_names) is head:
                image = urljoin(CINEPAL_URL, nxt_img["src"])
            elif prev_img and prev_img.get("src") and not is_site_chrome_image(prev_img["src"]) and prev_img.find_next(heading_names) is head:
                image = urljoin(CINEPAL_URL, prev_img["src"])
        desc = "上映時刻: " + (" / ".join(shows) if shows else "公式ページをご確認ください")
        if runtime:
            desc += f"（上映時間 {runtime.group(1)}分）"
        desc += "\n上映時刻・期間は変更になる場合があります。タワーホール船堀の休館日（年末年始など）は上映がありません。"
        ev = make_event(title, (start, end), CINEPAL_VENUE, "", CINEPAL_URL, name, category="映画",
                        default_venue="タワーホール船堀", image_url=image, priority=5, description=desc)
        if ev:
            events.append(ev); status["accepted"] += 1
        else:
            _record_rejection(status, diagnose_rejection(title, (start, end), CINEPAL_VENUE, "", CINEPAL_URL), title)
    status["films"] = sorted(seen_titles)
    status["status"] = "ok" if events else ("no_event_candidates" if not status["candidate_rows"] else "zero_valid_events")
    return events, status


KASAI_POLICE = ("葛西警察署", "東京都江戸川区東葛西6-39-1")
# スピアーズの月間スケジュールで「江戸川区内の行事」とみなす語（会場が書かれていないため、主催の署・施設の所在地を地図位置にする）
SPEARS_WARD_EVENT_PLACES = [
    (re.compile(r"葛西警察署"), KASAI_POLICE),
    (re.compile(r"小岩警察署"), ("小岩警察署", "東京都江戸川区東小岩6-9-17")),
    (re.compile(r"小松川警察署"), None),            # 所在地未確認のため会場不明として扱う
    (re.compile(r"えどりく|江戸川区陸上競技場"), (EDORIKU_VENUE, EDORIKU_ADDRESS)),
    (re.compile(r"アリオ葛西"), ("アリオ葛西", "東京都江戸川区東葛西9-3-3")),
    (re.compile(r"江戸川区役所|江戸川区総合体育館"), None),
]


def parse_spears_schedule() -> tuple[list[Event], dict[str, Any]]:
    """クボタスピアーズの月間スケジュール（/schedule/index.php・/schedule/YYYYMM.php）から、
    江戸川区内の行事（EVENT欄。例: 12/18 葛西警察署防犯イベント）を取る。アカデミー・トレーニング・誕生日は対象外。"""
    name = "クボタスピアーズ（区内イベント）"
    status = {"name": name, "status": "failed", "candidate_rows": 0, "accepted": 0, "rejected": {}, "pages": []}
    events: list[Event] = []
    pages = ["https://www.kubota-spears.com/schedule/index.php"]
    nxt = (TODAY.replace(day=1) + timedelta(days=32)).replace(day=1)
    pages.append(f"https://www.kubota-spears.com/schedule/{nxt.year}{nxt.month:02d}.php")
    for page in pages:
        html, meta = fetch_text(page, timeout=18)
        status["pages"].append({"url": page, **meta})
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")
        heading = norm(soup.get_text(" ", strip=True)[:3000])
        ym = re.search(r"(20\d{2})\s*[年./]\s*(\d{1,2})\s*月?", heading)
        year, month = (int(ym.group(1)), int(ym.group(2))) if ym else (
            (TODAY.year, TODAY.month) if page.endswith("index.php") else (nxt.year, nxt.month))
        if page.endswith("index.php") and not ym:
            year, month = TODAY.year, TODAY.month
        rows = soup.find_all("tr") or []
        for row in rows:
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            day_text = norm(cells[0].get_text(" ", strip=True))
            if not re.fullmatch(r"\d{1,2}", day_text):
                continue
            lines = [norm(x) for x in cells[-1].get_text("\n").split("\n") if norm(x)]
            items, label = [], ""
            for line in lines:
                if re.fullmatch(r"[A-Z]{3,}", line):
                    label = line
                elif label == "EVENT":
                    items.append(line)
            for item in items:
                place = next((pl for rx, pl in SPEARS_WARD_EVENT_PLACES if rx.search(item)), False)
                if place is False:
                    continue
                status["candidate_rows"] += 1
                try:
                    day = date(year, month, int(day_text))
                except ValueError:
                    continue
                if day < TODAY:
                    _record_rejection(status, "past_event", item)
                    continue
                if place is None:
                    _record_rejection(status, "venue_unknown", item)
                    continue
                venue, address = place
                desc = (f"クボタスピアーズ船橋・東京ベイの月間スケジュール（EVENT）に掲載。"
                        f"会場・時間は掲載されていないため、地図位置は{venue}の所在地です。詳細は主催者の発表をご確認ください。")
                ev = make_event(f"{item}（クボタスピアーズ参加）", (day, day), venue, address, page, name,
                                category="防犯・防災" if "警察" in item or "消防" in item else "スポーツ観戦",
                                default_venue=venue, priority=5, description=desc)
                if ev:
                    events.append(ev); status["accepted"] += 1
                else:
                    _record_rejection(status, diagnose_rejection(item, (day, day), venue, address, page), item)
    status["status"] = "ok" if events else ("no_event_candidates" if not status["candidate_rows"] else "zero_valid_events")
    return events, status


MANUAL_EVENTS_FILE = Path(__file__).with_name("manual_events.json")


def save_places_master() -> dict[str, int]:
    """会場辞書（VENUES）の新しい会場・別名を、共通の場所マスタへ反映する。"""
    VENUES_FILE.parent.mkdir(parents=True, exist_ok=True)
    return edogawa_places.save_venues(VENUES, VENUES_FILE)


def link_event_places(events: list[Event]) -> dict[str, Any]:
    """イベントの会場を、共通の場所マスタの場所と名前で結びつけ、場所IDを付ける。
    結びついた場所が区オープンデータ・双六のデータで確かめた位置を持つときは、その位置に合わせる
    （江戸川双六では、場所IDで施設とイベントを結びつける。名前の一致しない近くの施設には付けない）。"""
    index = edogawa_places.PlaceIndex(edogawa_places.load(VENUES_FILE))
    stat = {"linked": 0, "not_linked": 0, "moved_to_master_coordinates": 0, "multi_venue_skipped": 0}
    for ev in events:
        if ev.multi_venue:
            stat["multi_venue_skipped"] += 1
            continue
        p = index.match(ev.venue, ev.address, ev.latitude, ev.longitude)
        if not p:
            stat["not_linked"] += 1
            continue
        ev.place_id = p["id"]
        stat["linked"] += 1
        if p.get("lat") is not None and p.get("lng") is not None and str(p.get("coord")) in (
                "opendata", "game", "hotels", "conveni", "pachinko", "fishing", "sento"):
            if ev.latitude is None or edogawa_places.dist_m(ev.latitude, ev.longitude, p["lat"], p["lng"]) > 1:
                ev.latitude, ev.longitude = float(p["lat"]), float(p["lng"])
                ev.coordinate_quality = "edogawa_places_verified"
                stat["moved_to_master_coordinates"] += 1
    return stat


def parse_manual_events() -> tuple[list[Event], dict[str, Any]]:
    """手入力のイベント（manual_events.json）。GitHub Actions から接続できない公式サイト（地下鉄博物館など）の
    特別展・催しを、人が確認した内容で載せるためのもの。終了日を過ぎた行は自動で出なくなる。

    形式: {"events": [{"title", "start_date", "end_date"?, "start_time"?, "end_time"?, "venue", "address",
                         "url", "image_url"?, "category"?, "description"?, "source_note"?}]}
    """
    name = "手入力イベント（manual_events.json）"
    status: dict[str, Any] = {"name": name, "status": "ok", "accepted": 0, "rejected": {}, "rows": 0}
    try:
        data = json.loads(MANUAL_EVENTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        status["status"] = "no_file"
        return [], status
    except (OSError, ValueError) as exc:
        status.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        return [], status
    events: list[Event] = []
    for row in (data.get("events") or []):
        status["rows"] += 1
        title = norm(row.get("title", ""))
        try:
            start = date.fromisoformat(str(row["start_date"]))
            end = date.fromisoformat(str(row.get("end_date") or row["start_date"]))
        except (KeyError, ValueError):
            _record_rejection(status, "bad_date", title)
            continue
        if end < TODAY:
            _record_rejection(status, "past_event", title)
            continue
        desc = norm(row.get("description", "")) or title
        if row.get("source_note"):
            desc += f"\n（{row['source_note']}）"
        ev = make_event(title, (start, end), row.get("venue", ""), row.get("address", ""), row.get("url", ""),
                        row.get("source") or name, category=row.get("category", "区内公共・文化"),
                        default_venue=row.get("venue", ""), start_time=row.get("start_time") or None,
                        end_time=row.get("end_time") or None, image_url=row.get("image_url") or None,
                        priority=int(row.get("priority", 4)), description=desc)
        if ev:
            events.append(ev); status["accepted"] += 1
        else:
            _record_rejection(status, diagnose_rejection(title, (start, end), row.get("venue", ""), row.get("address", ""), row.get("url", "")), title)
    return events, status


ASAHI_STARTUP_DETAIL_URL = "https://www.shinkin-sogyo.net/search_seminar/list/detail/id=1454"

def parse_asahi_startup_course() -> tuple[list[Event], dict[str, Any]]:
    """朝日信用金庫の公開日程から、江戸川会場の実開催日だけを抽出する。"""
    name = "えどがわ朝日創業塾（朝日信用金庫公開日程）"
    html, meta = fetch_text(ASAHI_STARTUP_DETAIL_URL, timeout=20)
    status = {"name": name, **meta, "status": "failed", "candidate_rows": 0, "accepted": 0, "rejected": {}}
    if not html:
        status["error"] = meta.get("error") or "download_failed"
        return [], status
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    lines = [norm(x) for x in soup.get_text("\n", strip=True).splitlines() if norm(x)]
    status["candidate_rows"] = 1
    try:
        idx = next(i for i, line in enumerate(lines) if "〖えどがわ朝日創業塾〗" in line or "【えどがわ朝日創業塾】" in line)
    except StopIteration:
        status["status"] = "zero_valid_rows"
        status["rejected"]["edogawa_course_section_missing"] = 1
        return [], status
    # 当該講座の見出しから共通開催時間の直前までを対象にする。台東会場の日程は混ぜない。
    section = []
    for line in lines[idx + 1:idx + 8]:
        if "開催時間" in line or "会場" == line:
            break
        section.append(line)
    date_text = " ".join(section)
    western_date_text = era_to_western(date_text)
    year_match = re.search(r"(20\d{2})年", western_date_text)
    base_year = int(year_match.group(1)) if year_match else TODAY.year
    spans = parse_date_spans(western_date_text, base_year=base_year, include_past=True)
    # 開催期間の開始日～終了日だけしか取得できない場合は、期間イベントにしない。
    # この講座は公式ページに列挙された5回の個別開催日だけを登録する。
    if len(spans) == 1 and spans[0][0] != spans[0][1]:
        spans = []
    if not spans:
        status["status"] = "zero_valid_rows"
        status["rejected"]["course_dates_not_found"] = 1
        return [], status
    # 2026年度の公開ページは「隔週金曜日」と明記。実際の日付リストを優先し、
    # 期間内の金曜日を機械生成しない。時間は開催時間欄から取得する。
    time_idx = next((i for i, line in enumerate(lines[idx + 1:idx + 12], idx + 1) if "開催時間" in line), None)
    time_text = " ".join(lines[time_idx:time_idx + 2]) if time_idx is not None else ""
    start_time, end_time = parse_time_range(time_text)
    venue = "タワーホール船堀 産業振興センター"
    address = "東京都江戸川区船堀4丁目1番1号"
    events = []
    for span in spans:
        if span[0] < TODAY:
            continue
        ev = make_event("えどがわ朝日創業塾", span, venue, address, ASAHI_STARTUP_DETAIL_URL,
                        name, category="区内公共・産業", start_time=start_time, end_time=end_time,
                        description="朝日信用金庫が公開する隔週金曜日開催の日程。", priority=2)
        if ev:
            events.append(ev)
    status["accepted"] = len(events)
    status["status"] = "ok" if events else "zero_valid_rows"
    if not events:
        status["rejected"]["no_upcoming_sessions"] = 1
    return events, status

def suppress_csv_events_replaced_by_asahi(events: list[Event], asahi_status: dict[str, Any]) -> tuple[list[Event], int]:
    """朝日創業塾はCSVの期間値を使わず、専用公開日程の結果だけを採用する。

    専用ページの取得失敗時も、CSVの期間を毎日開催として誤出力しない。
    """
    def is_asahi_course_event(ev: Event) -> bool:
        title = norm(ev.title)
        url = norm(ev.url)
        fingerprint = _title_fingerprint(title)
        return (("朝日" in title and "創業塾" in title)
                or "search_seminar/list/detail/id=1454" in url
                or "asahi" in fingerprint and "創業塾" in title)
    kept = [ev for ev in events if not is_asahi_course_event(ev)]
    removed = len(events) - len(kept)
    if removed and asahi_status.get("status") != "ok":
        asahi_status.setdefault("warnings", []).append(
            f"CSV由来の朝日創業塾{removed}行を誤った期間予定として出力せず保留しました。専用日程ページの取得・解析を確認してください。")
    return kept, removed


def filter_events_by_lookahead(events: Iterable[Event], today: date | None = None,
                               days: int = MAX_EVENT_DISPLAY_DAYS) -> tuple[list[Event], int]:
    """公開対象を今日から指定日数以内に限定する。開始日で判定し、期間予定の終了日は改変しない。"""
    today = today or TODAY
    cutoff = today + timedelta(days=days)
    kept: list[Event] = []
    removed = 0
    for ev in events:
        try:
            start = date.fromisoformat(ev.start_date)
        except (TypeError, ValueError):
            # 不正日付は後段の品質監査に任せ、ここでは勝手に削除しない。
            kept.append(ev)
            continue
        if start > cutoff:
            removed += 1
        else:
            kept.append(ev)
    return kept, removed


EVENT_CSV_SOURCES = ("江戸川区イベントカレンダーCSV",)
OFFICIAL_CALENDAR_SOURCE = "江戸川区公式イベントカレンダー"
# 0件でも「異常」とは限らない除外理由（過去開催・公式HTMLとの重複・日付なし等）。
BENIGN_REJECTIONS = frozenset({
    "past_event", "official_html_has_same_detail_url", "replaced_by_explicit_asahi_sessions",
    "date_too_far", "application_closed", "non_event_page", "non_event_or_empty_title", "annual_overview_page", "members_only",
    "no_upcoming_sessions"})


def diagnose_source(rep: dict[str, Any]) -> dict[str, Any]:
    """取得元1件を 通信失敗 / 解析失敗 / ルール除外 / 正常 に切り分ける。"""
    status = rep.get("status")
    accepted = int(rep.get("accepted", 0) or 0)
    cand = max(int(rep.get(k, 0) or 0) for k in ("candidate_rows", "candidate_links", "candidate_urls"))
    rejected = {k: int(v) for k, v in (rep.get("rejected") or {}).items()}
    top = sorted(rejected.items(), key=lambda kv: -kv[1])[:3]
    http_ok = 200 <= int(rep.get("http_status") or 0) < 300
    fetched = http_ok or int(rep.get("bytes", 0) or 0) > 0 or int(rep.get("calendar_months_successful", 0) or 0) > 0

    def out(verdict: str, reason: str) -> dict[str, Any]:
        return {"verdict": verdict, "reason": reason, "top_rejections": top}

    if status == "not_configured":
        return out("not_configured", str(rep.get("note") or "未設定"))
    if status == "dependency_missing":
        return out("dependency_missing", str(rep.get("error") or ""))
    if status == "retired":
        return out("retired", str(rep.get("note") or "使用しない取得元"))
    if status == "no_schedule_yet":
        return out("no_schedule_yet", str(rep.get("note") or "対象月の予定表がまだ公開されていません"))
    if status == "schema_unrecognized":
        return out("parse_failed", "CSV列構成を認識できません: " + ",".join(map(str, rep.get("headers", [])[:8])))
    if rejected.get("edogawa_course_section_missing") or rejected.get("course_dates_not_found"):
        return out("parse_failed", "取得できたが対象講座/日程の記述を解析できません（ページ構造変更の疑い）")
    if accepted > 0:
        return out("ok", "")
    if status in ("failed", "calendar_fetch_failed", "detail_fetch_failed", "no_month_pages") and not (fetched and cand):
        return out("communication_failed", str(rep.get("error") or rep.get("tls_fallback_error") or status))
    if cand == 0:
        if fetched:
            return out("parse_zero_candidates", "取得は成功したが候補が0（掲載なし、またはHTML構造変更）")
        return out("communication_failed", str(rep.get("error") or status))
    actionable = {k: v for k, v in rejected.items() if k.split(":")[0] not in BENIGN_REJECTIONS}
    if actionable:
        k, v = max(actionable.items(), key=lambda kv: kv[1])
        return out("filtered_by_rules", f"候補{cand}件が除外ルールで0件（最多: {k} x{v}）")
    return out("no_upcoming_or_duplicate", f"候補{cand}件は過去開催・重複・日付なし等の正常な除外のみ")


def evaluate_primary_health(reports: dict[str, Any], events: list[Event], months: int) -> dict[str, Any]:
    """公開可否(FATAL)の判定。どの条件で止まったか、一次取得元ごとの診断付きで返す。

    一次取得元は イベントCSV2種 + 公式カレンダー。会場カタログCSV(公共施設一覧等)は含めない。
    """
    srcs = reports.get("sources", {})
    official = srcs.get(OFFICIAL_CALENDAR_SOURCE, {})
    primary_names = (*EVENT_CSV_SOURCES, OFFICIAL_CALENDAR_SOURCE)

    def acc(name: str) -> int:
        return int(srcs.get(name, {}).get("accepted", 0) or 0)

    recognized_csv = any(srcs.get(n, {}).get("status") == "ok" and acc(n) > 0 for n in EVENT_CSV_SOURCES)
    csv_schema_recognized = any(
        srcs.get(n, {}).get("status") in ("ok", "zero_valid_rows") and srcs.get(n, {}).get("headers")
        and int(srcs.get(n, {}).get("candidate_rows", 0) or 0) > 0 for n in EVENT_CSV_SOURCES)
    cal_ok = int(official.get("calendar_months_successful", 0) or 0)
    cal_req = int(official.get("calendar_months_requested", months) or months)
    calendar_healthy = cal_ok >= max(1, int(cal_req * 0.6 + 0.999))
    primary_event_success = any(acc(n) > 0 for n in primary_names)
    per_source = {n: diagnose_source(srcs[n]) for n in primary_names if n in srcs}
    failed: list[str] = []
    if not events:
        failed.append("no_events: 統合後イベントが0件")
    if not primary_event_success:
        failed.append("no_primary_event: 江戸川区イベントCSV・東京都OpenDataイベントCSV・公式カレンダーの採用件数がすべて0")
    if has_unmapped_single_venue_event(events):
        failed.append("single_venue_event_without_coordinates: 単一会場イベントに座標がない")
    warnings: list[str] = []
    if not (recognized_csv or calendar_healthy):
        warnings.append(f"一次取得元の稼働が不十分: イベントCSV採用0・公式カレンダー月取得 {cal_ok}/{cal_req}")
    return {
        "event_csv_schema_recognized": csv_schema_recognized,
        "recognized_event_csv": recognized_csv,
        "calendar_months_successful": cal_ok,
        "calendar_months_requested": cal_req,
        "calendar_healthy": calendar_healthy,
        "healthy": recognized_csv or calendar_healthy,
        "primary_event_success": primary_event_success,
        "fatal": bool(failed),
        "failed_conditions": failed,
        "health_warnings": warnings,
        "per_source": per_source,
    }


def scrape_all(months: int = 12, include_supplements: bool = True) -> tuple[list[Event], dict[str, Any]]:
    all_events: list[Event] = []
    previous_reports: dict[str, Any] = {}
    try:
        previous_obj = json.loads(OUTPUT_STATUS.read_text(encoding="utf-8"))
        if previous_obj.get("mode") == "live":
            previous_reports = previous_obj.get("sources", {})
        elif previous_obj.get("sources"):
            previous_reports = previous_obj.get("sources", {})
    except Exception:
        pass
    reports: dict[str, Any] = {"app_version": APP_VERSION, "mode": "live", "coverage_complete": False,
                               "generated_at": datetime.now(JST).isoformat(),
                               "timezone": "Asia/Tokyo", "months_requested": months,
                               "scope": "江戸川区内の開催場所を確認できたイベントのみ",
                               "sources": {}, "warnings": [],
                               "limitations": ["取得元の全ページを網羅できたかはサイト構造・公開範囲に依存します。",
                                               "RSS/Atomは発見された場合のみ詳細URLの発見経路として利用します。",
                                               "Kintone/KViewerは外部公開APIが別途設定された場合のみ取得します。"]}
    # 会場マスタを先にロードし、イベントCSVの場所名照合に利用する。
    for name, url in (
        ("東京都OpenData公共施設一覧CSV", TOKYO_FACILITY_CSV),
        ("東京都OpenData地域イベント会場CSV", TOKYO_EVENTSPACE_CSV),
    ):
        reports["sources"][name] = parse_venue_catalog(url, name)
    # 区公式の地図CSVを後から適用し、位置精度・更新日が明確な区の座標を優先する。
    for name, url in CITY_MAP_CSV_SOURCES:
        reports["sources"][name] = parse_venue_catalog(url, name)
    try:
        reports["places_master"] = save_places_master()
    except OSError as e:
        reports.setdefault("warnings", []).append(f"会場マスタ保存失敗: {e}")

    # 先に区公式HTMLを取得し、同じ詳細URLを持つOpenData行はCSV側から除外する。
    # HTMLが存在するイベントの期間CSV展開による「開催日でない日」の大量生成を防ぐ。
    official_events, official_status = parse_city_calendar(months=months)
    all_events.extend(official_events)
    reports["sources"]["江戸川区公式イベントカレンダー"] = official_status
    # 公式カレンダーの3系統を個別監視。メインだけ正常で子ども未来館/プロテクトミライが
    # 取得不能になった場合も、source_status.jsonに警告を残す。
    for site_id, coverage in official_status.get("site_coverage", {}).items():
        requested = int(coverage.get("months_requested", months) or months)
        successful = int(coverage.get("months_successful", 0) or 0)
        if successful < max(1, int(requested * 0.6 + 0.999)):
            reports["warnings"].append(
                f"公式カレンダー {coverage.get('label', site_id)}: 月別取得 {successful}/{requested}。サイト別の取得漏れ・通信障害を確認")
    official_detail_urls = {normalize_event_url(x) for ev in official_events
                            for x in (ev.source_urls + ([ev.url] if ev.url else []))}
    official_detail_urls.discard("")
    asahi_events, asahi_status = parse_asahi_startup_course()
    all_events.extend(asahi_events)
    reports["sources"][asahi_status.get("name", "えどがわ朝日創業塾（朝日信用金庫公開日程）")] = asahi_status
    # 江戸川球場は表形式の画像/PDFをGeminiで解釈する専用パーサーを使用。
    try:
        from edogawa_stadium_gemini import collect_stadium_events
        stadium_events, stadium_status = collect_stadium_events(sys.modules[__name__])
        all_events.extend(stadium_events)
    except Exception as stadium_error:
        stadium_events = []
        stadium_status = {"name": "江戸川区球場・Gemini大会予定表", "status": "failed",
                          "accepted": 0, "error": f"{type(stadium_error).__name__}: {stadium_error}"}
    reports["sources"][stadium_status.get("name", "江戸川区球場・Gemini大会予定表")] = stadium_status
    # 東京都OpenDataのイベント一覧CSV(131237_event.csv)は、全行で開始日・終了日が空のため利用できない
    # （2026-12-01確認: 111行すべて日付なし）。日付付きの区公式CSV(event_info.csv)を使用する。
    reports["sources"]["東京都OpenData江戸川区イベント一覧CSV"] = {
        "name": "東京都OpenData江戸川区イベント一覧CSV", "status": "retired", "accepted": 0, "url": TOKYO_EVENT_CSV,
        "note": "全行で開始日・終了日が空のため、イベント日程の取得元としては使用しない（区公式イベントCSVで代替）"}
    for name, url, prio in (
        ("江戸川区イベントカレンダーCSV", CITY_EVENT_CSV, 1),
    ):
        events, status = parse_csv_source(url, name, priority=prio, suppress_urls=official_detail_urls)
        before = len(events)
        events, asahi_rows_suppressed = suppress_csv_events_replaced_by_asahi(events, asahi_status)
        if asahi_rows_suppressed:
            status.setdefault("rejected", {})["replaced_by_explicit_asahi_sessions"] = asahi_rows_suppressed
            status["accepted"] = len(events)
        all_events.extend(events); reports["sources"][name] = status

    if include_supplements:
        # v3.2.8: 4施設は汎用リンク巡回を使わず、一覧の構造に合わせて取得する。
        for parser in (parse_cultural_center_calendar, parse_ecocenter_listing,
                       parse_library_event_listing, parse_athletics_news_listing,
                       parse_bulletin_pdf):
            events, status = parser()
            all_events.extend(events)
            reports["sources"][status.get("name", parser.__name__)] = status
        annual_status = monitor_annual_events_page()
        reports["sources"][annual_status["name"]] = annual_status
        for parser in FACILITY_PARSERS:           # v3.2.39: 施設サイトのイベント
            try:
                events, status = parser()
            except Exception as exc:                 # 1施設の構造変更で全体を止めない
                events, status = [], {"name": parser.__name__, "status": "error", "error": repr(exc)[:300]}
            all_events.extend(events)
            reports["sources"][status.get("name", parser.__name__)] = status
        for cfg in LISTING_SOURCES:
            events, status = parse_listing_source(cfg)
            all_events.extend(events); reports["sources"][cfg["name"]] = status
        public_terms = ("文化祭", "学園祭", "公開", "説明会", "体験", "公演", "ライブ",
                        "コンサート", "展示", "フェスタ", "まつり", "バザー", "見学会", "教室")
        for label, url in SCHOOL_SOURCES:
            cfg = {"name": label, "url": url, "default_venue": label,
                   "category": "学校公開イベント", "priority": 5, "max_details": 250,
                   "require_public_keyword": public_terms}
            events, status = parse_listing_source(cfg)
            all_events.extend(events); reports["sources"][label] = status
        tsuruoka_events, tsuruoka_status = parse_tsuruoka_source()
        all_events.extend(tsuruoka_events); reports["sources"]["鶴岡市・江戸川区内物産展"] = tsuruoka_status
        ario_events, ario_status = parse_ario_kasai()
        all_events.extend(ario_events); reports["sources"][ario_status["name"]] = ario_status
        for parser in (parse_spears_edoriku, parse_spears_schedule, parse_cinepal, parse_manual_events):
            extra_events, extra_status = parser()
            all_events.extend(extra_events); reports["sources"][extra_status["name"]] = extra_status
        # Kintone/KViewer は内容・取得仕様の確認が終わるまで収集対象外。
        # 書式が一定でない資料(月間PDF)と、規則で日付を読めなかった施設の告知文は、AI(Gemini)で解釈する。
        ai_candidates: list[dict[str, Any]] = []
        for src_status in reports["sources"].values():
            ai_candidates.extend(src_status.pop("ai_candidates", []))
        try:
            from edogawa_ai_sources import collect_ai_events
            from edogawa_ai_sources import PAGE_SOURCES as _AI_PAGE_SOURCES
            # アリオ葛西は詳細ページを直接読む。直接読めなかった時だけ、一覧ページをGeminiで読む予備経路を使う。
            ai_page_sources = [x for x in _AI_PAGE_SOURCES
                               if x["name"] != "アリオ葛西" or not ario_status.get("accepted")]
            ai_events, ai_status = collect_ai_events(sys.modules[__name__], ai_candidates, page_sources=ai_page_sources)
            all_events.extend(ai_events)
        except Exception as ai_error:
            ai_status = {"name": "AI資料・告知文（Gemini）", "status": "failed", "accepted": 0,
                         "error": f"{type(ai_error).__name__}: {ai_error}"}
        reports["sources"][ai_status.get("name", "AI資料・告知文（Gemini）")] = ai_status

    merged_before_window = merge_events(split_multiday_timed(all_events))
    merged, lookahead_removed = filter_events_by_lookahead(merged_before_window)
    reports["titles_with_leading_label_moved"] = finalize_titles(merged)
    merged, reports["quality_gate"] = drop_untrustworthy(merged)
    image_backfill = backfill_images(merged)
    coordinate_validation = validate_event_coordinates(merged)
    reports["place_links"] = link_event_places(merged)
    cutoff_date = TODAY + timedelta(days=MAX_EVENT_DISPLAY_DAYS)
    reports["date_window"] = {
        "today": TODAY.isoformat(), "max_start_date": cutoff_date.isoformat(),
        "max_lookahead_days": MAX_EVENT_DISPLAY_DAYS,
        "removed_beyond_window": lookahead_removed,
        "policy": "開始日が生成日+60日を超えるイベントを除外。期間イベントの終了日は変更しない。",
    }
    if lookahead_removed:
        reports["warnings"].append(
            f"60日超先のイベントを{lookahead_removed}件除外しました（開始日が{cutoff_date.isoformat()}より後）。")
    save_geocode_cache()
    reports["coordinate_validation"] = coordinate_validation
    if coordinate_validation["corrected"]:
        reports["warnings"].append(
            f"住所と座標が{COORD_MISMATCH_KM}km以上ずれていたイベント{coordinate_validation['corrected']}件の座標を住所から補正しました"
            "（詳細: coordinate_validation.samples）。台帳の概算座標の見直しを推奨します。")
    reports["geocoding"] = dict(GEOCODE_STATS)
    reports["totals"] = {
        "raw_records": len(all_events), "unique_events_before_date_window": len(merged_before_window),
        "image_backfill": image_backfill,
        "removed_beyond_60_days": lookahead_removed, "unique_events": len(merged),
        "deduplicated_records": len(all_events) - len(merged),
        "with_coordinates": sum(1 for e in merged if e.latitude is not None and e.longitude is not None),
        "without_coordinates": sum(1 for e in merged if e.latitude is None or e.longitude is None),
        "strict_edogawa_only": True,
    }
    uid_values = assign_uids(merged)
    collisions = uid_collision_groups(merged)
    reports["quality_audit"] = {
        "unique_uid_count": len(set(uid_values)),
        "duplicate_uid_count": len(uid_values) - len(set(uid_values)),
        "uid_collisions_resolved": sum(len(g) for g in collisions.values()),
        "uid_collision_details": [
            {"base_uid": uid, "events": [{"title": e.title, "start_date": e.start_date,
                                          "start_time": e.start_time, "end_time": e.end_time,
                                          "venue": e.venue, "url": e.url, "source": e.source} for e in grp]}
            for uid, grp in list(collisions.items())[:20]],
        "missing_coordinates": sum(1 for e in merged if not e.multi_venue and (e.latitude is None or e.longitude is None)),
        "multi_venue_without_single_point": sum(1 for e in merged if e.multi_venue),
        "invalid_date_ranges": sum(1 for e in merged if e.end_date < e.start_date),
        "outside_or_unverified_locations": sum(1 for e in merged
            if not e.verified_location or (not e.multi_venue and not verify_edogawa_location(e.address, e.venue)[0])),
        "events_checked": len(merged),
    }
    if reports["quality_audit"]["uid_collisions_resolved"]:
        reports["warnings"].append(
            f"UID衝突{reports['quality_audit']['uid_collisions_resolved']}件を検出し、終了時刻・会場・タイトルで区別して一意化しました"
            "（詳細: quality_audit.uid_collision_details）。")
    if reports["quality_audit"]["duplicate_uid_count"]:
        reports["warnings"].append("UID重複が残っています。重複統合処理を確認してください。")
    if reports["quality_audit"]["invalid_date_ranges"]:
        reports["warnings"].append("終了日が開始日より前のイベントがあります。日時抽出を確認してください。")
    # 前回は件数があった取得元が今回0件なら、静かに正常扱いせず警告として可視化。
    for source_name, source_report in reports["sources"].items():
        previous = previous_reports.get(source_name, {})
        old_count = int(previous.get("accepted", 0) or 0)
        now_count = int(source_report.get("accepted", 0) or 0)
        source_report["previous_accepted"] = old_count
        if old_count > 0 and now_count == 0 and source_report.get("status") not in ("not_configured",):
            source_report["regression_warning"] = True
            reports["warnings"].append(f"{source_name}: 前回{old_count}件→今回0件。HTML変更/掲載なし/日付条件を確認")
        diag = diagnose_source(source_report)
        source_report["diagnosis"] = diag
        if now_count == 0 and diag["verdict"] == "filtered_by_rules":
            source_report["unexpected_zero"] = True
            reports["warnings"].append(f"{source_name}: {diag['reason']}。列対応/フィルター/会場抽出を要確認")
        elif diag["verdict"] in ("communication_failed", "parse_failed"):
            reports["warnings"].append(f"{source_name}: {diag['verdict']} — {diag['reason']}")
    for source_name, source_report in reports["sources"].items():
        print(f"[SOURCE] {source_name}: status={source_report.get('status')} "
              f"verdict={source_report.get('diagnosis', {}).get('verdict')} "
              f"accepted={source_report.get('accepted', 0)} "
              f"candidates={source_report.get('candidate_rows', source_report.get('candidate_links', source_report.get('candidate_urls', '-')))}")
    if any(x.get("unexpected_zero") for x in reports["sources"].values()):
        reports["coverage_complete"] = False
    city_status = reports["sources"].get("江戸川区公式イベントカレンダー", {})
    if city_status.get("day_detail_page_failures", 0):
        reports["warnings"].append(
            f"公式カレンダーの日別type=3取得に失敗: {city_status['day_detail_page_failures']} / "
            f"{city_status.get('day_detail_pages_requested', 0)} pages"
        )
    for warning in reports["warnings"]:
        print(f"[WARNING] {warning}")
    return merged, reports


def escape_ics(text: str) -> str:
    # iCalendar TEXT escaping: retain intended line breaks as \n rather than flattening them.
    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = t.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return t.replace("\n", "\\n")


def fold_ics(line: str) -> str:
    chunks: list[str] = []
    current = ""
    for ch in line:
        if len((current + ch).encode("utf-8")) > 73:
            chunks.append(current); current = " " + ch
        else:
            current += ch
    if current: chunks.append(current)
    return "\r\n".join(chunks)


def make_uid(ev: Event) -> str:
    # タイトルや終了日が修正されても、同じ詳細ページ・同一開催日のイベントは同じUIDを維持。
    # 詳細URLが無い／CSV配信ファイルのURLしか無い行は、全行が同じURLになるためタイトル+会場で区別する。
    url_part = normalize_event_url(ev.url)
    if not url_part or url_part in _feed_urls():
        url_part = "title:" + _title_fingerprint(ev.title) + "|" + norm(ev.venue).casefold()
    seed = "|".join((url_part, ev.start_date, ev.start_time or ""))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32] + "@edogawa-events.local"


def uid_collision_groups(events: Iterable[Event]) -> dict[str, list[Event]]:
    """基本UID(make_uid)が衝突しているイベント群。診断用。"""
    groups: dict[str, list[Event]] = {}
    for ev in events:
        groups.setdefault(make_uid(ev), []).append(ev)
    return {uid: grp for uid, grp in groups.items() if len(grp) > 1}


# v3.2.37: 題名の先頭のラベル（【小岩】【全2回講座】【ライブ配信/アーカイブ配信】等）を末尾へ移す。
# カレンダーアプリの月表示では先頭の5〜6文字しか見えないため、先頭は催しの名前にする（分類は ICS で末尾に [分類] を付けている）。
# 分類と同じラベル（【映画】→分類「映画」）と、告知の飾り（【まもなく!】【NEW】等）は消す。「」『』で始まる題名は名前の一部なので動かさない。
_LEADING_LABEL = re.compile(r"^\s*(【[^】]{1,30}】|［[^］]{1,30}］|\[[^\]]{1,30}\]|〔[^〕]{1,30}〕|≪[^≫]{1,30}≫|《[^》]{1,30}》)\s*")
_NOISE_LABEL = re.compile(r"^(?:まもなく|もうすぐ|間もなく|new|新着|新規|好評|大好評|残りわずか|残席わずか|お知らせ|重要|速報|再掲|更新|追加|注目|おすすめ|急募|ピックアップ|pickup)[!！]*$", re.I)


def move_leading_labels(title: str, category: str = "") -> str:
    rest, labels = title, []
    cat_words = {norm(category), norm(normalize_category(category))} - {""}
    while True:
        m = _LEADING_LABEL.match(rest)
        if not m or not rest[m.end():].strip():
            break
        label = m.group(1)
        inner = norm(label[1:-1])
        rest = rest[m.end():]
        if inner in cat_words or _NOISE_LABEL.match(inner):
            continue
        labels.append(label)
    if rest is title:
        return title
    return (rest.strip() + "".join(labels)).strip() or title


def finalize_titles(events: list[Event]) -> int:
    changed = 0
    for ev in events:
        new = move_leading_labels(ev.title, ev.category)
        if new != ev.title:
            ev.title = new
            changed += 1
    return changed


_LABEL_KEY = lambda t: re.sub(r"[\s　・･/／｜|:：()（）【】\[\]［］]+", "", norm(t)).casefold()


def untrustworthy_reason(ev: Event) -> str | None:
    """配信直前の最終チェック。全ソース共通で、ユーザーに見せるべきでない記録の理由を返す。"""
    bare = _LEADING_LABEL.sub("", ev.title or "")
    bare = re.sub(r"(【[^】]*】|\[[^\]]*\]|［[^］]*］)\s*$", "", bare).strip()
    key = _LABEL_KEY(bare)
    if len(re.sub(r"\W", "", key)) < 2:
        return "title_too_short"
    labels = {_LABEL_KEY(x) for x in NON_EVENT_PAGE_TITLES}
    if key in labels:
        return "title_is_site_label"
    if is_non_event_page(bare, "", "") and not any(w in bare for w in EVENT_WORDS):
        return "title_is_field_label"
    src = ev.source or ""
    if ("区公式" in src or "江戸川区イベントカレンダー" in src) and ev.url and _same_host(ev.url, CITY_BASE) \
            and is_site_top_url(ev.url):
        return "city_site_top_page"
    desc = (ev.description or "").lstrip()
    if re.match(r"^(カテゴリー?|メニュー|本文へ|ページの先頭)\s*\n", desc) and "くらし" in desc[:80]:
        return "description_is_site_navigation"
    return None


def drop_untrustworthy(events: list[Event]) -> tuple[list[Event], dict[str, Any]]:
    kept, report = [], {"removed": 0, "reasons": {}, "samples": []}
    for ev in events:
        why = untrustworthy_reason(ev)
        if why:
            report["removed"] += 1
            report["reasons"][why] = report["reasons"].get(why, 0) + 1
            if len(report["samples"]) < 20:
                report["samples"].append({"title": ev.title, "date": ev.start_date.isoformat() if hasattr(ev.start_date, "isoformat") else str(ev.start_date),
                                          "source": ev.source, "url": ev.url, "reason": why})
            continue
        kept.append(ev)
    return kept, report


def assign_uids(events: list[Event]) -> list[str]:
    """出力用UID。衝突した場合だけ終了日時・会場・タイトルで決定的に区別し、常に一意にする。"""
    base = [make_uid(e) for e in events]
    counts: dict[str, int] = {}
    for uid in base:
        counts[uid] = counts.get(uid, 0) + 1
    used: set[str] = set()
    result: list[str] = []
    for ev, uid in zip(events, base):
        if counts[uid] > 1:
            extra = "|".join((_title_fingerprint(ev.title), norm(ev.venue).casefold(), ev.end_date, ev.end_time or ""))
            uid = hashlib.sha256((uid + "|" + extra).encode("utf-8")).hexdigest()[:32] + "@edogawa-events.local"
        candidate, n = uid, 1
        while candidate in used:  # 完全に同一の内容が残った場合の最終手段
            n += 1
            candidate = uid.replace("@", f"-{n}@")
        used.add(candidate)
        result.append(candidate)
    return result


def build_ics(events: list[Event], generated_at: str | None = None, execution_id: str | None = None) -> str:
    generated = datetime.fromisoformat(generated_at) if generated_at else datetime.now(JST)
    now_utc = generated.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//Edogawa Ward Events//JP v{APP_VERSION}//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:江戸川区内イベントカレンダー",
             "X-WR-TIMEZONE:Asia/Tokyo",
             "X-WR-CALDESC:開催場所が江戸川区内と確認できたイベントのみを収録した非公式カレンダー"]
    if execution_id:
        lines.append(f"X-EDOGAWA-EXECUTION-ID:{execution_id}")
    lines.append("X-EDOGAWA-GENERATED-AT:" + generated.isoformat())
    uids = assign_uids(events)
    for ev, uid in zip(events, uids):
        sd, ed = date.fromisoformat(ev.start_date), date.fromisoformat(ev.end_date)
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{now_utc}", "SEQUENCE:0", "TRANSP:OPAQUE"])
        if ev.start_time and ev.end_time:
            sh, sm = map(int, ev.start_time.split(":")); eh, em = map(int, ev.end_time.split(":"))
            st = datetime.combine(sd, dtime(sh, sm), tzinfo=JST).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
            wraps_midnight = ed == sd and (eh == 24 or (eh, em) <= (sh, sm))
            edate = ed + timedelta(days=1) if wraps_midnight else ed
            et = datetime.combine(edate, dtime(eh % 24, em), tzinfo=JST).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
            lines.extend([f"DTSTART:{st}", f"DTEND:{et}"])
        else:
            lines.extend([f"DTSTART;VALUE=DATE:{sd:%Y%m%d}", f"DTEND;VALUE=DATE:{(ed + timedelta(days=1)):%Y%m%d}"])
        category_label = normalize_category(ev.category)
        summary = f"{ev.title} [{category_label}]" if category_label else ev.title
        lines.append(fold_ics("SUMMARY:" + escape_ics(summary)))
        desc = [f"詳細: {ev.url}", f"会場: {ev.venue}", f"住所: {ev.address}", f"情報元: {ev.source}"]
        if ev.image_url: desc.append(f"画像: {ev.image_url}")
        if ev.description: desc.append(ev.description)
        if ev.source_urls: desc.append("参照元: " + " / ".join(ev.source_urls))
        lines.append(fold_ics("DESCRIPTION:" + escape_ics("\n".join(x for x in desc if x))))
        if ev.url: lines.append(fold_ics("URL:" + ev.url))
        if ev.venue or ev.address:
            lines.append(fold_ics("LOCATION:" + escape_ics(combine_location(ev.venue, ev.address))))
        if ev.latitude is not None and ev.longitude is not None:
            lines.append(f"GEO:{ev.latitude:.6f};{ev.longitude:.6f}")
        if ev.place_id and not ev.multi_venue:
            lines.append(f"X-EDOGAWA-PLACE-ID:{ev.place_id}")
        lines.extend([f"PRIORITY:{max(1, min(9, ev.priority))}",
                      fold_ics("CATEGORIES:" + escape_ics(category_label.upper().replace("・", "-")))])
        if ev.image_url:
            lines.append(fold_ics("IMAGE;VALUE=URI;DISPLAY=BADGE:" + ev.image_url))
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def to_map_json(events: list[Event], reports: dict[str, Any], mode: str = "live") -> dict[str, Any]:
    items = []
    for ev, uid in zip(events, assign_uids(events)):
        items.append({"id": uid, "title": ev.title, "category": normalize_category(ev.category),
                      "start_date": ev.start_date, "end_date": ev.end_date,
                      "start_time": ev.start_time, "end_time": ev.end_time,
                      "all_day": ev.all_day, "timezone": "Asia/Tokyo",
                      "venue": ev.venue, "address": ev.address,
                      "latitude": ev.latitude, "longitude": ev.longitude,
                      "map_ready": ev.latitude is not None and ev.longitude is not None,
                      "multi_venue": ev.multi_venue,
                      "coordinate_quality": ev.coordinate_quality,
                      "place_id": ev.place_id if not ev.multi_venue else None,
                      "image_url": ev.image_url, "details_url": ev.url,
                      "source": ev.source, "source_urls": ev.source_urls,
                      "priority": ev.priority, "description": ev.description})
    return {"schema_version": "1.0", "app_version": APP_VERSION,
            "generated_at": reports.get("generated_at") or datetime.now(JST).isoformat(),
            "execution_id": reports.get("execution_id"),
            "timezone": "Asia/Tokyo", "scope": "東京都江戸川区内のみ",
            "mode": mode, "strict_location_filter": True,
            "events": items,
            "map_summary": {"total_events": len(items),
                            "events_with_coordinates": sum(1 for x in items if x["map_ready"]),
                            "events_without_coordinates": sum(1 for x in items if not x["map_ready"])},
            "source_status": reports}


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="")
    os.replace(tmp, path)


def atomic_write_bundle(files: dict[Path, str]) -> None:
    """同一実行で作った複数成果物をすべて一時保存してから置換する。"""
    staged: list[tuple[Path, Path]] = []
    try:
        for path, content in files.items():
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(content, encoding="utf-8", newline="")
            staged.append((tmp, path))
        for tmp, path in staged:
            os.replace(tmp, path)
    finally:
        for tmp, _ in staged:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def validate_outputs(ics_text: str, events: list[Event]) -> None:
    if "BEGIN:VCALENDAR" not in ics_text or "END:VCALENDAR" not in ics_text:
        raise RuntimeError("iCal structure validation failed")
    if ics_text.count("BEGIN:VEVENT") != ics_text.count("END:VEVENT"):
        raise RuntimeError("VEVENT count mismatch")
    if f"PRODID:-//Edogawa Ward Events//JP v{APP_VERSION}//EN" not in ics_text:
        raise RuntimeError("iCal version marker mismatch")
    if not events:
        raise RuntimeError("No verified Edogawa events. Previous outputs are preserved.")
    uid_values = assign_uids(events)
    if len(uid_values) != len(set(uid_values)):
        raise RuntimeError("Duplicate event UIDs found")
    cutoff = TODAY + timedelta(days=MAX_EVENT_DISPLAY_DAYS)
    for e in events:
        try:
            event_start = date.fromisoformat(e.start_date)
        except ValueError as exc:
            raise RuntimeError(f"Invalid event start date: {e.title} / {e.start_date}") from exc
        if event_start > cutoff:
            raise RuntimeError(f"Event starts beyond {MAX_EVENT_DISPLAY_DAYS}-day publication window: {e.title} / {e.start_date}")
        if e.end_date < e.start_date:
            raise RuntimeError(f"Invalid event date range: {e.title}")
        if not e.verified_location:
            raise RuntimeError(f"Non-verified location found: {e.title} / {e.venue} / {e.address}")
        if e.multi_venue:
            if e.latitude is not None or e.longitude is not None:
                raise RuntimeError(f"Multi-venue event must not carry a misleading single GEO point: {e.title}")
            continue
        location_ok, _, reason = verify_edogawa_location(e.address, e.venue)
        if not location_ok:
            raise RuntimeError(f"Non-verified/out-of-ward location found ({reason}): {e.title} / {e.venue} / {e.address}")
        if e.latitude is None or e.longitude is None:
            raise RuntimeError(f"Missing geocoded coordinates: {e.title} / {e.venue} / {e.address}")
        if not _inside_edogawa_bounds(float(e.latitude), float(e.longitude)):
            raise RuntimeError(f"Out-of-area coordinates found: {e.title} / {e.latitude}, {e.longitude}")



def has_unmapped_single_venue_event(events: list[Event]) -> bool:
    """単一会場イベントの座標欠落だけを公開前チェック対象にする。

    複数会場イベントは誤った単一点GEOを付けない方針のため、
    latitude/longitude が None であること自体は正常。
    """
    return any(
        not event.multi_venue and (event.latitude is None or event.longitude is None)
        for event in events
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="江戸川区内イベントiCal/JSON生成")
    parser.add_argument("--months", type=int, default=12, help="公式カレンダーの取得対象月数")
    parser.add_argument("--skip-supplements", action="store_true", help="補完サイトの取得を省略")
    args = parser.parse_args()
    for d in (EVENTS_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    events, reports = scrape_all(months=args.months, include_supplements=not args.skip_supplements)
    health = evaluate_primary_health(reports, events, args.months)
    reports["primary_source_health"] = health
    recognized_csv = health["recognized_event_csv"]
    official = reports["sources"].get(OFFICIAL_CALENDAR_SOURCE, {})
    for w in health["health_warnings"]:
        reports["warnings"].append(w)
    ai_src = reports["sources"].get("AI資料・告知文（Gemini）")
    if ai_src and ai_src.get("status") in ("not_configured", "dependency_missing", "failed"):
        reports["warnings"].append(f"AI資料・告知文(Gemini): {ai_src.get('status')} — {ai_src.get('note') or ai_src.get('error') or ''}。"
                                   "子育てひろば・図書館・施設告知のAI解釈は行われていません。")
    if ai_src and ai_src.get("stale_documents"):
        reports["warnings"].append("前年版のPDFが掲載されたままの可能性があります（曜日・日付が今年と一致しない）: "
                                   + ", ".join(u.rsplit("/", 1)[-1] for u in ai_src["stale_documents"][:10]))
    gemini = next((v for k, v in reports["sources"].items() if "球場" in k and "Gemini" in k), None)
    if gemini is not None and gemini.get("status") in ("not_configured", "dependency_missing", "failed", "no_month_pages"):
        reports["warnings"].append(f"江戸川区球場(Gemini): {gemini.get('status')} — "
                                   f"{gemini.get('note') or gemini.get('error') or ''}。球場の大会予定は収集されていません。")
    if health["fatal"]:
        atomic_write(OUTPUT_FAILED_STATUS, json.dumps(reports, ensure_ascii=False, indent=2))
        verdicts = "; ".join(f"{n}={d['verdict']}({d['reason'][:60]})" for n, d in health["per_source"].items())
        raise RuntimeError("公開を中止しました（公開中のiCal/JSON/ステータスは保持し、診断のみsource_status_failed.jsonへ出力）。"
                           " 失敗条件: " + " | ".join(health["failed_conditions"]) + " ／ 一次取得元の診断: " + verdicts)
    if not recognized_csv:
        reports["warnings"].append("イベントCSVの採用が0件です。各CSVのdiagnosisとrejected内訳を確認してください。公式カレンダーHTMLで補完しています。")
    if official.get("status") != "ok" and not recognized_csv:
        reports["warnings"].append("公式カレンダーで有効イベントを確認できません。source_status.jsonの月別・詳細ページ状態を確認してください。")
    mode = "live"
    reports["generated_at"] = datetime.now(JST).isoformat()
    reports["execution_id"] = hashlib.sha256(reports["generated_at"].encode("utf-8")).hexdigest()[:16]
    ics = build_ics(events, reports["generated_at"], reports["execution_id"])
    payload = to_map_json(events, reports, mode=mode)
    validate_outputs(ics, events)
    atomic_write_bundle({OUTPUT_ICS: ics,
                         OUTPUT_JSON: json.dumps(payload, ensure_ascii=False, indent=2),
                         OUTPUT_STATUS: json.dumps(reports, ensure_ascii=False, indent=2)})
    try:
        OUTPUT_FAILED_STATUS.unlink(missing_ok=True)
    except OSError:
        pass
    print(f"Generated: {OUTPUT_ICS.name} ({len(events)} events)")
    print(f"Generated: {OUTPUT_JSON.name}")
    print(f"Generated: {OUTPUT_STATUS.name}")
    print(f"With coordinates: {sum(1 for e in events if e.latitude is not None and e.longitude is not None)}")
    print(f"Mode: {mode}; strict Edogawa-only filter: ON")
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        raise
