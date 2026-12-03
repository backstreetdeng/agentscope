# -*- coding: utf-8 -*-
"""分省分动力预测的 HTTP 入口（标准库实现，不依赖 fastapi，拿到就能跑）。

启动：
    python api/province_forecast.py --port 8808

接口：
    GET /health
    GET /province/forecast?province=上海&powertrain=phev&horizon=12&scenario=base
    GET /province/availability?powertrain=phev&status=参考值

返回均为 JSON。上层系统按 (province, powertrain, horizon) 调用即可拿到
预测量、区间与口径说明（含模型版本、训练窗口、样本/回测是否满足判据、是否参考值）。
"""
from __future__ import annotations

import argparse
import json
import sys
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from province.forecast_service import (  # noqa: E402
    ForecastError, available_cells, forecast_cell,
)

H_LIST = [1, 3, 6, 12]
PT_ORDER = [("ice", "传统燃料"), ("bev", "纯电"), ("phev", "插混"),
            ("hev", "油电混动"), ("erev", "增程")]


def _num(v):
    """NaN / None → None，其余转 float。"""
    try:
        if v is None or v != v:
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _cells_html() -> str:
    """分省 × 动力 × 视界格状态页：参考值统一灰底小标，点开看一句原因。"""
    rows = available_cells()
    by_pt = {}
    for r in rows:
        by_pt.setdefault(r["powertrain"], []).append(r)

    tabs, panels = [], []
    for idx, (pt, label) in enumerate(PT_ORDER):
        items = sorted(by_pt.get(pt, []), key=lambda r: -(_num(r.get("avg_monthly_24m")) or 0))
        checked = " checked" if idx == 0 else ""
        tabs.append('<input type="radio" name="pt" id="tab-%s" value="%s"%s>'
                    '<label for="tab-%s">%s</label>'
                    % (pt, pt, checked, pt, escape(label)))
        trs = []
        for r in items:
            tds = []
            for h in H_LIST:
                wape = _num(r.get("wape_h%d" % h))
                ok = r.get("usable_h%d" % h) is True
                val = "—" if wape is None else "%.1f%%" % wape
                badge = "" if ok else '<span class="badge">参考值</span>'
                cls = "cell ok" if ok else "cell ref"
                tds.append('<td><button class="%s" data-pt="%s" data-prov="%s" '
                           'data-h="%d" data-wape="%s" data-ok="%d">'
                           '<span class="v">%s</span>%s</button></td>' % (
                               cls, escape(label), escape(str(r["province"])), h,
                               "" if wape is None else "%.2f" % wape, 1 if ok else 0,
                               val, badge))
            trs.append("<tr><th scope=\"row\">%s</th>%s</tr>" % (
                escape(str(r["province"])), "".join(tds)))
        panels.append('<div class="panel" id="panel-%s"><table><caption class="sr-only">'
                      '%s 分省分视界回测误差</caption><thead><tr><th>省份</th>'
                      '%s</tr></thead><tbody>%s</tbody></table></div>' % (
                          pt, escape(label),
                          "".join("<th>h=%d</th>" % h for h in H_LIST),
                          "".join(trs)))

    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>分省 × 动力格状态</title>
<style>
:root{color-scheme:light}
body{margin:0;padding:24px;background:#f6f7f9;color:#14181f;
 font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
h1{font-size:18px;margin:0 0 4px}
.hint{margin:0 0 16px;color:#6b7280;font-size:12.5px}
.tabs{display:flex;gap:4px;flex-wrap:wrap;margin-bottom:12px}
.tabs input{position:absolute;opacity:0;pointer-events:none}
.tabs label{padding:6px 12px;border:1px solid #d8dbe2;background:#fff;border-radius:6px;
 cursor:pointer;font-size:13px}
.tabs input:checked+label{background:#14181f;border-color:#14181f;color:#fff}
.panel{display:none;background:#fff;border:1px solid #e3e6eb;border-radius:8px;overflow:auto}
.panel table{width:100%;border-collapse:collapse}
.panel th,.panel td{border-bottom:1px solid #eef0f3;padding:0;text-align:right}
.panel thead th{padding:8px 10px;background:#fafbfc;font-size:12px;color:#6b7280;font-weight:600}
.panel tbody th{text-align:left;padding:7px 10px;font-weight:500}
.cell{width:100%;border:0;background:#fff;padding:7px 10px;font:inherit;cursor:pointer;
 display:flex;align-items:center;justify-content:flex-end;gap:5px;color:#14181f}
.cell:hover{background:#f3f5f8}
.cell .v{font-variant-numeric:tabular-nums}
.cell.ref{background:#f5f6f8;color:#6b7280}
.badge{display:inline-block;padding:0 4px;border-radius:3px;background:#e7e9ee;
 color:#6b7280;font-size:10px;line-height:15px;white-space:nowrap}
#panel-ice{display:block}
""" + """
#detail{margin-top:14px;padding:10px 12px;background:#fff;border:1px solid #e3e6eb;
 border-radius:8px;font-size:13px;color:#3b4250;min-height:20px}
#detail b{color:#14181f}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
</style></head><body>
<h1>分省 × 动力 × 视界格状态</h1>
<p class="hint">数值为该格历史回测误差（WAPE）。灰底「参考值」= 不满足判据，数值仅供方向参考；点开任一格看原因。</p>
<div class="tabs">""" + "".join(tabs) + """</div>
""" + "".join(panels) + """
<p id="detail">点击任意单元格查看口径说明。</p>
<script>
document.querySelectorAll('.tabs input').forEach(function(i){
  i.addEventListener('change',function(){
    document.querySelectorAll('.panel').forEach(function(p){p.style.display='none';});
    var t=document.getElementById('panel-'+i.value); if(t) t.style.display='block';
  });
});
document.addEventListener('click',function(e){
  var b=e.target.closest('button.cell'); if(!b) return;
  var w=b.dataset.wape, ok=b.dataset.ok==='1';
  var head=b.dataset.pt+' · '+b.dataset.prov+' · h='+b.dataset.h;
  var line = w
    ? (ok ? '该格满足判据，历史回测误差 '+w+'%，可正常使用。'
          : '该格历史回测误差 '+w+'%，超出判据阈值，仅供方向参考，不作承诺。')
    : '该格样本不足，仅供方向参考，不作承诺。';
  document.getElementById('detail').innerHTML='<b>'+head+'</b>　'+line;
});
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ProvinceForecast/1.0"

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code: int, html: str):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/health":
                return self._send(200, {"ok": True, "service": "province-forecast"})
            if url.path == "/province/cells":
                return self._send_html(200, _cells_html())
            if url.path == "/province/forecast":
                missing = [k for k in ("province", "powertrain", "horizon") if k not in q]
                if missing:
                    return self._send(400, {"error": "缺少参数：%s" % ",".join(missing)})
                return self._send(200, forecast_cell(
                    q["province"], q["powertrain"], int(q["horizon"]),
                    q.get("scenario", "base")))
            if url.path == "/province/availability":
                return self._send(200, {"cells": available_cells(
                    q.get("powertrain"), q.get("status"))})
            return self._send(404, {"error": "未知路径：%s" % url.path})
        except ForecastError as exc:
            return self._send(400, {"error": str(exc)})
        except Exception as exc:  # 边界处兜底，避免服务被单次请求打断
            return self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8808)
    args = ap.parse_args()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("province forecast api on http://%s:%d  (GET /health)" % (args.host, args.port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
