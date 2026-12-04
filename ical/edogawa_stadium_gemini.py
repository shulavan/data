#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""江戸川区球場の大会等予定表をGemini API無料枠で読み取る専用処理。"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

INDEX_URL = "https://www.edogawa-3field.jp/baseball/taikaiguid/"
MODEL_NAME = "gemini-3.5-flash-lite"  # Google公式料金表でFree Tier対象を確認
VENUE = "江戸川区球場"
ADDRESS = "東京都江戸川区西葛西7丁目2番1号"
SOURCE_NAME = "江戸川区球場・Gemini大会予定表"
MAX_ASSET_BYTES = 12 * 1024 * 1024
PROMPT_VERSION = "2026-12-a"  # プロンプト/スキーマを変えたらキャッシュを無効化するため更新する
MAX_POSTS_PER_RUN = 5
POST_MAX_AGE_DAYS = 120
MAX_ASSETS_PER_PAGE = 8  # 1か月分の予定表に必要な画像/PDFは少数。サイトの装飾画像を大量に送らない
# Geminiが読み取った生データ（検証・調査用）。ワークフローの診断成果物に含める。
RAW_OUTPUT = Path(os.environ.get("EDOGAWA_STADIUM_RAW", Path(__file__).with_name("cache") / "stadium_gemini_raw.json"))
# 同じ画像・本文は再解釈しない（無料枠の節約）。キーは 画像/PDFのハッシュ+本文+プロンプト版。
CACHE_FILE = Path(os.environ.get("EDOGAWA_STADIUM_CACHE", Path(__file__).with_name("cache") / "gemini_cache.json"))
_CHROME_ASSET_RE = re.compile(r"(?:[/_.-])(?:logo|icon|banner|bnr|btn|button|menu|arrow|nav|header|footer|sns|facebook|"
                              r"instagram|twitter|noimage|brand|spacer|pixel|bg)(?:[/_.\d-]|$)")

EVENT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "events": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "date": {"type": "STRING", "description": "開催日 YYYY-MM-DD"},
                    "title": {"type": "STRING", "description": "大会・試合・利用予定の名称"},
                    "start_time": {"type": "STRING", "description": "開始時刻 HH:MM。不明なら空文字"},
                    "end_time": {"type": "STRING", "description": "終了時刻 HH:MM。不明なら空文字"},
                    "kind": {"type": "STRING", "description": "event / reserve / closure / maintenance / other"},
                    "notes": {"type": "STRING", "description": "対戦相手、予備日、備考など画像に明記された情報"},
                    "weekday": {"type": "STRING", "description": "表に書かれている曜日1文字（月火水木金土日）。書かれていなければ空文字"},
                    "confidence": {"type": "NUMBER", "description": "読み取りの確かさ 0.0〜1.0。判読しづらい・推測を含むなら低くする"},
                },
                "required": ["date", "title", "start_time", "end_time", "kind", "notes", "weekday", "confidence"],
            },
        }
    },
    "required": ["events"],
}



def find_month_article(index_html: str, year: int, month: int, base_url: str = INDEX_URL) -> str | None:
    """公式一覧HTMLから指定年月の『大会等予定表』ページURLを返す。

    旧パイロット版のテスト・呼び出し元との互換性を保つ公開ヘルパー。
    年月が明示されたリンクだけを対象にし、別年の同月ページを誤選択しない。
    """
    soup = BeautifulSoup(index_html, "html.parser")
    for anchor in soup.find_all("a", href=True):
        label = " ".join([anchor.get_text(" ", strip=True), str(anchor.get("title", ""))])
        parent_text = anchor.parent.get_text(" ", strip=True) if anchor.parent else ""
        combined = f"{label} {parent_text}"
        normalized = re.sub(r"\s+", "", combined)
        era = re.search(r"令和(\d{1,2})年", normalized)
        match = re.search(r"(20\d{2}).{0,12}?年.{0,12}?(\d{1,2})月", normalized)
        if match:
            found_year, found_month = int(match.group(1)), int(match.group(2))
        elif era:
            found_year = 2018 + int(era.group(1))
            m = re.search(r"年[^0-9]{0,12}(\d{1,2})月", normalized)
            if not m:
                continue
            found_month = int(m.group(1))
        else:
            continue
        if (found_year, found_month) == (int(year), int(month)) and "大会等予定表" in combined:
            target = urljoin(base_url, anchor["href"].strip())
            if urlparse(target).scheme in ("http", "https"):
                return target
    return None


