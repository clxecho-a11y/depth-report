#!/usr/bin/env python3
"""把 Grok bot 的「深度观看日报」Google 文件（HTML 匯出）轉成網頁用的 data.json。

用法：python3 parse_doc.py <doc.html> <輸出 data.json> [舊的 data.json]
- 每一份日報（以「深度观看日报（YYYY-MM-DD 周X）」開頭）變成 reports 裡的一筆。
- 文字轉成繁體（OpenCC s2twp）。
- 保留要點、其他頻道每一段文字的顏色，以及表格儲存格的底色。
- 舊的 data.json 裡的 insights（問題・結論・建議）會保留下來。
- 「附表：全部频道｜流量来源」（2026-12-31 起）→ report['traffic']：
  {window, cols, rows:[{channel, total, total_chg, c:[[觀看, 占比, 變化, 占比是否自訂指標], …]}], note}
"""
import html
import json
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from opencc import OpenCC

CC = OpenCC('s2twp')
CS = OpenCC('t2s')
TXT = {'#38761d': 'g', '#cc0000': 'r', '#b45f06': 'o', '#e69138': 'o', '#ff9900': 'o', '#6aa84f': 'g', '#ff0000': 'r'}
BG = {'#d9ead3': 'g', '#b6d7a8': 'g', '#f4cccc': 'r', '#ea9999': 'r', '#fce5cd': 'o', '#f9cb9c': 'o'}
KNOWN = ['新闻看点', '方伟时间', '天亮论政', '靖远开讲', '早安中国', '老北京茶馆', '真观点', '方菲时间', '薇羽看世间', '珍Talk', '大宇拍案惊奇', '鹏观天下']
HEAD = re.compile(r'深度观看日报（(\d{4}-\d{2}-\d{2})\s*(周.)?）')
WIN = re.compile(r'近\s*7\s*天\s*([\d/]+[–-][\d/]+)\s*对前\s*7\s*天\s*([\d/]+[–-][\d/]+)')


def tw(s):
    return CC.convert(s)


def style_color(st, key):
    m = re.search(r'(?<![-\w])' + key + r':(#[0-9a-fA-F]{3,6})', st or '')
    return m.group(1).lower() if m else None


def num(s):
    if s is None:
        return None
    t = s.replace('＋', '+').replace('−', '-').replace('–', '-').replace('±', '').replace(',', '')
    t = t.replace('\\', '').replace('%', '').replace('pp', '').strip()
    try:
        return float(t)
    except ValueError:
        return None


def clean(s):
    return re.sub(r'\s+', ' ', (s or '').replace('\xa0', ' ')).strip()


def segs_of(p):
    """段落 → [{t, c}]，c 是 g/r/o 或省略。合併相同顏色的相鄰片段。"""
    out = []
    for sp in p.find_all('span'):
        t = sp.get_text()
        if not t:
            continue
        c = TXT.get(style_color(sp.get('style'), 'color'))
        if out and out[-1].get('c') == c:
            out[-1]['t'] += t
        else:
            out.append({'t': t, 'c': c} if c else {'t': t})
    for s in out:
        s['t'] = tw(s['t'].replace('\xa0', ' '))
    if out:
        out[0]['t'] = out[0]['t'].lstrip()
        out[-1]['t'] = out[-1]['t'].rstrip()
    return [s for s in out if s['t']]


def marker_item(p):
    """「1. ■ 頻道：…」或「- ■ 頻道：…」→ {color, channel, segs}"""
    segs = segs_of(p)
    color = None
    for sp in p.find_all('span'):
        if '■' in sp.get_text():
            color = TXT.get(style_color(sp.get('style'), 'color'))
            break
    text = ''.join(s['t'] for s in segs)
    # 去掉開頭的編號、項目符號、方塊
    strip = re.match(r'^\s*(?:\d+\s*[\.、]\s*|[-•·]\s*)?■?\s*', text)
    n = strip.end() if strip else 0
    while n and segs:
        if len(segs[0]['t']) <= n:
            n -= len(segs[0]['t'])
            segs.pop(0)
        else:
            segs[0]['t'] = segs[0]['t'][n:]
            n = 0
    text = ''.join(s['t'] for s in segs)
    m = re.match(r'^([^：:，,\s]{2,12}?)(?:[：:]|\s|深度|新觀眾|直播)', text)
    ch = m.group(1) if m else ''
    if not color:
        cs = {x.get('c') for x in segs}
        color = next((c for c in ('o', 'r', 'g') if c in cs), None)
    return {'color': color, 'channel': ch, 'segs': segs}


