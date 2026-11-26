# -*- coding: utf-8 -*-
"""
限购城市指标数据采集（公开源，只落 CSV，不建库）

城市：北京、上海、广州、深圳、杭州、天津、海南
字段：月份、城市、指标类型、配置方式、配置量、有效申请数、中签率、竞价均价、竞价最低价
规则：拿不到就写 gap_ledger，不用估算填；解析不确定的标 confidence。
"""
import csv
import hashlib
import os
import re
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, '_cache')
OCACHE = os.path.join(BASE, '_cache_ocr')
os.makedirs(CACHE, exist_ok=True)
os.makedirs(OCACHE, exist_ok=True)
HDR = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}

MONTHLY, GAPS = [], []
_OCR = None


def ocr_engine():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR = RapidOCR()
    return _OCR


def ocr_text(url):
    """图片 OCR，结果按 URL 缓存为文本"""
    key = hashlib.md5(url.encode()).hexdigest() + '.txt'
    p = os.path.join(OCACHE, key)
    if os.path.exists(p):
        return open(p, encoding='utf-8').read()
    raw = fetch_bytes(url)
    res, _ = ocr_engine()(raw)
    lines = [x[1] for x in (res or [])]
    t = '\n'.join(lines)
    open(p, 'w', encoding='utf-8').write(t)
    return t


def pdf_text(url):
    key = hashlib.md5(url.encode()).hexdigest() + '.pdf.txt'
    p = os.path.join(OCACHE, key)
    if os.path.exists(p):
        return open(p, encoding='utf-8').read()
    import fitz
    d = fitz.open(stream=fetch_bytes(url), filetype='pdf')
    t = '\n'.join(pg.get_text() for pg in d)
    open(p, 'w', encoding='utf-8').write(t)
    return t


def fetch_bytes(url):
    key = hashlib.md5(url.encode()).hexdigest() + '.bin'
    p = os.path.join(CACHE, key)
    if os.path.exists(p):
        return open(p, 'rb').read()
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=40) as f:
        b = f.read()
    open(p, 'wb').write(b)
    return b


def attachments(html, exts, page_url):
    out = []
    for u in re.findall(r'(?:src|href)="([^"]+)"', html):
        if u.lower().split('?')[0].endswith(exts) and 'templates/' not in u and '/images/' not in u:
            out.append(u if u.startswith('http') else urllib.parse.urljoin(page_url, u))
    return out


# ------------------------------------------------------------------ 基础
def fetch(url, enc=None):
    key = hashlib.md5(url.encode()).hexdigest() + '.html'
    p = os.path.join(CACHE, key)
    if os.path.exists(p):
        return open(p, encoding='utf-8', errors='ignore').read()
    last = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=15) as f:
                raw = f.read()
            for e in ([enc] if enc else ['utf-8', 'gbk', 'gb18030']):
                try:
                    t = raw.decode(e)
                    break
                except Exception:
                    t = None
            if t is None:
                t = raw.decode('utf-8', 'ignore')
            open(p, 'w', encoding='utf-8').write(t)
            return t
        except urllib.error.HTTPError:
            raise
        except Exception as e:  # noqa
            last = e
            time.sleep(0.3)
    raise last


def clean(t):
    t = re.sub(r'<script.*?</script>|<style.*?</style>', ' ', t, flags=re.S | re.I)
    t = re.sub(r'<br\s*/?>|</p>|</tr>|</div>', ' ', t, flags=re.I)
    t = re.sub(r'<[^>]+>', ' ', t)
    t = t.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
    return re.sub(r'\s+', ' ', t)


def num(s):
    if s is None:
        return None
    s = s.replace(',', '').replace('，', '').strip()
    m = re.search(r'(\d+(?:\.\d+)?)\s*万', s)
    if m:
        return int(round(float(m.group(1)) * 10000))
    m = re.search(r'\d+(?:\.\d+)?', s)
    return int(round(float(m.group(0)))) if m else None


def row(city, month, qtype, method, quota=None, apps=None, avg=None, minp=None,
        url='', conf='high', note=''):
    if not month:
        gap(city, '', 'month', '无法从公告解析月份，整行不入库', url, 'parse_fail')
        return
    win = None
    if quota and apps and apps > 0:
        win = round(quota / apps, 4)
    MONTHLY.append({
        'city': city, 'month': month, 'quota_type': qtype, 'method': method,
        'quota': quota, 'valid_applications': apps, 'win_rate': win,
        'auction_avg_price': avg, 'auction_min_price': minp,
        'source_url': url, 'confidence': conf, 'note': note,
    })


