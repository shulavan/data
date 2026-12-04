# 江戸川双六・江戸川イベントiCal 共通の「場所マスタ」 edogawa-places.json を作ります
#   使い方: python3 build_places.py <データのフォルダ> <出力フォルダ> [確認用レポートのフォルダ]
#   ・各ファイルの場所（名前・住所・緯度経度）を1つの一覧にまとめ、同じ場所は1件にして固定のID（ep_xxxxxxxx）を付けます
#   ・すでに出力フォルダに edogawa-places.json があれば、そのIDを引き継ぎます（IDは変わりません）
#   ・元の個別ファイル（conveni.json など）が無い出どころは、edogawa-places.json の中の記録（refs）から作り直します。
#     ある出どころのデータを新しくしたいときだけ、元の形のファイル（例: 新しい conveni.json）をデータのフォルダに置いて実行してください。
#   例（data リポジトリで）: python3 tools/build_places.py . .
import json, sys, re, math, hashlib, unicodedata, collections, os, datetime

SRC_DIR, OUT_DIR = sys.argv[1], sys.argv[2]
REPORT_DIR = sys.argv[3] if len(sys.argv) > 3 else None   # 3つ目にフォルダを指定したときだけ、確認用の places_report.json・places_review.csv を書きます
def ld(name):
    with open(os.path.join(SRC_DIR, name), encoding='utf-8') as f: return json.load(f)

# ---------- 正規化 ----------
KN = {'〇':0,'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
def kan2num(s):
    def conv(m):
        t = m.group(0); n = 0; cur = 0
        for ch in t:
            if ch == '十': n += (cur or 1) * 10; cur = 0
            else: cur = KN[ch]
        return str(n + cur)
    return re.sub(r'[〇一二三四五六七八九十]+(?=丁目|番|号)', conv, s)
def nfkc(s): return unicodedata.normalize('NFKC', str(s or '')).strip()
def norm_name(s):
    s = nfkc(s).lower()
    s = re.sub(r'[\s・･\-‐―ー−–—_/、。,.「」『』"\'’]', '', s)
    s = s.replace('ヶ', 'ケ').replace('ヵ', 'カ').replace('の', '')
    return s
def base_name(s):
    # かっこの中（支店名・地名・オープン日など）を除いた名前
    return norm_name(re.sub(r'[（(\[［【].*?[）)\]］】]', '', nfkc(s)))
def norm_addr(s):
    s = nfkc(s)
    s = re.sub(r'^(東京都)?(江戸川区)?', '', s)
    s = kan2num(s)
    s = re.sub(r'(\d+)丁目', r'\1-', s); s = re.sub(r'(\d+)番地?', r'\1-', s); s = re.sub(r'(\d+)号', r'\1', s)
    s = re.sub(r'[\s　]', '', s); s = re.sub(r'-+', '-', s).strip('-')
    m = re.match(r'^([^\d]+?)(\d[\d-]*)', s)
    return (m.group(1) + m.group(2).strip('-')) if m else ''
def dist(a, b):
    if a['lat'] is None or b['lat'] is None: return math.inf
    R = 6371000; p1, p2 = math.radians(a['lat']), math.radians(b['lat'])
    dp, dl = p2 - p1, math.radians(b['lng'] - a['lng'])
    h = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(h))
def num(v):
    try:
        v = float(v); return v if math.isfinite(v) and v else None
    except: return None