def table_rows(tbl):
    rows = []
    for tr in tbl.find_all('tr'):
        cells = []
        for td in tr.find_all(['td', 'th']):
            cells.append({'t': clean(tw(td.get_text(' '))), 'bg': BG.get(style_color(td.get('style'), 'background-color'))})
        rows.append(cells)
    return rows


MAIN_KEYS = ['channel', 'views', 'deep_views', 'rate_day', 'rate7', 'rate_prev', 'rate_chg', 'main7', 'main_chg', 'shorts7', 'shorts_chg']
NEW_KEYS = ['channel', 'new7', 'new_prev', 'new_chg', 'share7', 'share_prev', 'share_chg', 'note']


def parse_table(rows, keys):
    out = []
    for cells in rows[1:]:
        if len(cells) < len(keys) - (1 if keys[-1] == 'note' else 0):
            continue
        r, bg = {}, {}
        for k, c in zip(keys, cells):
            if k in ('channel', 'note'):
                r[k] = c['t'].replace('**', '').strip()
            else:
                r[k] = num(c['t'])
            if c['bg']:
                bg[k] = c['bg']
        if r.get('channel'):
            if bg:
                r['bg'] = bg
            out.append(r)
    return out


def traffic_table(rows):
    """附表：每格「觀看 / 占比 / 變化」，合計格「觀看 / 變化」。"""
    if not rows:
        return None
    cols = [re.sub(r'[（(].*?[）)]', '', c['t']).strip() for c in rows[0][2:]]
    out = []
    for cells in rows[1:]:
        if len(cells) < 2 + len(cols):
            continue
        ch = cells[0]['t'].replace('**', '').strip()
        if not ch:
            continue
        tot = [x.strip() for x in cells[1]['t'].split('/')]
        r = {'channel': ch, 'total': num(tot[0]), 'total_chg': num(tot[1]) if len(tot) > 1 else None, 'c': []}
        for c in cells[2:2 + len(cols)]:
            parts = [x.strip() for x in c['t'].split('/')]
            dag = any('†' in x for x in parts)
            parts = [x.replace('†', '') for x in parts] + [None] * 3
            r['c'].append([num(parts[0]), num(parts[1]), num(parts[2]), dag])
        out.append(r)
    return {'cols': cols, 'rows': out} if out else None