def discover_media_urls(article_html: str, article_url: str) -> list[str]:
    """予定表ページ内の画像/PDF URLを文書順に重複なく抽出する。"""
    soup = BeautifulSoup(article_html, "html.parser")
    found: list[str] = []
    seen: set[str] = set()
    for node in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original", "data-lazy-src"):
            raw = node.get(attr)
            if not raw:
                continue
            full = urljoin(article_url, raw.strip())
            if urlparse(full).scheme in ("http", "https") and full not in seen:
                seen.add(full)
                found.append(full)
            break
    for anchor in soup.find_all("a", href=True):
        raw = anchor["href"].strip()
        full = urljoin(article_url, raw)
        path = urlparse(full).path.lower()
        if path.endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp")) and urlparse(full).scheme in ("http", "https") and full not in seen:
            seen.add(full)
            found.append(full)
    return found


def validate_result(data: dict[str, Any], year: int, month: int) -> list[str]:
    """Geminiの抽出結果を対象年月・曜日・時刻・重複の観点で検証する。"""
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return ["events配列がありません"]
    seen: set[tuple[str, str, str, str]] = set()
    weekdays = "月火水木金土日"
    for index, row in enumerate(data["events"], 1):
        if not isinstance(row, dict):
            errors.append(f"{index}件目: イベント形式が不正")
            continue
        try:
            event_day = date.fromisoformat(str(row.get("date", "")))
        except (TypeError, ValueError):
            errors.append(f"{index}件目: 日付形式が不正")
            continue
        if (event_day.year, event_day.month) != (int(year), int(month)):
            errors.append(f"{index}件目: 対象月外の日付です")
        weekday = row.get("weekday")
        if weekday and str(weekday).strip() != weekdays[event_day.weekday()]:
            errors.append(f"{index}件目: 曜日が日付と一致しません")
        title = str(row.get("title", "")).strip()
        if not title:
            errors.append(f"{index}件目: イベント名が空です")
        confidence = row.get("confidence")
        if confidence is not None:
            try:
                if float(confidence) < 0.8:
                    errors.append(f"{index}件目: 信頼度が低いため人手確認が必要です")
            except (TypeError, ValueError):
                errors.append(f"{index}件目: 信頼度の形式が不正です")
        start, end = row.get("start_time"), row.get("end_time")
        for value in (start, end):
            if value not in (None, "") and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(value)):
                errors.append(f"{index}件目: 時刻形式が不正です")
                break
        if start and end and re.fullmatch(r"\d{2}:\d{2}", str(start)) and re.fullmatch(r"\d{2}:\d{2}", str(end)) and str(end) < str(start):
            errors.append(f"{index}件目: 終了時刻が開始時刻より前です")
        key = (event_day.isoformat(), title, str(start or ""), str(end or ""))
        if key in seen:
            errors.append(f"{index}件目: 重複イベントです")
        seen.add(key)
    return errors

def _get(url: str, timeout: int = 25) -> requests.Response:
    response = requests.get(url, timeout=timeout, headers={
        "User-Agent": "Mozilla/5.0 (compatible; EdogawaEventCalendar/3)",
        "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
    })
    response.raise_for_status()
    return response


def _month_from_title(title: str, app: Any) -> tuple[int, int] | None:
    text = app.era_to_western(title)
    text = re.sub(r"[（(]令和\s*\d{1,2}[）)]", "", text)
    match = re.search(r"(20\d{2})\s*年[^0-9]{0,12}(\d{1,2})\s*月", text)
    if not match:
        match = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月", text)
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    return (year, month) if 1 <= month <= 12 else None


def _discover_month_pages(html: str, app: Any) -> list[dict[str, str]]:
    """一覧から見つかった月間予定表のうち、今月から先12か月分。"""
    pages = _all_month_pages(html, app)
    # 取得対象は当月から先12か月。過去の年度アーカイブをGeminiに送らず、
    # 無料枠の消費と過去予定の再登録を防ぐ。
    current = (app.TODAY.year, app.TODAY.month)
    upper_index = current[0] * 12 + current[1] + 12
    selected = [p for p in pages
                if current[0] * 12 + current[1] <= int(p["year"]) * 12 + int(p["month"]) <= upper_index]
    return sorted(selected, key=lambda x: (int(x["year"]), int(x["month"])))