def gap(city, month, field, reason, url='', status='missing'):
    GAPS.append({'city': city, 'month': month or '', 'field': field,
                 'status': status, 'reason': reason, 'source_url': url})


def ymd_month(text):
    m = re.search(r'(20\d{2})\s*年\s*(\d{1,2})\s*月', text)
    if m:
        return f'{int(m.group(1))}-{int(m.group(2)):02d}'
    return None


def crawl_list(base, max_pages=60):
    """收集 (url, title)；index.html + index_2..N"""
    out, seen = [], set()
    for p in range(0, max_pages):
        url = base if p == 0 else re.sub(r'(/index)?(\.html)?$', '', base).rstrip('/') + f'/index_{p + 1}.html'
        if p == 0:
            url = base
        try:
            t = fetch(url)
        except Exception:
            break
        items = re.findall(r'href="([^"]+\.html)"[^>]*>\s*([^<]{6,120})', t)
        new = 0
        for u, tt in items:
            if not u.startswith('http'):
                u = urllib.parse.urljoin(url, u)
            if u in seen:
                continue
            seen.add(u)
            out.append((u, tt.strip()))
            new += 1
        if new == 0:
            break
    return out


import urllib.error
import urllib.parse


# ------------------------------------------------------------------ 上海（国拍年表）
def shanghai():
    city = '上海'
    years = {2026: 'https://www.alltobid.com/contents/16/71.html'}
    try:
        idx = fetch('https://www.alltobid.com/contents/16/71.html')
        for u, txt in re.findall(r'href="([^"]+)"[^>]*>\s*(20\d{2})年', idx):
            years[int(txt)] = urllib.parse.urljoin('https://www.alltobid.com/contents/16/71.html', u)
    except Exception as e:
        gap(city, '', 'all', f'年表目录抓取失败: {e}')
        return
    pat = re.compile(r'(20\d{2})年(\d{1,2})月\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+\S{0,40}?\s+([\d,]+)')
    for y, u in sorted(years.items()):
        try:
            t = clean(fetch(u)).split('历年额度投标')[0]
        except Exception as e:
            gap(city, str(y), 'all', f'年份页抓取失败: {e}', u)
            continue
        anchors = list(re.finditer(r'(20\d{2})年(\d{1,2})月', t))
        got = 0
        for i, a in enumerate(anchors):
            end = anchors[i + 1].start() if i + 1 < len(anchors) else min(len(t), a.end() + 220)
            seg = t[a.end():end]
            nums = [num(x) for x in re.findall(r'\d[\d,]*(?:\.\d+)?', seg)]
            nums = [x for x in nums if x is not None]
            if len(nums) < 4:
                continue
            month = f'{int(a.group(1))}-{int(a.group(2)):02d}'
            quota, minp, avg, bids = nums[0], nums[1], nums[2], nums[-1]
            if not (1000 <= (quota or 0) <= 30000 and 10000 <= (avg or 0) <= 200000):
                continue
            if bids is None or bids < quota:  # 页脚/时间串污染，申请数不可信则置空
                bids = None
            row(city, month, '普通车', '竞价', quota=quota, apps=bids, avg=avg, minp=minp,
                url=u, note='个人非营业性客车额度；单位竞价未采')
            got += 1
        if got == 0:
            gap(city, str(y), 'all', '年份页无匹配行（模板变化）', u)
    gap(city, '', '新能源', '上海新能源专用牌照为直接配置、无月度配额，不适用指标量口径', '', 'no_configuration')
    gap(city, '', '单位竞价', '单位非营业性客车额度另行公告，本轮未采', '', 'missing')


