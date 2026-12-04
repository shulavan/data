# 江戸川区イベント iCal（v3.2.35）

江戸川区内のイベントを毎朝集めて、iCal（カレンダー）と地図用JSONを作るプログラムです。
江戸川双六の「今日のイベント」・地図の📅も、この iCal を読んでいます。

- 公開URL：**https://shulavan.github.io/data/events/edogawa_events.ics**
- 地図用JSON：https://shulavan.github.io/data/events/edogawa_events.json
- 実行の状態：https://shulavan.github.io/data/events/source_status.json

## 置き場所（shulavan/data）

```text
data/
├── .github/workflows/update_ical.yml  毎朝6時（日本時間）の自動更新。Actions から手動でも実行できます
├── edogawa-places.json                江戸川双六と共通の場所マスタ（新しい会場はここへ追加されます）
├── events/                            生成結果（公開用）
│   ├── edogawa_events.ics
│   ├── edogawa_events.json
│   └── source_status.json
├── ical/                              このプログラム
│   ├── edogawa_ical.py                本体（取得・判定・統合・出力）
│   ├── edogawa_places.py              場所マスタの読み書き・会場と場所の結びつけ
│   ├── edogawa_ai_sources.py          PDF・告知文を Gemini で読む取得元
│   ├── edogawa_stadium_gemini.py      江戸川区球場の予定表（画像）を Gemini で読む
│   ├── audit_ics.py                   生成した iCal の点検（Actions で実行・結果は参考）
│   ├── manual_events.json             手入力のイベント
│   ├── requirements.txt
│   ├── cache/                         自動で書き換わるキャッシュ（住所→座標、Gemini の結果）
│   └── tests/                         テスト（test_dates / test_core / test_sources / test_places）
└── tools/build_places.py              場所マスタを作り直すスクリプト
```

GitHub の設定：Secrets に `GEMINI_API_KEY`、Actions の Workflow permissions は「Read and write permissions」。

## 1回の実行でしていること

1. 取得：区公式カレンダー（区公式・子ども未来館・プロテクトミライ）、区のイベントCSV、図書館、総合文化センター、エコセンター、
   陸上競技場、各施設サイト（アリオ葛西・船堀シネパル・地下鉄博物館・関口美術館 など）、PDF・告知文（Gemini）、球場の予定表（Gemini）、
   手入力（manual_events.json）
2. 判定：江戸川区内の会場だけを残します（場所マスタの会場・住所・座標で確かめます）。日付が確定できないもの、公開日・申込期間だけのもの、
   会員向けの行事などは載せません。
3. 統合：同じイベントは1件にまとめます（区公式を最優先）。複数日の開催は、確かめられた開催日ごとに分けます（休館日は除外）。
4. 場所の結びつけ：会場を場所マスタの場所と名前で結びつけ、場所IDを付けます。名前の一致しない近くの施設には付けません。
5. 出力：開始日が60日以内のイベントだけを出力します。3つのファイルは同じ実行で作り、そろって置きかえます。

## iCal の主な項目

| 項目 | 内容 |
|---|---|
| `SUMMARY` | 「イベント名 [カテゴリ]」 |
| `LOCATION` / `GEO` | 会場・住所・座標（複数会場のイベントは座標なし） |
| `X-EDOGAWA-PLACE-ID` | 場所マスタ（data/edogawa-places.json）の場所ID。江戸川双六はこれで施設とイベントを結びつけます |
| `PRIORITY` | 複数日・定期開催は 9（目立ちにくく） |
| `X-EDOGAWA-EXECUTION-ID` / `X-EDOGAWA-GENERATED-AT` | 実行ID・生成時刻（JSON・状態ファイルと同じ値） |

## 手入力のイベント

GitHub Actions から接続できない公式サイトの催しは、`manual_events.json` に書きます（書き方はファイルの `_説明`）。
終了日を過ぎた行は自動で出なくなります。

## 手元でのテスト・実行（ical/ で）

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -t . -v      # 「今日」を 2026-11-26 に固定して実行します
python -u edogawa_ical.py --months 12
```

## 公開を止める条件

主な取得元が読めない・件数が大きく減った・座標のないイベントがある などのときは公開を中止し、公開中のファイルはそのままにします。
理由は `events/source_status_failed.json`（Actions の Artifacts）に残ります。

## 変更の記録

- v3.2.35：shulavan/games から shulavan/data へ引っ越し。会場辞書を江戸川双六と共通の場所マスタ（edogawa-places.json）に置きかえ、
  イベントに場所ID（X-EDOGAWA-PLACE-ID）を付ける。会場CSVの約460mずれた古い座標で、確かめた位置を上書きしない。テストを4ファイルにまとめる
- v3.2.34：地下鉄博物館（手入力・Gemini の URL参照）、関口美術館の会期の読み取り
- v3.2.33：船堀シネパルの上映作品、クボタスピアーズの月間スケジュール
- v3.2.32：AIで読んだ区の資料は区公式カレンダーより下位に
- v3.2.31：ミラクルマルシェ ほか（公開 ics の点検結果の修正）
- v3.2.30：地下鉄博物館
- v3.2.29：重複は区公式を最優先
- v3.2.28：アリオ葛西を詳細ページから取得、鶴岡市物産展の画像
- v3.2.27：鶴岡市（友好都市）物産展の復旧
- v3.2.26：会員・関係者向けの行事を除外
- v3.2.25：住所と座標の突き合わせ（安定版）
- v3.2.24：会場欄に別の施設名が含まれる場合
- v3.2.23：複数会場の誤判定
- v3.2.22：東京都OpenDataのイベント一覧CSVを廃止、PDF・告知文を Gemini で読む
- v3.2.21：CI失敗の修正、球場の予定表（Gemini）
- v3.2.20：複数会場イベントは座標なしで保持（誤った公開中止を解消）、PDFカード解析
- v3.2.18：公開対象を生成日から60日以内に
- v3.2.17：取得元の整理（公式カレンダー3系統・図書館・総合文化センター・エコセンター・陸上競技場 ほか）
- v3.2.13〜15：連続日の同じイベントを1件に、詳細ページの複数日程、CSVの詳細URL取得上限を拡大
- v3.2.12：えどがわ朝日創業塾は個別開催日だけを登録
- v3.2.6〜8：総合文化センターの月別カレンダー、SUMMARY を「イベント名 [カテゴリ]」に、開催日ごとの分割・休館日の除外