def _all_month_pages(html: str, app: Any) -> list[dict[str, str]]:
    """期間で絞らずに、一覧から見つかった月間予定表ページすべて。"""
    soup = BeautifulSoup(html, "html.parser")
    pages: dict[str, dict[str, str]] = {}
    # 年月の見出しを含むリンクを優先。月ページのURLは公式サイトのリンクからのみ取得する。
    for anchor in soup.find_all("a", href=True):
        title = app.norm(anchor.get_text(" ", strip=True) or anchor.get("title", ""))
        href = urljoin(INDEX_URL, anchor["href"].strip())
        if "大会等予定表" not in title and "大会等予定表" not in app.norm(anchor.parent.get_text(" ", strip=True) if anchor.parent else ""):
            continue
        month = _month_from_title(title + " " + app.norm(anchor.parent.get_text(" ", strip=True) if anchor.parent else ""), app)
        if not month or urlparse(href).netloc != urlparse(INDEX_URL).netloc:
            continue
        pages[href] = {"url": href, "title": title or f"{month[0]}年{month[1]}月大会等予定表",
                       "year": str(month[0]), "month": str(month[1])}
    # 詳細ページURLをリンクから取れないCMS変更時は、トップページ内の年月見出し直下の画像を使う。
    if not pages:
        month = _month_from_title(soup.get_text(" ", strip=True), app)
        if month:
            pages[INDEX_URL] = {"url": INDEX_URL, "title": f"{month[0]}年{month[1]}月大会等予定表",
                                "year": str(month[0]), "month": str(month[1])}
    return sorted(pages.values(), key=lambda x: (int(x["year"]), int(x["month"])))


def _assets_for_page(html: str, page_url: str) -> list[tuple[str, bytes, str]]:
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    soup = soup.find("main") or soup.find("article") or soup.body or soup
    urls: list[str] = []
    for node in soup.find_all("img"):
        src = node.get("src") or node.get("data-src") or node.get("data-original")
        if src:
            full = urljoin(page_url, src.strip())
            if urlparse(full).scheme in ("http", "https"):
                urls.append(full)
    for anchor in soup.find_all("a", href=True):
        href = urljoin(page_url, anchor["href"].strip())
        if urlparse(href).path.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp")):
            urls.append(href)
    out: list[tuple[str, bytes, str]] = []
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        path = urlparse(url).path.lower()
        if _CHROME_ASSET_RE.search(path):
            continue  # ボタン・メニュー・ロゴ等の装飾画像はGeminiに送らない（無料枠の節約と誤読防止）
        if len(out) >= MAX_ASSETS_PER_PAGE:
            break
        try:
            response = _get(url, timeout=25)
            data = response.content
            if not data or len(data) > MAX_ASSET_BYTES:
                continue
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if path.endswith(".pdf") or content_type == "application/pdf":
                mime = "application/pdf"
            elif path.endswith(".png") or content_type == "image/png":
                mime = "image/png"
            elif path.endswith(".webp") or content_type == "image/webp":
                mime = "image/webp"
            else:
                mime = "image/jpeg"
            if mime == "application/pdf" or mime.startswith("image/"):
                out.append((url, data, mime))
        except Exception:
            continue
    return out