# ------------------------------------------------------------------ 杭州
def hangzhou():
    city = '杭州'
    items = crawl_list('https://hzxkctk.cn/tzgg/', max_pages=30)
    keep = ('配置数量', '竞价', '摇号', '资格审核', '审核结果')
    for u, title in items:
        if not any(k in title for k in keep):
            continue
        try:
            t = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(t)
        if '配置数量' in title or '配置数量的公告' in t[:200]:
            m1 = re.search(r'摇号方式向个人和单位配置增量指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个', t)
            m2 = re.search(r'竞价方式向个人和单位配置增量指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+).*?单位指标\s*([\d,]+)', t)
            if m1:
                row(city, month, '普通车', '摇号', quota=num(m1.group(2)), url=u,
                    note=f'个人{num(m1.group(2))}/单位{num(m1.group(3))}')
            if m2:
                row(city, month, '普通车', '竞价', quota=num(m2.group(2)), url=u,
                    note=f'个人{num(m2.group(2))}/单位{num(m2.group(3))}')
            if not (m1 or m2):
                gap(city, month, 'quota', '配置数量公告未匹配', u, 'parse_fail')
        elif '资格审核' in title or '审核结果' in title:
            m = re.search(r'总有效编码数\s*([\d,]+)\s*个.*?个人有效编码数\s*([\d,]+)\s*个.*?单位有效编码数\s*([\d,]+)\s*个', t)
            if m:
                row(city, month, '普通车', '合计', apps=num(m.group(1)), url=u,
                    note=f'有效编码 个人{num(m.group(2))}/单位{num(m.group(3))}')
            else:
                gap(city, month, 'applications', '资格审核公告未匹配', u, 'parse_fail')
        elif '竞价' in title and ('情况' in title or '结果' in title):
            mq = re.search(r'配置增量指标\s*([\d,]+)\s*个.*?个人增量指标\s*([\d,]+)\s*个.*?单位增量指标\s*([\d,]+)\s*个', t)
            ma = re.search(r'有效编码数个人为\s*([\d,]+)\s*个.*?单位为\s*([\d,]+)\s*个', t)
            mp = re.search(r'平均成交价为个人\s*([\d,]+)\s*元.*?单位\s*([\d,]+)\s*元', t)
            if mq:
                apps = num(ma.group(1)) if ma else None
                row(city, month, '普通车', '竞价', quota=num(mq.group(2)), apps=apps,
                    avg=num(mp.group(1)) if mp else None, url=u,
                    conf='high' if mp else 'medium',
                    note='个人口径；最低成交价未在正文，登记缺口' if not mp else '个人口径')
                if not mp:
                    gap(city, month, 'auction_min_price', '正文无最低成交价（表格为图片）', u)
        elif '摇号' in title and ('结果' in title or '公告' in title):
            mq = re.search(r'配置增量指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个', t)
            ma = re.search(r'个人有效编码数\s*([\d,]+)\s*个.*?单位有效编码数\s*([\d,]+)\s*个', t)
            if mq:
                row(city, month, '普通车', '摇号', quota=num(mq.group(2)), apps=num(ma.group(1)) if ma else None,
                    url=u, note='个人口径')
    gap(city, '', '新能源', '杭州新能源指标无额度限制、直接配置，不适用配额口径', '', 'no_configuration')
    return items