# ---------- 読み込み（出どころ・分類つき） ----------
#   各出どころは、元のファイルがデータのフォルダにあればそこから、無ければ今の edogawa-places.json の中（refs）から読みます。
#   （元のファイルを消したあとも作り直せます。新しいデータに入れかえたいときだけ、元の形のファイルを置いてください）
SOURCES = {
  'game':     {'file':'sugoroku-data.json', 'label':'江戸川双六 ゲーム内データ（facilities・destinations）', 'license':'', 'attribution':''},
  'opendata': {'file':'edogawa-opendata.json', 'label':'江戸川区オープンデータ（地図データ）', 'license':'CC BY 4.0', 'attribution':'江戸川区オープンデータ（CC BY 4.0）を加工して作成'},
  'hotels':   {'file':'edogawa-hotels.json', 'label':'楽天トラベル（楽天ウェブサービス）', 'license':'', 'attribution':'Supported by 楽天ウェブサービス'},
  'conveni':  {'file':'conveni.json', 'label':'コンビニ', 'license':'', 'attribution':''},
  'pachinko': {'file':'pachinko.json', 'label':'パチンコ店', 'license':'', 'attribution':''},
  'fishing':  {'file':'fishing.json', 'label':'釣り場', 'license':'', 'attribution':''},
  'sento':    {'file':'publicBus.json', 'label':'銭湯（publicBus.json）', 'license':'', 'attribution':''},
  'venues':   {'file':'edogawa_venues.json', 'label':'江戸川イベントiCal 会場辞書（iCal生成が追加・更新します）', 'license':'', 'attribution':''},
}
recs = []
def add(src, cat, idx, name, addr, lat, lng, extra=None, quality=None, aliases=()):
    name = nfkc(name)
    if not name: return
    recs.append({'src':src, 'cat':cat, 'idx':idx, 'name':name, 'address':nfkc(addr), 'lat':num(lat), 'lng':num(lng),
                 'extra':extra or {}, 'q':quality, 'aliases':[nfkc(a) for a in aliases if a and nfkc(a) != name]})
def has_file(name): return os.path.exists(os.path.join(SRC_DIR, name))
OLD = None
for mp in (os.path.join(OUT_DIR, 'edogawa-places.json'), os.path.join(SRC_DIR, 'edogawa-places.json')):
    if os.path.exists(mp): OLD = json.load(open(mp, encoding='utf-8')); break
META = {k: dict(((OLD or {}).get('sources', {}).get(k, {}) or {}).get('meta', {})) for k in SOURCES}
def from_master(src):
    for p in (OLD or {}).get('places', []):
        for r in p.get('refs', []):
            if r.get('src') != src: continue
            x = r.get('x') or {}
            ll = r.get('ll') or ([x['lat'], x['lng']] if src == 'venues' and 'lat' in x else [p.get('lat'), p.get('lng')])   # 古い形（会場の x.lat）にも対応
            cat = r.get('c') or next((c.split(':', 1)[1] for c in p.get('cats', []) if c.startswith(src + ':')), src)
            add(src, cat, r.get('i', 0), r['name'], r['a'] if 'a' in r else p.get('address'),
                ll[0], ll[1], r.get('x') if src != 'venues' else None, quality=r.get('q') or x.get('q') or (p.get('coord') if src == 'venues' else None),
                aliases=p.get('aliases', []) if src == 'venues' else ())
def meta_of(d, skip): return {k: v for k, v in d.items() if k not in skip and not isinstance(v, (list, dict))} if isinstance(d, dict) else {}
def strip(x, keys): return {k: v for k, v in x.items() if k not in keys}

S = ld('sugoroku-data.json') if has_file('sugoroku-data.json') else {}
if S.get('facilities') or S.get('destinations'):
    i = 0
    for cat, lst in S.get('facilities', {}).items():
        for x in lst: add('game', 'facilities.' + cat, i, x['name'], x.get('address'), x['lat'], x['lng'], strip(x, ('name','lat','lng','address'))); i += 1
    for cat, lst in S.get('destinations', {}).items():
        for x in lst: add('game', 'destinations.' + cat, i, x['name'], x.get('address'), x['lat'], x['lng'], strip(x, ('name','lat','lng','address'))); i += 1
else: from_master('game')
if has_file('edogawa-opendata.json'):
    O = ld('edogawa-opendata.json'); META['opendata'] = meta_of(O, ()); i = 0
    for cat, lst in O['groups'].items():
        for x in lst: add('opendata', cat, i, x['name'], x.get('address'), x['lat'], x['lng'], strip(x, ('name','lat','lng','address'))); i += 1
else: from_master('opendata')
if has_file('edogawa-hotels.json'):
    H = ld('edogawa-hotels.json'); META['hotels'] = meta_of(H, ('count',))
    for i, x in enumerate(H['hotels']): add('hotels', 'hotel', i, x['name'], x.get('address'), x['lat'], x['lng'], strip(x, ('name','lat','lng','address')))