def _gemini_extract(client: Any, page: dict[str, str], assets: list[tuple[str, bytes, str]], page_text: str) -> dict[str, Any]:
    from google.genai import types

    year, month = int(page["year"]), int(page["month"])
    prompt = f"""あなたは日本の野球場の月間予定表を読み取るデータ抽出器です。
対象施設はオーエンススタジアム江戸川（江戸川区球場）、対象月は{year}年{month}月です。
添付の公式予定表画像/PDFとページ本文を読み、表の行・列・曜日・日付の対応を保って全予定を抽出してください。

重要なルール:
- 表の見出しにある年・月を基準にし、dateは必ず{year}-{month:02d}-DD形式にする。
- 1日に複数の大会・試合がある場合は、イベントを分けて複数件出す。
- 1つの行の「2日・9日」のように同じ大会が複数日に記載されている場合は、日付ごとに1件ずつ出す。
- 大会名、試合名、対戦カード、開始時刻・終了時刻は書かれている範囲で正確に抽出する。
- 予備日・予備日程はkind=reserve、休場・休館はclosure、整備・点検等はmaintenance。
- 通常の大会・試合はkind=event。空欄、単なる曜日、欄外の凡例はイベント化しない。
- 予定がない日を補完しない。表にある予定だけを抽出する。
- 年月が対象月と違う日付、読み取れない日付、推測した時刻は出力しない。
- 備考には対戦相手、予備日条件、雨天時対応など、表に明記された短い情報だけを入れる。
- weekdayは表の日付に対応して書かれている曜日1文字。書かれていなければ空文字。曜日と日付が食い違う読み取りは出力しない。
- confidenceは0.0〜1.0。判読しづらい文字や推測を含む行は低くする。
- 同じセルを重複して読み取らない。ただし同じ日に別試合がある場合は両方残す。
- 出力は指定JSONスキーマに従う。

ページ本文:
{page_text[:9000]}

資料URL:
{page['url']}
"""
    contents: list[Any] = [prompt]
    for _url, data, mime in assets:
        contents.append(types.Part.from_bytes(data=data, mime_type=mime))
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=EVENT_SCHEMA,
            temperature=0,
        ),
    )
    text = getattr(response, "text", None)
    if not text:
        raise RuntimeError("Gemini returned an empty response")
    parsed = json.loads(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
        raise ValueError("Gemini JSON schema mismatch: events array missing")
    return parsed


def _content_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["nav", "footer", "header", "aside", "script", "style", "form"]):
        el.decompose()
    node = soup.find("main") or soup.find("article") or soup.body or soup
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True))


def _load_cache() -> dict[str, Any]:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict[str, Any], used: set[str]) -> None:
    keep = {k: v for k, v in cache.items() if k in used}   # 使われなくなった古いエントリは捨てる
    try:
        CACHE_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _cache_key(kind: str, label: str, assets: list[tuple[str, bytes, str]], text: str) -> str:
    h = hashlib.sha256()
    for part in (PROMPT_VERSION, MODEL_NAME, kind, label, text[:6000]):
        h.update(part.encode("utf-8"))
    for _url, data, _mime in assets:
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


def _discover_posts(html: str, app: Any) -> list[dict[str, str]]:
    """月間予定表以外の告知記事（試合概要・大会開催のお知らせ等）。掲載日が新しいものだけ。"""
    soup = BeautifulSoup(html, "html.parser")
    posts: list[dict[str, str]] = []
    headings = soup.find_all(["h1", "h2", "h3", "h4"])
    for heading in headings:
        anchor = heading.find("a", href=True)
        if not anchor:
            continue
        title = app.norm(anchor.get_text(" ", strip=True))
        url = urljoin(INDEX_URL, anchor["href"].strip())
        if not title or "大会等予定表" in title or urlparse(url).netloc != urlparse(INDEX_URL).netloc:
            continue
        pieces: list[str] = []
        for node in heading.next_elements:
            if node is heading or getattr(node, "name", None) is None and node in heading.strings:
                continue
            if getattr(node, "name", None) in ("h1", "h2", "h3", "h4") and node is not heading:
                break
            if isinstance(node, str):
                pieces.append(node.strip())
            if sum(len(x) for x in pieces) > 3000:
                break
        body = app.norm(" ".join(x for x in pieces if x))
        m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*掲載記事", body)
        if not m:
            continue
        try:
            posted = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if (app.TODAY - posted).days > POST_MAX_AGE_DAYS:
            continue
        posts.append({"title": title, "url": url, "posted": posted.isoformat(), "text": body[:3000]})
    return posts