def parse(path):
    soup = BeautifulSoup(open(path, encoding='utf-8').read(), 'lxml')
    body = soup.body
    blocks = [el for el in body.children if getattr(el, 'name', None) in ('p', 'table', 'h1', 'h2', 'h3', 'ul', 'ol', 'div')]
    # 有些段落包在 ul/ol/div 裡
    flat = []
    for el in blocks:
        if el.name in ('ul', 'ol', 'div'):
            flat.extend(x for x in el.find_all(['p', 'li', 'table'], recursive=True))
        else:
            flat.append(el)
    reports, cur, sec = [], None, None
    for el in flat:
        if el.name == 'table':
            if cur is None:
                continue
            rows = table_rows(el)
            if not rows:
                continue
            head = ''.join(c['t'] for c in rows[0])
            if sec == 'traffic':
                tt = traffic_table(rows)
                if tt:
                    cur['traffic'] = dict(cur.get('traffic') or {}, **tt)
                continue
            if '新觀眾' in head and ('佔比' in head or '占比' in head) and sec == 'new':
                cur['newv'] = parse_table(rows, NEW_KEYS)
            elif sec not in ('appendix', 'traffic') and (sec == 'main' or ('深度率' in head and 'Shorts' in head)):
                cur['main'] = parse_table(rows, MAIN_KEYS)
            continue
        raw = el.get_text()
        t0 = clean(raw)
        if not t0:
            continue
        t = CS.convert(t0)  # 文件後來改用繁體，比對一律用簡體
        m = HEAD.search(t)
        if m:
            cur = {'date': m.group(1), 'weekday': tw(m.group(2) or ''), 'highlights': [], 'main': [], 'newv': [],
                   'others': [], 'notes': [], 'method': '', 'top_n': None, 'window': None}
            reports.append(cur)
            sec = None
            continue
        if cur is None:
            continue
        if t.startswith('颜色：') or t.startswith('顏色：'):
            continue
        if re.match(r'^三个要点', t):
            sec = 'hl'
            n = re.search(r'前(.)个频道', t)
            cur['top_n'] = {'六': 6, '七': 7, '八': 8, '五': 5}.get(n.group(1)) if n else None
            continue
        if '｜' in t and '新观众' in t and '对前' in t:
            sec = 'new'
            w = WIN.search(t)
            if w and not cur['window']:
                cur['window'] = {'recent': w.group(1), 'prev': w.group(2)}
            continue
        if t.startswith('附表'):
            sec = 'appendix'
            if '流量来源' in t:
                sec = 'traffic'
                w = WIN.search(t)
                cur['traffic'] = {'window': {'recent': w.group(1), 'prev': w.group(2)} if w else None}
            continue
        if sec == 'traffic':
            if t.startswith('注：') or t.startswith('注:'):
                cur['traffic']['note'] = tw(t0)
            elif t.startswith('每格'):
                cur['traffic']['cell_note'] = tw(t0)
            continue
        if '｜' in t and '对前' in t:
            sec = 'main'
            w = WIN.search(t)
            if w:
                cur['window'] = {'recent': w.group(1), 'prev': w.group(2)}
            continue
        if t.startswith('其他频道'):
            sec = 'oth'
            continue
        if t.startswith('口径'):
            cur['method'] = tw(t0)
            sec = None
            continue
        if t.startswith('注：') or t.startswith('注:'):
            cur.setdefault('table_note', tw(t0))
            continue
        if t.startswith('数据说明') or t.startswith('我自己查过'):
            sec = 'note'
            if t != '我自己查过':
                cur['notes'].append(tw(t0))
            continue
        if '■' in t and sec == 'hl':
            cur['highlights'].append(marker_item(el))
            continue
        if sec == 'oth' and re.match(r'^[-•·]?\s*■?', t) and ('：' in t or '■' in t):
            it = marker_item(el)
            if it['channel']:
                cur['others'].append(it)
                continue
        if sec == 'note':
            cur['notes'].append(tw(t0))
            continue
        if sec == 'hl' and re.match(r'^\d', t):
            cur['highlights'].append(marker_item(el))
    # 頻道名稱以已知頻道為準（避免把「薇羽看世間無明顯異常」整句當頻道名）
    known = {r2['channel'] for r in reports for r2 in r['main']} | set(tw(x) for x in KNOWN)
    for r in reports:
        for it in r['highlights'] + r['others']:
            head = ''.join(x['t'] for x in it['segs'])[:24]
            hits = sorted((head.find(k), k) for k in known if 0 <= head.find(k) < 14)
            if hits:
                it['channel'] = '、'.join(k for _, k in hits)
    for r in reports:
        if r.get('traffic') is not None and not r['traffic'].get('rows'):
            del r['traffic']
    # 去掉重複日期（保留文件裡最先出現、也就是最新的那份）
    seen, out = set(), []
    for r in reports:
        if r['date'] in seen:
            continue
        seen.add(r['date'])
        out.append(r)
    return sorted(out, key=lambda r: r['date'])


def main():
    src, dst = sys.argv[1], sys.argv[2]
    old = {}
    if len(sys.argv) > 3:
        try:
            old = json.load(open(sys.argv[3], encoding='utf-8'))
        except (OSError, ValueError):
            old = {}
    reports = parse(src)
    data = {
        'reports': reports,
        'insights': old.get('insights', []),
        '_updated': datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M'),
    }
    json.dump(data, open(dst, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    last = reports[-1] if reports else {}
    print(f"共 {len(reports)} 份日報：{reports[0]['date'] if reports else '-'} ～ {last.get('date', '-')}")
    for r in reports[-3:]:
        print(r['date'], '要點', len(r['highlights']), '主表', len(r['main']), '新觀眾', len(r['newv']), '其他', len(r['others']),
              '流量來源', len((r.get('traffic') or {}).get('rows', [])))


if __name__ == '__main__':
    main()