else: from_master('hotels')
JP = {'conveni':('conveni.json', '店舗名'), 'pachinko':('pachinko.json', '店舗名'), 'fishing':('fishing.json', '場所名'), 'sento':('publicBus.json', '銭湯名')}
for src, (fn, nk) in JP.items():
    if has_file(fn):
        for i, x in enumerate(ld(fn)): add(src, src, i, x[nk], x.get('住所'), x['緯度'], x['経度'], strip(x, (nk, '住所', '緯度', '経度')))
    else: from_master(src)
if has_file('edogawa_venues.json'):
    # 移行前：iCal の会場辞書（edogawa_venues.json）から
    V = ld('edogawa_venues.json')
    by_name = collections.defaultdict(list)
    for alias, v in V.items(): by_name[(v['name'], v.get('address',''), v.get('latitude'), v.get('longitude'))].append(alias)
    for i, ((name, addr, lat, lng), aliases) in enumerate(by_name.items()):
        v = V[aliases[0]]
        add('venues', 'venue', i, name, addr, lat, lng, quality=v.get('coordinate_quality'), aliases=aliases)
else: from_master('venues')

# ---------- 同じ場所をまとめる ----------
for r in recs: r['nn'] = norm_name(r['name']); r['bn'] = base_name(r['name']); r['ak'] = norm_addr(r['address'])
parent = list(range(len(recs)))
def find(i):
    while parent[i] != i: parent[i] = parent[parent[i]]; i = parent[i]
    return i
WHY = []
idx_n = collections.defaultdict(list); idx_b = collections.defaultdict(list); idx_a = collections.defaultdict(list)
for i, r in enumerate(recs):
    idx_n[r['nn']].append(i)
    if len(r['bn']) >= 3: idx_b[r['bn']].append(i)
    if r['ak']: idx_a[r['ak']].append(i)
REVIEW = []
srcs = [{r['src']} for r in recs]
def union(i, j, why, d):
    a, b = find(i), find(j)
    if a == b: return True
    if (srcs[a] & srcs[b]) and d > 30: return False   # 同じ出どころどうしは、ほぼ同じ地点（30m以内）でなければ別の場所
    parent[b] = a; srcs[a] |= srcs[b]; WHY.append((i, j, why)); return True
NOISE = re.compile(r'^\((医|医療法人|社福|福)\)|^(医療法人(社団|財団)?\S*?\s)|\((私立|区立|都立|仮称)\)|^\(仮称\)|^認定こども園|^(東京都立|都立|江戸川区立|区立|江戸川区)|本園$|本館$')
def core(name): return norm_name(NOISE.sub('', nfkc(name).replace('（', '(').replace('）', ')')).strip())
PARKISH = re.compile(r'(公園|親水公園|緑道|広場|緑地|河川敷|堤)$')
cand = []
def has(r): return r['lat'] is not None
for key, ids in idx_n.items():
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            i, j = ids[a], ids[b]; ri, rj = recs[i], recs[j]; d = dist(ri, rj)
            same_addr = bool(ri['ak']) and ri['ak'] == rj['ak'] and bool(re.search(r'\d', ri['ak']))
            if d <= 300: cand.append((d, i, j, 'same_name<=300m', d))
            elif has(ri) and has(rj) and same_addr and d <= 1500: cand.append((300 + d, i, j, 'same_name_same_addr(位置ずれ)', 0))
            elif d == math.inf:
                if same_addr: cand.append((0, i, j, 'same_name_same_addr', 0))
                elif len([k for k in ids if has(recs[k])]) <= 1: cand.append((1, i, j, 'same_name_unique', 0))
                else: REVIEW.append(('同名・位置なし（候補が複数）', i, j, None))
            elif ri['src'] != rj['src'] and PARKISH.search(ri['name']) and d <= 3500: cand.append((1000 + d, i, j, 'same_name_park', 0))
            else: REVIEW.append(('同名だが離れている（別の場所）', i, j, round(d)))