def _gemini_extract_post(client: Any, post: dict[str, str]) -> dict[str, Any]:
    from google.genai import types

    prompt = f"""あなたは野球場の告知記事から開催予定を取り出すデータ抽出器です。
対象施設はオーエンススタジアム江戸川（江戸川区球場）です。
この記事の掲載日は{post['posted']}です。『来週の日曜』『今度の土曜』のような相対的な日付は掲載日を基準に実際の日付へ変換してください。
年が書かれていない日付は、掲載日以降で最も近い日付と解釈してください。

ルール:
- 球場で開催される大会・試合・イベントだけを抽出する。他会場の予定、過去の実績、チケット販売開始日・申込期限は含めない。
- 1つの記事に複数の試合・日程があれば、日付・試合ごとに1件ずつ出す。
- dateはYYYY-MM-DD。開始・終了時刻はHH:MM（書かれていなければ空文字、推測しない）。
- weekdayは記事に書かれた曜日1文字（無ければ空文字）。曜日と日付が食い違う読み取りは出さない。
- confidenceは0.0〜1.0。相対日付の解釈や読み取りに不確かさがあれば低くする。
- 日付が特定できないものは出力しない。kindは通常event、予備日はreserve。
- 出力は指定JSONスキーマに従う。

記事タイトル: {post['title']}
記事本文:
{post['text']}
"""
    response = client.models.generate_content(
        model=MODEL_NAME, contents=[prompt],
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=EVENT_SCHEMA, temperature=0))
    text = getattr(response, "text", None)
    if not text:
        raise RuntimeError("Gemini returned an empty response")
    parsed = json.loads(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
        raise ValueError("Gemini JSON schema mismatch: events array missing")
    return parsed


def _accept_rows(app: Any, parsed: dict[str, Any], url: str, month: tuple[int, int] | None,
                 asset_urls: list[str], month_status: dict[str, Any], events: list[Any],
                 seen: set[tuple[str, str, str]]) -> None:
    """Geminiの出力行を検証して Event 化する。month 指定時はその年月以外の日付を除外。"""
    for row in parsed["events"]:
        try:
            event_date = date.fromisoformat(str(row.get("date", "")))
            if month and (event_date.year, event_date.month) != month:
                raise ValueError("date_outside_target_month")
            title = app.norm(row.get("title", ""))
            if not title or title in {"-", "―", "なし", "予定なし"}:
                raise ValueError("empty_title")
            start_time = app.norm(row.get("start_time", "")) or None
            end_time = app.norm(row.get("end_time", "")) or None
            for value in (start_time, end_time):
                if value and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                    raise ValueError("invalid_time")
            weekday = row.get("weekday")
            if weekday and str(weekday).strip() != "月火水木金土日"[event_date.weekday()]:
                raise ValueError("weekday_mismatch")
            confidence = row.get("confidence")
            if confidence is not None:
                try:
                    low = float(confidence) < 0.8
                except (TypeError, ValueError):
                    raise ValueError("invalid_confidence")
                if low:
                    raise ValueError("low_confidence")
            kind = app.norm(row.get("kind", "event")).lower()
            prefix = {"reserve": "【予備日】", "closure": "【休場】", "maintenance": "【整備】"}.get(kind, "")
            if prefix and not title.startswith(prefix):
                title = prefix + title
            notes = app.norm(row.get("notes", ""))
            ev = app.make_event(title, (event_date, event_date), VENUE, ADDRESS, url, SOURCE_NAME,
                                category="区内スポーツ", start_time=start_time, end_time=end_time,
                                description=notes, priority=2)
            if not ev:
                raise ValueError(app.diagnose_rejection(title, (event_date, event_date), VENUE, ADDRESS, url, notes))
            key = (ev.start_date, app._title_fingerprint(ev.title), ev.start_time or "")
            if key in seen:
                raise ValueError("duplicate")
            seen.add(key)
            ev.source_urls = sorted(set(ev.source_urls + [INDEX_URL] + asset_urls))
            events.append(ev)
            month_status["accepted"] += 1
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            month_status["rejected"][reason] = month_status["rejected"].get(reason, 0) + 1


def collect_stadium_events(app: Any) -> tuple[list[Any], dict[str, Any]]:
    """公式の月別画像/PDFと告知記事をGeminiで解釈し、検証済みEventだけを返す。"""
    status: dict[str, Any] = {"name": SOURCE_NAME, "url": INDEX_URL, "status": "not_configured",
                              "model": MODEL_NAME, "tier": "free_only", "accepted": 0,
                              "months": [], "posts": [], "rejected": {}}
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        status["note"] = "GEMINI_API_KEY未設定のためGemini処理をスキップ"
        return [], status
    try:
        from google import genai
    except Exception as exc:
        status.update({"status": "dependency_missing", "error": str(exc)})
        return [], status
    try:
        index_html = _get(INDEX_URL).text
        pages = _discover_month_pages(index_html, app)
        all_pages = _all_month_pages(index_html, app)
        posts = _discover_posts(index_html, app)
        status["discovered_month_pages"] = len(pages)
        status["discovered_posts"] = len(posts)
        if all_pages:
            latest = max(all_pages, key=lambda x: (int(x["year"]), int(x["month"])))
            status["latest_published_month"] = f"{latest['year']}-{int(latest['month']):02d}"
        if not pages and not posts:
            if all_pages:
                status.update({"status": "no_schedule_yet",
                               "note": f"今月以降の月間予定表はまだ公開されていません（最新は{status['latest_published_month']}分）。"
                                       "公開されれば自動で取り込みます。"})
            else:
                status.update({"status": "no_month_pages", "error": "公式ページから年月付き予定表リンクを発見できません"})
            return [], status
        client = genai.Client(api_key=api_key)
        cache = _load_cache()
        used: set[str] = set()
        events: list[Any] = []
        raw_log: dict[str, Any] = {}
        seen: set[tuple[str, str, str]] = set()
        for page in pages:
            label = f"{page['year']}-{int(page['month']):02d}"
            month_status: dict[str, Any] = {"title": page["title"], "url": page["url"], "assets": 0,
                                            "accepted": 0, "rejected": {}}
            try:
                page_response = _get(page["url"])
                page_text = _content_text(page_response.text)
                assets = _assets_for_page(page_response.text, page["url"])
                month_status["assets"] = len(assets)
                if not assets:
                    month_status["status"] = "no_schedule_assets"
                    status["months"].append(month_status)
                    continue
                key = _cache_key("month", label, assets, page_text)
                used.add(key)
                if key in cache:
                    parsed, month_status["cache"] = cache[key], "hit"
                else:
                    parsed, month_status["cache"] = _gemini_extract(client, page, assets, page_text), "miss"
                    cache[key] = parsed
                raw_log[label] = {"url": page["url"], "assets": [a[0] for a in assets], "gemini": parsed}
                month_status["extracted"] = len(parsed["events"])
                month_status["sample"] = [f"{r.get('date')} {r.get('title')}" for r in parsed["events"][:3]]
                _accept_rows(app, parsed, page["url"], (int(page["year"]), int(page["month"])),
                             [a[0] for a in assets], month_status, events, seen)
                month_status["status"] = "ok" if month_status["accepted"] else "zero_valid_events"
            except Exception as exc:
                month_status["status"] = "failed"
                month_status["error"] = f"{type(exc).__name__}: {exc}"
            status["months"].append(month_status)
            print(f"[GEMINI] {label}: assets={month_status.get('assets')} cache={month_status.get('cache', '-')} "
                  f"extracted={month_status.get('extracted', 0)} accepted={month_status['accepted']} "
                  f"rejected={month_status['rejected']} status={month_status.get('status')} {month_status.get('error', '')}")
        for post in posts[:MAX_POSTS_PER_RUN]:
            post_status: dict[str, Any] = {"title": post["title"], "url": post["url"], "posted": post["posted"],
                                           "accepted": 0, "rejected": {}}
            try:
                key = _cache_key("post", post["url"], [], post["posted"] + post["text"])
                used.add(key)
                if key in cache:
                    parsed, post_status["cache"] = cache[key], "hit"
                else:
                    parsed, post_status["cache"] = _gemini_extract_post(client, post), "miss"
                    cache[key] = parsed
                raw_log[f"post:{post['url']}"] = {"posted": post["posted"], "gemini": parsed}
                post_status["extracted"] = len(parsed["events"])
                _accept_rows(app, parsed, post["url"], None, [], post_status, events, seen)
                post_status["status"] = "ok" if post_status["accepted"] else "zero_valid_events"
            except Exception as exc:
                post_status["status"] = "failed"
                post_status["error"] = f"{type(exc).__name__}: {exc}"
            status["posts"].append(post_status)
            print(f"[GEMINI] post {post['posted']} {post['title'][:24]}: cache={post_status.get('cache', '-')} "
                  f"extracted={post_status.get('extracted', 0)} accepted={post_status['accepted']} "
                  f"rejected={post_status['rejected']} {post_status.get('error', '')}")
        _save_cache(cache, used)
        if raw_log:
            try:
                RAW_OUTPUT.write_text(json.dumps(raw_log, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        status["accepted"] = len(events)
        status["status"] = "ok" if events else "zero_valid_events"
        return events, status
    except Exception as exc:
        status.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        return [], status