# ------------------------------------------------------------------ 广州
def guangzhou():
    city = '广州'
    items = crawl_list('https://jtzl.jtj.gz.gov.cn/index/gbl/', max_pages=60)
    for u, title in items:
        if '配置数量' in title:
            pass
        elif '摇号' in title and '配置结果' in title:
            try:
                html = fetch(u)
            except Exception as e:
                gap(city, '', 'page', f'页面抓取失败: {e}', u)
                continue
            month = ymd_month(title)
            pdfs = attachments(html, ('.pdf',), u)
            if not pdfs:
                gap(city, month, 'pdf', '摇号结果页无 PDF 附件', u, 'parse_fail')
                continue
            for pdf in pdfs:
                try:
                    txt = pdf_text(pdf)
                except Exception as e:
                    gap(city, month, 'pdf', f'PDF 解析失败: {e}', pdf)
                    continue
                mi = re.search(r'配置个人指标总数\s*[：:]\s*(\d+)', txt)
                mu = re.search(r'配置单位指标总数\s*[：:]\s*(\d+)', txt)
                bi = re.search(r'有效摇号基数序号总数\s*[：:]\s*(\d+)', txt)
                bu = re.search(r'有效单位申请编码(?:总数|数)?\s*[：:]\s*(\d+)', txt)
                if mi:
                    row(city, month, '普通车-个人', '摇号', quota=num(mi.group(1)),
                        apps=num(bi.group(1)) if bi else None, url=pdf, conf='medium',
                        note='申请数为“有效摇号基数序号总数”，非申请人数（基数按累计摇号次数加权）')
                if mu:
                    row(city, month, '普通车-单位', '摇号', quota=num(mu.group(1)),
                        apps=num(bu.group(1)) if bu else None, url=pdf, conf='high',
                        note='单位口径：有效申请编码总数')
            continue
        elif '竞价' in title and '结果' in title:
            gap(city, ymd_month(title), 'auction_price',
                '竞价结果图为 1000×8408 超长截图，本地 OCR 无法识别', u, 'parse_fail')
            continue
        else:
            continue
        try:
            t = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(t)
        mt = re.search(r'拟配置普通车增量指标共\s*([\d,]+)\s*个', t)
        m1 = re.search(r'以摇号方式向单位和个人配置普通车增量指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
        m2 = re.search(r'以竞价方式向单位和个人配置普通车增量指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
        if not mt:
            gap(city, month, 'quota', '配置数量通告未匹配', u, 'parse_fail')
            continue
        if m1:
            row(city, month, '普通车-个人', '摇号', quota=num(m1.group(3)), url=u,
                note=f'个人{num(m1.group(3))}/单位{num(m1.group(2))}')
        if m2:
            row(city, month, '普通车-个人', '竞价', quota=num(m2.group(3)), url=u,
                note=f'个人{num(m2.group(3))}/单位{num(m2.group(2))}')
    gap(city, '', '新能源/节能', '广州新能源与节能车指标无额度限制、直接配置', '', 'no_configuration')
    return items


# ------------------------------------------------------------------ 天津
def tianjin():
    city = '天津'
    items = crawl_list('https://xkctk.jtys.tj.gov.cn/xxgb/', max_pages=60)
    for u, title in items:
        if '摇号' in title and '情况表' in title:
            try:
                html = fetch(u)
                imgs = attachments(html, ('.jpg', '.jpeg', '.png'), u)
                if not imgs:
                    gap(city, ymd_month(title), 'ocr', '摇号结果页无图片附件', u, 'parse_fail')
                    continue
                txt = ocr_text(imgs[0])
            except Exception as e:
                gap(city, '', 'page', f'摇号结果 OCR 失败: {e}', u)
                continue
            got = re.findall(r'(单位|个人|合计)\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)%?\s+([\d.]+)%?', txt)
            month = ymd_month(title)
            if len(got) >= 6:
                for off, tname in ((0, '节能车'), (3, '普通车')):
                    for lab, q, a, hit, r1, r2 in got[off:off + 3]:
                        if lab == '个人':
                            row(city, month, tname, '摇号', quota=num(q), apps=num(a), url=u,
                                conf='medium', note=f'OCR：个人；编码中签率 {r2}%')
            else:
                gap(city, month, 'ocr', f'摇号结果表 OCR 行数不足({len(got)})', u, 'parse_fail')
            continue
        if '竞价成交' in title:
            try:
                html = fetch(u)
                imgs = attachments(html, ('.jpg', '.jpeg', '.png'), u)
                if not imgs:
                    gap(city, ymd_month(title), 'ocr', '竞价成交表无图片附件', u, 'parse_fail')
                    continue
                txt = ocr_text(imgs[0])
            except Exception as e:
                gap(city, '', 'page', f'竞价成交 OCR 失败: {e}', u)
                continue
            pat = (r'(20\d{2})年(\d{1,2})月\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)\s+'
                   r'(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d{1,2}:\d{2}:\d{2}\.\d+)\s+(\d[\d,]*)')
            n = 0
            for m in re.finditer(pat, txt):
                month = f'{int(m.group(1))}-{int(m.group(2)):02d}'
                row(city, month, '普通车', '竞价', quota=num(m.group(3)),
                    avg=num(m.group(7)), minp=num(m.group(6)), url=u, conf='medium',
                    note='OCR：个人竞价；参与竞价人数未公布')
                n += 1
            if n == 0:
                gap(city, ymd_month(title), 'auction_price', '竞价成交表 OCR 未匹配', u, 'parse_fail')
            continue
        if '配置数量' not in title:
            continue
        try:
            t = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(t)
        mt = re.search(r'配置小客车增量指标\s*([\d,]+)\s*个', t)
        me = re.search(r'摇号方式.*?节能车增量指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
        m1 = re.search(r'摇号方式.*?普通车增量指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
        m2 = re.search(r'竞价方式.*?普通车增量指标\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
        if not mt:
            gap(city, month, 'quota', '配置数量通告未匹配', u, 'parse_fail')
            continue
        if me:
            row(city, month, '节能车', '摇号', quota=num(me.group(3)), url=u,
                note=f'个人{num(me.group(3))}/单位{num(me.group(2))}')
        if m1:
            row(city, month, '普通车', '摇号', quota=num(m1.group(3)), url=u,
                note=f'个人{num(m1.group(3))}/单位{num(m1.group(2))}')
        if m2:
            row(city, month, '普通车', '竞价', quota=num(m2.group(3)), url=u,
                note=f'个人{num(m2.group(3))}/单位{num(m2.group(2))}')
    return items


# ------------------------------------------------------------------ 深圳
def shenzhen():
    city = '深圳'
    items = crawl_list('https://xqctk.jtys.sz.gov.cn/gbl/', max_pages=45)
    keep = ('配置数量', '竞价情况', '摇号结果')
    for u, title in items:
        if not any(k in title for k in keep):
            continue
        try:
            t = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(t)
        if '配置数量' in title:
            m1 = re.search(r'摇号方式向单位和个人配置普通小汽车增量指标共\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
            m2 = re.search(r'竞价方式向单位和个人配置普通小汽车增量指标共\s*([\d,]+)\s*个.*?单位指标\s*([\d,]+)\s*个.*?个人指标\s*([\d,]+)\s*个', t)
            if m1:
                row(city, month, '普通车', '摇号', quota=num(m1.group(1)), url=u,
                    note=f'个人{num(m1.group(3))}/单位{num(m1.group(2))}')
            if m2:
                row(city, month, '普通车', '竞价', quota=num(m2.group(1)), url=u,
                    note=f'个人{num(m2.group(3))}/单位{num(m2.group(2))}')
            if not (m1 or m2):
                gap(city, month, 'quota', '配置数量公告未匹配', u, 'parse_fail')
        elif '竞价情况' in title:
            mq = re.search(r'个人指标\s*(\d+)\s*个', t)
            ma = re.search(r'参与本期竞价的有效编码数个人为\s*(\d+)\s*个', t)
            mn = re.search(r'最低成交价\s*为\s*([\d\s]{3,15}?)\s*元', t)
            mv = re.search(r'平均成交价\s*为\s*([\d\s]{3,15}?)\s*元', t)
            if mq or mv:
                row(city, month, '普通车', '竞价',
                    quota=num(mq.group(1)) if mq else None,
                    apps=num(ma.group(1)) if ma else None,
                    avg=num(re.sub(r'\s', '', mv.group(1))) if mv else None,
                    minp=num(re.sub(r'\s', '', mn.group(1))) if mn else None,
                    url=u, note='个人口径；竞价中标率按参与竞价有效编码数')
            else:
                gap(city, month, 'auction_price', '竞价情况未匹配', u, 'parse_fail')
        elif '摇号结果' in title:
            m = re.search(r'个人\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)', t)
            if m:
                row(city, month, '普通车', '摇号', quota=num(m.group(1)), apps=num(m.group(2)),
                    url=u, note='个人口径（表中：计划/有效编码/实际配置）')
            else:
                gap(city, month, 'quota', '摇号结果表未匹配', u, 'parse_fail')
    gap(city, '', '新能源', '深圳纯电/混动指标无额度限制、直接配置', '', 'no_configuration')
    return items


# ------------------------------------------------------------------ 北京
def beijing():
    city = '北京'
    items = crawl_list('https://xkczb.jtw.beijing.gov.cn/jggb/', max_pages=60)
    for u, title in items:
        if not any(k in title for k in ('普通小客车指标', '新能源小客车指标', '指标配额')):
            continue
        try:
            t = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(t)
        # 新能源：有效编码 + 额度
        if '新能源' in title:
            mf = re.search(r'家庭新能源小客车指标申请共计\s*([\d,]+)\s*个有效编码', t)
            mp = re.search(r'个人新能源小客车指标申请共计\s*([\d,]+)\s*个有效编码', t)
            qf = re.search(r'家庭新能源小客车指标额度为\s*([\d,]+)\s*个', t)
            qp = re.search(r'个人新能源小客车指标额度为\s*([\d,]+)\s*个', t)
            if qp:
                row(city, month, '新能源-个人', '直接配置', quota=num(qp.group(1)),
                    apps=num(mp.group(1)) if mp else None, url=u, conf='high',
                    note='个人新能源指标（按轮候/积分排序）')
            if qf:
                row(city, month, '新能源-家庭', '直接配置', quota=num(qf.group(1)),
                    apps=num(mf.group(1)) if mf else None, url=u, conf='high',
                    note='家庭新能源指标（按积分排序）')
            if not (qf or qp):
                gap(city, month, 'quota', '新能源通告未匹配额度', u, 'parse_fail')
        elif '普通' in title:
            mq = re.search(r'配置[^。]{0,50}?普通[^。]{0,30}?指标[^。]{0,20}?(\d{3,6})\s*个', t)
            mf = re.search(r'家庭普通小客车指标申请共计\s*([\d,]+)\s*个有效编码', t)
            mp = re.search(r'个人普通小客车指标申请共计\s*([\d,]+)\s*个有效编码', t)
            q = num(mq.group(1)) if mq else None
            fam = num(mf.group(1)) if mf else None
            per = num(mp.group(1)) if mp else None
            apps = (fam or 0) + (per or 0) if (fam or per) else None
            if q and 1000 <= q <= 50000:
                row(city, month, '普通车', '摇号', quota=q, apps=apps, url=u, conf='high',
                    note=f'家庭{fam}/个人{per}，同池摇号')
            else:
                gap(city, month, 'quota', '结果页仅有 PDF/有效编码，未见额度数', u, 'parse_fail')
    gap(city, '', '竞价', '北京无牌照竞价，普通车仅摇号', '', 'no_configuration')
    return items


# ------------------------------------------------------------------ 海南
def hainan():
    city = '海南'
    base = 'https://www.hnjdctk.gov.cn/'
    try:
        t = fetch(base)
    except Exception as e:
        gap(city, '', 'all', f'站点访问失败（证书/网络）: {e}')
        return []
    links = re.findall(r'href="([^"]+)"[^>]*>\s*([^<]{6,120})', t)
    cand = [(urllib.parse.urljoin(base, u), tt.strip()) for u, tt in links
            if any(k in tt for k in ('配置', '摇号', '指标'))]
    if not cand:
        gap(city, '', 'all', '门户为 JS 渲染，首页无指向公告的静态链接，本轮未取得期次数据', base)
    for u, title in cand[:80]:
        try:
            p = clean(fetch(u))
        except Exception as e:
            gap(city, '', 'page', f'页面抓取失败: {e}', u)
            continue
        month = ymd_month(title) or ymd_month(p)
        mq = re.search(r'个人普通小客车指标\s*([\d,]+)\s*个', p)
        if mq:
            row(city, month, '普通车', '摇号', quota=num(mq.group(1)), url=u, conf='medium',
                note='个人普通小客车指标；单位/新能源另行公告')
        else:
            gap(city, month, 'quota', '页面未匹配个人普通指标', u, 'parse_fail')
    return cand


CITY_FUN = {'上海': shanghai, '杭州': hangzhou, '广州': guangzhou, '天津': tianjin,
            '深圳': shenzhen, '北京': beijing, '海南': hainan}

if __name__ == '__main__':
    which = sys.argv[1:] or list(CITY_FUN)
    for c in which:
        print('collecting', c, flush=True)
        try:
            CITY_FUN[c]()
        except Exception as e:  # noqa
            gap(c, '', 'all', f'采集异常: {e!r}')
            print('  ERR', c, repr(e)[:200])
    # 去重（同 city/month/type/method 保留信息更全的一条）
    def score(r):
        return (r['quota'] is not None) + (r['valid_applications'] is not None) + \
               (r['auction_avg_price'] is not None) + (r['auction_min_price'] is not None)
    best = {}
    for r in MONTHLY:
        k = (r['city'], r['month'], r['quota_type'], r['method'])
        if k not in best or score(r) >= score(best[k]):
            if k in best and best[k] is not r:
                # 合并字段
                for f in ('quota', 'valid_applications', 'auction_avg_price', 'auction_min_price'):
                    if r[f] is None:
                        r[f] = best[k][f]
            best[k] = r
    validated = []
    for r in best.values():
        if r['win_rate'] is not None and r['win_rate'] > 1.0:
            # 配额大于申请（如广州单位指标长期过剩）：申请数与配额均真实，仅中签率不具解释力
            gap(r['city'], r['month'], 'win_rate',
                f'配额({r["quota"]})大于申请({r["valid_applications"]})，指标过剩，中签率置空，保留原值',
                r['source_url'], 'not_applicable')
            r['win_rate'] = None
            if r['confidence'] == 'high':
                r['confidence'] = 'medium'
        if r['city'] == '深圳' and r['method'] == '摇号' and (r['quota'] or 0) < 1000:
            gap(r['city'], r['month'], 'quota', '摇号额度解析异常(<1000)，整行剔除', r['source_url'])
            continue
        validated.append(r)
    rows = sorted(validated, key=lambda r: (r['city'], r['month'] or '', r['quota_type'], r['method']))
    # 由最终表反推仍缺字段：OCR 已补回的字段不再留旧缺口
    have = {(g['city'], g['month'], g['field']) for g in GAPS if g['month']}
    for r in rows:
        if not r['month']:
            continue
        if r['method'] in ('摇号', '直接配置') and r['valid_applications'] is None:
            k = (r['city'], r['month'], 'valid_applications')
            if k not in have:
                gap(r['city'], r['month'], 'valid_applications',
                    f'{r["quota_type"]} 摇号有效申请数不可得（结果表为图片或未公布）', r['source_url'])
                have.add(k)
        if r['method'] == '竞价' and r['auction_avg_price'] is None:
            k = (r['city'], r['month'], 'auction_price')
            if k not in have:
                gap(r['city'], r['month'], 'auction_price',
                    f'{r["quota_type"]} 竞价成交价不可得（结果表为图片或未公布）', r['source_url'])
                have.add(k)
        if r['method'] == '竞价' and r['auction_min_price'] is None:
            k = (r['city'], r['month'], 'auction_min_price')
            if k not in have:
                gap(r['city'], r['month'], 'auction_min_price',
                    f'{r["quota_type"]} 竞价最低成交价不可得', r['source_url'])
                have.add(k)
        if r['quota'] is None:
            k = (r['city'], r['month'], 'quota')
            if k not in have:
                gap(r['city'], r['month'], 'quota', f'{r["quota_type"]} 配置量不可得', r['source_url'])
                have.add(k)
    # 404 缺口按城市汇总，避免上千行噪声
    agg, kept = {}, []
    for g in GAPS:
        if g['field'] == 'page' and '404' in g['reason']:
            agg[g['city']] = agg.get(g['city'], 0) + 1
        else:
            kept.append(g)
    for c, n in agg.items():
        kept.append({'city': c, 'month': '', 'field': 'page', 'status': 'missing',
                     'reason': f'列表页中 {n} 个旧公告链接已失效(404)，对应期次不可得', 'source_url': ''})
    for c in ['北京', '上海', '广州', '深圳', '杭州', '天津', '海南']:
        kept.append({'city': c, 'month': '', 'field': 'city_registrations', 'status': 'missing',
                     'reason': '城市上牌量为付费数据，公开渠道无连续月度口径，本轮未采', 'source_url': ''})
    GAPS[:] = kept
    with open(os.path.join(BASE, 'monthly.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=['city', 'month', 'quota_type', 'method', 'quota',
                                          'valid_applications', 'win_rate', 'auction_avg_price',
                                          'auction_min_price', 'source_url', 'confidence', 'note'])
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(BASE, 'gap_ledger.csv'), 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=['city', 'month', 'field', 'status', 'reason', 'source_url'])
        w.writeheader()
        w.writerows(GAPS)
    print('rows', len(rows), 'gaps', len(GAPS))
    for c in which:
        rr = [r for r in rows if r['city'] == c]
        ms = sorted(r['month'] for r in rr if r['month'])
        print(f'  {c}: rows={len(rr)} months={len(set(ms))} '
              f'range={(ms[0] if ms else "-")}~{(ms[-1] if ms else "-")}')