# かっこを除いた名前が、かっこの無いほうの名前と同じで 150m 以内（例: つるの湯(船堀) と つるの湯）
for key, ids in idx_b.items():
    plain = [i for i in ids if recs[i]['nn'] == key]
    for i in plain:
        for j in ids:
            if j in plain: continue
            d = dist(recs[i], recs[j])
            if d <= 150: cand.append((2000 + d, i, j, 'base_name<=150m', d))
# 「(医)」「(私立)」「区立」などを除いた名前が同じ
idx_c = collections.defaultdict(list)
for i, r in enumerate(recs):
    c = core(r['name'])
    if len(c) >= 2 and c != r['nn']: idx_c[c].append(i)
for c, ids in idx_c.items():
    for j in idx_n.get(c, []) + ids:
        for i in ids:
            if i == j: continue
            ri, rj = recs[i], recs[j]; d = dist(ri, rj)
            same_addr = bool(ri['ak']) and ri['ak'] == rj['ak']
            if d <= 150 or (same_addr and d <= 1500) or (d == math.inf and same_addr): cand.append((3000 + (0 if d == math.inf else d), i, j, 'same_core_name', 0 if d == math.inf else d))
cand.sort(key=lambda x: x[0])
for sc, i, j, why, d in cand:
    if not union(i, j, why, d): REVIEW.append(('同じ出どころに同名が複数（近いほうとまとめました）', i, j, None if d == math.inf else round(d)))
# 同じ住所なのに名前がちがうもの（別の施設として残します）
for key, ids in idx_a.items():
    if not re.search(r'\d+-\d+', key): continue
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            i, j = ids[a], ids[b]
            if find(i) != find(j) and recs[i]['src'] != recs[j]['src']: REVIEW.append(('同じ住所・名前ちがい（別の施設として残します）', i, j, None))

# ---------- 1件にまとめる ----------
PRI = ['opendata', 'game', 'venues', 'hotels', 'conveni', 'pachinko', 'fishing', 'sento']   # 位置・名前の優先順
QPRI = {'tokyo_open_data':0, 'address_geocoded_gsi':1, 'address_geocoded_gsi_block':2}
groups = collections.defaultdict(list)
for i in range(len(recs)): groups[find(i)].append(i)
old = {}
op = os.path.join(OUT_DIR, 'edogawa-places.json')
for p in (OLD or {}).get('places', []):
    for s in p.get('refs', []): old.setdefault((s['src'], s['name']), p['id'])
places = []; used_ids = set()
for g, ids in groups.items():
    rs = [recs[i] for i in ids]
    def pri(r): return (r['lat'] is None, PRI.index(r['src']), QPRI.get(r['q'], 5), len(r['name']))
    rs.sort(key=pri)
    main = rs[0]
    named = sorted(rs, key=lambda r: (PRI.index(r['src']), len(r['name'])))
    name = named[0]['name']
    addr = next((r['address'] for r in sorted(rs, key=lambda r: -len(r['address'])) if re.search(r'\d', r['address'])), main['address'])
    if addr and not addr.startswith('東京都'): addr = ('東京都' if addr.startswith('江戸川区') else '東京都江戸川区') + addr
    aliases = []
    for r in rs:
        for a in [r['name']] + r['aliases']:
            if a != name and a not in aliases: aliases.append(a)
    pid = next((old[(r['src'], r['name'])] for r in rs if (r['src'], r['name']) in old), None)
    if not pid or pid in used_ids:
        h = hashlib.sha1((norm_name(name) + '|' + (f"{main['lat']:.4f},{main['lng']:.4f}" if main['lat'] is not None else norm_addr(addr))).encode()).hexdigest()
        k = 8
        while 'ep_' + h[:k] in used_ids: k += 1
        pid = 'ep_' + h[:k]
    used_ids.add(pid)
    p = {'id':pid, 'name':name}
    if aliases: p['aliases'] = aliases
    p['address'] = addr or ''
    p['lat'] = round(main['lat'], 6) if main['lat'] is not None else None
    p['lng'] = round(main['lng'], 6) if main['lng'] is not None else None
    p['coord'] = ('none' if main['lat'] is None else main['q'] or main['src'])
    p['cats'] = sorted({r['src'] + ':' + r['cat'] for r in rs})
    refs = []
    for r in sorted(rs, key=lambda r: (PRI.index(r['src']), r['idx'])):
        ref = {'src':r['src'], 'c':r['cat'], 'i':r['idx'], 'name':r['name']}
        if r['extra']: ref['x'] = r['extra']
        if r['address'] != p['address'] and r['address']: ref['a'] = r['address']          # 元データでの住所（マスタの住所とちがうとき）
        if r['lat'] is not None and (p['lat'] is None or dist(r, {'lat':p['lat'], 'lng':p['lng']}) > 1):
            ref['ll'] = [round(r['lat'], 6), round(r['lng'], 6)]                            # 元データでの位置（マスタの位置とちがうとき）
        if r['src'] == 'venues' and r['q']: ref['q'] = r['q']
        refs.append(ref)
    p['refs'] = refs
    places.append(p)
