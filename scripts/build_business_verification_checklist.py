"""Read two business workbooks locally; emit per-row verification MD/JSONL.

No network or workbook edits. Merged cells are read only via explicit ranges,
with original coordinates preserved; never infer years from sheet names.
"""
import argparse
from collections import Counter
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4
from openpyxl import load_workbook

PROJECT=Path(__file__).resolve().parents[1]
FIELDS=('官方发布日期','生效日期','版本','适用地区','来源证据')


def text(v):
    return v.isoformat() if isinstance(v,(date,datetime)) else '' if v is None else str(v).strip()


def full_date(v):
    if isinstance(v,(date,datetime)):return True
    s=text(v)
    # Only complete, explicitly stated dates count as available candidates.
    m=re.search(r'(20\d{2})[年/.-](\d{1,2})[月/.-](\d{1,2})',s)
    if not m:return False
    try:date(*map(int,m.groups()));return True
    except ValueError:return False


def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()


def collect(path, policy=False):
    before=digest(path);book=load_workbook(path,data_only=True);items=[];excluded=[]
    for si,sheet in enumerate(book,1):
        if policy and sheet.title!='促消费政策库样例':
            excluded.append(sheet.title);continue
        if not policy and '车企目标' in sheet.title:
            excluded.append(sheet.title);continue
        first=sheet.cell(1,1).value
        header_row=1 if policy or first in ('车企','企业') else 2
        header={str(c.value):c.column for c in sheet[header_row] if c.value is not None}
        if not policy and '车型' not in header:excluded.append(sheet.title);continue
        merged={}
        for area in sheet.merged_cells.ranges:
            anchor=sheet.cell(area.min_row,area.min_col)
            for row in range(area.min_row,area.max_row+1):
                for col in range(area.min_col,area.max_col+1):merged[row,col]=anchor.coordinate
        for row in range(header_row+1,sheet.max_row+1):
            inherited={}
            def get(key):
                col=header.get(key)
                if col is None:return None
                cell=sheet.cell(row,col)
                if (row,col) in merged:
                    anchor=sheet[merged[row,col]]
                    if cell.coordinate!=anchor.coordinate:inherited[key]=anchor.coordinate
                    return anchor.value
                return cell.value
            if policy:
                name=text(get('政策名称'))
                if not name:continue
                published=get('政策发布时间');effective=get('开始时间');end=get('结束时间')
                region=' / '.join(text(get(k)) for k in ('省','市','区县') if text(get(k)))
                version=get('文号') or get('版本');raw_detail=get('主要内容');link=get('链接')
            else:
                vehicle=get('车型')
                if not text(vehicle):continue
                brand=get('车企') or get('企业')
                name=f'{text(brand)} / {text(vehicle)} / {sheet.title}'
                published=None;effective=get('降价时间') or get('涨价时间') or get('时间');end=None
                region=text(get('适用地区') or get('地区'));version=get('年款及版本') or get('版本')
                if not version:
                    match=re.search(r'(?:20\d{2}|\d{2})款|[^ /，、]{1,16}(?:版|型)',text(vehicle))
                    version=match.group() if match else None
                raw_detail=get('降幅（万元）') or get('涨幅（万元）') or get('优惠幅度') or get('一口价/降价优惠') or get('一口价（万元）') or get('详情')
                link=get('链接')
            # Follow actual cell hyperlinks as evidence candidates, not just labels.
            if '链接' in header:
                cell=sheet.cell(row,header['链接'])
                if cell.hyperlink and cell.hyperlink.target:link=cell.hyperlink.target
            candidates={'官方发布日期':text(published),'生效日期':text(effective),'版本':text(version),
                        '适用地区':region,'来源证据':text(link)}
            statuses={k:('已有线索待核实' if v else '缺失') for k,v in candidates.items()}
            for k,v in [('官方发布日期',published),('生效日期',effective)]:
                if text(v) and not full_date(v):statuses[k]='日期不完整/含义待核实'
            if candidates['来源证据'] and not candidates['来源证据'].startswith(('http://','https://')):
                statuses['来源证据']='非完整网址/证据待补'
            missing=[k for k,v in statuses.items() if v!='已有线索待核实']
            ready=statuses['来源证据']=='已有线索待核实' and (full_date(published) or full_date(effective))
            items.append(dict(id=f'{"POL" if policy else "PRC"}-{si:02d}-{row:04d}',
                类型='政策' if policy else '价格权益',条目名称=name,
                核验分组='可核验候选（非验收通过）' if ready else '待补线索',
                优先级='优先广东' if policy and text(get('省'))=='广东' else '常规',
                需补字段=missing,已有但需核验字段=[k for k,v in statuses.items() if v=='已有线索待核实'],
                字段状态=statuses,原始字段=candidates,原始结束时间=text(end),原始内容=text(raw_detail),
                源文件=str(path),工作表=sheet.title,源行号=row,合并单元格依据=inherited,
                源文件SHA256=before,核验结论='未进行来源/事实验收；未知不得补造'))
    book.close()
    if digest(path)!=before:raise ValueError('原件读取期间发生变化')
    return items,dict(path=str(path),sha256=before,rows=len(items),excluded_sheets=excluded)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy',type=Path,required=True);parser.add_argument('--price',type=Path,required=True)
    args=parser.parse_args();items=[];sources=[]
    for path,is_policy in [(args.policy,True),(args.price,False)]:
        r,s=collect(path,is_policy);items.extend(r);sources.append(s)
    folder=PROJECT/'outputs'/'chronos-003'/('verification-list-'+uuid4().hex);folder.mkdir(parents=True)
    groups=Counter(r['核验分组'] for r in items)
    manifest=dict(task='CHRONOS-003',sources=sources,rows=len(items),groups=dict(groups),
        required_fields=list(FIELDS),retention='业务内部核验清单，仅本机保留/交接，不上传外部模型；清理前核对任务引用。',
        rebuild='本脚本 --policy <原政策表> --price <原涨降表>，始终生成唯一目录',
        limitations='行不等于唯一事件；日期不从工作表年份猜测；方法表与企业目标非事件，排除。可核验候选不代表已核验。')
    with (folder/'逐条核验清单.jsonl').open('w',encoding='utf-8') as stream:
        for item in items:stream.write(json.dumps(item,ensure_ascii=False)+'\n')
    def safe(s):return str(s).replace('|','／').replace('\n',' ').replace('\r',' ')[:220]
    lines=['# 业务资料逐条核验清单','',f'共{len(items)}条源行候选（不等于唯一事件）。'+str(dict(groups)),
        '', '请按ID回复补充值、官方/原始来源URL、证据日期和结论；无法核实留未知。已有字段也尚未验收。',
        '政策“版本”请补文号/修订版；价格“版本”请补年款/具体配置。含义不同，不能互填。',
        '源表范围：政策仅“促消费政策库样例”；价格含涨降、金融、新车权益、一口价、税费兜底；企业目标排除。',
        '完整原始字段、单元格合并依据和来源指纹见同目录JSONL。优先处理广东政策，再处理具备原文和完整日期的候选；不要要求一次补齐所有历史。',
        '', '| ID | 政策/条目名称 | 分组 | 需补字段 | 已有但需核验 | 原始日期线索 | 来源线索 | 源表/行 |',
        '|---|---|---|---|---|---|---|---|']
    for r in sorted(items,key=lambda r:(r['优先级']!='优先广东',r['类型']!='政策',r['核验分组']!='可核验候选（非验收通过）',r['id'])):
        f=r['原始字段'];lines.append('| '+' | '.join(map(safe,[r['id'],r['条目名称'],r['核验分组'], '、'.join(r['需补字段']) or '无缺失（仍待核验）','、'.join(r['已有但需核验字段']),f['官方发布日期']+' / '+f['生效日期'],f['来源证据'],r['工作表']+':'+str(r['源行号'])]))+' |')
    (folder/'逐条核验清单.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    (folder/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    assert len({r['id'] for r in items})==len(items)
    assert all(set(r['字段状态'])==set(FIELDS) for r in items)
    assert sum(r['类型']=='政策' for r in items)==116
    assert all(digest(Path(s['path']))==s['sha256'] for s in sources)
    print(json.dumps({'folder':str(folder),'rows':len(items),'sources':sources,'groups':dict(groups),'checked':'IDs unique, required fields, policy count, source hashes unchanged'},ensure_ascii=True))


if __name__=='__main__':main()