places.sort(key=lambda p: (p['cats'][0], p['name']))

out = {
  'version':'1.0',
  'updated':datetime.date.today().isoformat(),
  'note':'江戸川双六・江戸川イベントiCal 共通の場所マスタ。id は固定（ep_xxxxxxxx）。lat/lng はまとめた位置。cats は「出どころ:分類」。refs は元データでの記録（src 出どころ・c 分類・i 元の並び順・name 名前・x 追加の項目・a 元の住所・ll 元の位置）。',
  'sources':{k:{kk:vv for kk, vv in v.items() if kk != 'file'} | ({'meta':META[k]} if META.get(k) else {}) for k, v in SOURCES.items()},
  'places':places,
}
os.makedirs(OUT_DIR, exist_ok=True)
with open(op, 'w', encoding='utf-8') as f: json.dump(out, f, ensure_ascii=False, separators=(',', ':'))

# ---------- レポート ----------
rep = {'records':len(recs), 'places':len(places),
       'by_src':collections.Counter(r['src'] for r in recs),
       'merged_groups':sum(1 for ids in groups.values() if len(ids) > 1),
       'venues_total':sum(1 for r in recs if r['src'] == 'venues'),
       'venues_linked_to_game_data':sum(1 for p in places if any(c.startswith('venues:') for c in p['cats']) and any(not c.startswith('venues:') for c in p['cats'])),
       'venues_got_coords':sum(1 for p in places if any(c.startswith('venues:') for c in p['cats']) and p['lat'] is not None and any(r['src'] == 'venues' for r in []) ),
       'no_coord':sum(1 for p in places if p['lat'] is None),
       'why':collections.Counter(w for _, _, w in WHY)}
# 位置がなかった会場のうち、ゲームのデータとまとめて位置がわかったもの
vg = 0
for ids in groups.values():
    rs = [recs[i] for i in ids]
    if any(r['src'] == 'venues' and r['lat'] is None for r in rs) and any(r['lat'] is not None for r in rs): vg += 1
rep['venues_got_coords'] = vg
if REPORT_DIR:
  with open(os.path.join(REPORT_DIR, 'places_report.json'), 'w', encoding='utf-8') as f:
    json.dump(rep, f, ensure_ascii=False, indent=1, default=dict)
REVIEW = [x for x in REVIEW if find(x[1]) != find(x[2]) or x[0].startswith('同じ出どころ')]
lines = ['種類\t名前A（出どころ）\t名前B（出どころ）\t距離m\t住所A\t住所B']
for kind, i, j, d in REVIEW:
    a, b = recs[i], recs[j]
    lines.append(f"{kind}\t{a['name']}（{a['src']}）\t{b['name']}（{b['src']}）\t{'' if d is None else d}\t{a['address']}\t{b['address']}")
if REPORT_DIR:
  with open(os.path.join(REPORT_DIR, 'places_review.csv'), 'w', encoding='utf-8-sig') as f: f.write('\n'.join(','.join('"' + c.replace('"', '""') + '"' for c in l.split('\t')) for l in lines) + '\n')   # Excelで開けるCSV
print(json.dumps(rep, ensure_ascii=False, default=dict))
print('review', len(REVIEW), collections.Counter(k for k, *_ in REVIEW))
