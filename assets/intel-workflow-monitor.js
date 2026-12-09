/* 产业情报数据底座 · 监控弹窗（INTEL-001）：信源最近执行/结果/条数/失败原因 + 启停与调度控制。 */
(() => {
  const $ = (sel) => document.querySelector(sel);
  let timer = null;

  const fmtCounts = (c) => {
    if (!c || !Object.keys(c).length) return '—';
    const parts = [];
    if (c.collected != null) parts.push(`采集 ${c.collected}`);
    if (c.cleaned != null) parts.push(`清洗 ${c.cleaned}`);
    if (c.uploaded_pass != null) parts.push(`入库 ${c.uploaded_pass}/${c.upload_total ?? '?'}`);
    return parts.join(' · ') || '—';
  };

  const statusBadge = (s) => {
    const map = { success: ['#E7F7EE', '#177E3D'], failed: ['#FDECEC', '#B42318'], '未执行': ['#F1F5F9', '#64748B'] };
    const [bg, fg] = map[s] || ['#FFF6E5', '#9A6700'];
    const label = s === 'success' ? '成功' : s === 'failed' ? '失败' : s;
    return `<span style="background:${bg};color:${fg};padding:2px 8px;border-radius:999px;font-size:12px">${label}</span>`;
  };

  const freqBadge = (f) => {
    const map = { '每日': ['#E7F0FF', '#1D4ED8'], '每周': ['#E7F7EE', '#177E3D'], '每月': ['#F3E8FF', '#6B21A8'] };
    const [bg, fg] = map[f] || ['#F1F5F9', '#64748B'];
    return `<span style="background:${bg};color:${fg};padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600">${f || '—'}</span>`;
  };

  const nextTaskRun = () => {
    const now = new Date();
    const t = new Date(now);
    t.setHours(8, 30, 0, 0);
    if (t <= now) t.setDate(t.getDate() + 1);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(t.getMonth() + 1)}-${p(t.getDate())} 08:30`;
  };

  function render(data) {
    const body = $('#intel-wf-body');
    $('#intel-wf-meta').textContent = `刷新于 ${data.generated_at}　|　Windows 计划任务 08:30（下次 ${nextTaskRun()}）` +
      `　|　daemon ${data.daemon.running ? `运行中 (pid ${data.daemon.pid})` : '未运行（避免与 08:30 抢跑）'}`;
    body.innerHTML = data.sources.map((s) => `
      <tr>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7"><strong>${s.label}</strong></td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7">${freqBadge(s.freq)}</td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7">${s.last_run || '—'}</td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7">${statusBadge(s.last_status)}</td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7">${fmtCounts(s.counts)}</td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7;color:#B42318;font-size:12px;max-width:220px;word-break:break-all">${s.last_error || ''}</td>
        <td style="padding:8px 6px;border-bottom:1px solid #EEF2F7;white-space:nowrap">
          <label style="cursor:pointer;font-size:12px">
            <input type="checkbox" data-toggle="${s.source}" ${s.enabled ? 'checked' : ''}> 启用
          </label>
          <button type="button" data-run="${s.source}"
            style="margin-left:8px;border:1px solid #CBD5E1;background:#fff;border-radius:6px;padding:2px 8px;cursor:pointer;font-size:12px">立即执行</button>
        </td>
      </tr>`).join('');

    body.querySelectorAll('[data-toggle]').forEach((el) => {
      el.addEventListener('change', async () => {
        el.disabled = true;
        await fetch('/api/intel-workflow/toggle', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'toggle', source: el.dataset.toggle, enabled: el.checked }),
        });
        el.disabled = false;
        refresh();
      });
    });
    body.querySelectorAll('[data-run]').forEach((el) => {
      el.addEventListener('click', async () => {
        el.disabled = true; el.textContent = '执行中…';
        const r = await fetch('/api/intel-workflow/toggle', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'run', source: el.dataset.run }),
        }).then((x) => x.json());
        alert(r.ok ? r.note : r.error);
        el.disabled = false; el.textContent = '立即执行';
        refresh();
      });
    });
  }

  const shortTime = (value) => {
    const m = String(value || '').match(/(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : '';
  };

  async function refreshCard() {
    let card = $('#intel-card-status')?.closest('.plugin-card');
    if (!card) {
      // 兼容尚未重启时缓存的旧 home.html：按卡片标题定位状态徽标。
      card = [...document.querySelectorAll('.plugin-card')]
        .find((c) => (c.querySelector('.plugin-card__title')?.textContent || '').includes('产业情报数据底座'));
    }
    const badge = $('#intel-card-status') || (card ? card.querySelector('.plugin-card__status') : null);
    if (!badge) return;
    const desc = card ? card.querySelector('.plugin-card__desc') : null;
    const legacyTime = `${String(7).padStart(2, '0')}:30`;
    if (desc && desc.textContent.includes(legacyTime)) {
      desc.textContent = desc.textContent.replace(legacyTime, '08:30');
    }
    try {
      const data = await fetch('/api/intel-workflow/status', { cache: 'no-store' }).then((r) => r.json());
      const sources = (data.sources || []).filter((s) => s.enabled !== false);
      const runs = sources.map((s) => s.last_run).filter(Boolean).sort();
      const latest = shortTime(runs[runs.length - 1] || '');
      // 以「最近一次成功」判定可查询，不要求当日都跑；出海为每周、政策为只读 DB。
      const ready = sources.filter((s) => s.last_status === 'success' && s.last_run).length;
      const failed = sources.some((s) => s.last_status === 'failed');
      let text = '已配置 · 待执行', bg = '#F1F5F9', fg = '#64748B';
      if (failed) { text = `部分失败 · 最近 ${latest || '—'}`; bg = '#FDECEC'; fg = '#B42318'; }
      else if (latest && ready >= sources.length) { text = `四线就绪 · ${sources.length}/${sources.length} · 最近 ${latest}`; bg = '#E7F7EE'; fg = '#177E3D'; }
      else if (latest) { text = `已就绪 ${ready}/${sources.length} · 最近 ${latest}`; bg = '#FFF6E5'; fg = '#9A6700'; }
      badge.textContent = text;
      badge.style.background = bg;
      badge.style.color = fg;
    } catch (e) {
      badge.textContent = '状态读取失败';
      badge.style.background = '#FDECEC';
      badge.style.color = '#B42318';
    }
  }

  const tierLabel = (item) => {
    const tier = item.tier || '空';
    const source = item.tier_source && item.tier_source !== 'final' ? `（${item.tier_source}）` : '';
    return `${tier}${source}`;
  };

  const readbackColor = (value, failed) => {
    if (failed || value === 'FAIL') return '#B42318';
    if (value === 'PASS') return '#177E3D';
    return '#9A6700';
  };

  function renderQuery(data) {
    const result = $('#intel-query-result');
    const meta = $('#intel-query-meta');
    result.replaceChildren();
    if (data.clarify) {
      meta.textContent = `需要澄清：${data.clarify}`;
      return;
    }
    const summary = data.summary || {};
    const gate = data.gate || {};
    const counts = summary.readback || {};
    meta.textContent = `条数 ${summary.items || 0}　|　PASS ${counts.PASS || 0}　FAIL ${counts.FAIL || 0}` +
      `　未入库 ${counts.not_ingested || 0}　|　tier ${JSON.stringify(summary.tier || {})}` +
      `　|　门禁 ${gate.passed ? '通过' : '未通过'}（失败 ${(gate.failures || []).length}）` +
      `　|　耗时 ${data.elapsed_ms || 0}ms`;
    const items = data.items || [];
    if (!items.length) {
      const none = document.createElement('p');
      none.style.cssText = 'color:#64748B;padding:8px 0';
      const lines = ((data.slots || {}).lines || []).join('、') || '所选线路';
      none.textContent = `未找到符合条件的情报（${lines}；时间窗 ${((data.slots || {}).time_window || {}).label || '—'}）。`;
      result.append(none);
    }
    items.slice(0, 50).forEach((item) => {
      const row = document.createElement('div');
      row.style.cssText = 'padding:7px 0;border-bottom:1px dashed #E2E8F0';
      const title = document.createElement('div');
      title.style.cssText = 'font-weight:600;color:#0F172A;margin-bottom:2px';
      title.textContent = `${item.line_label || item.line} · ${item.title || '（无标题）'}`;
      const line = document.createElement('div');
      line.style.cssText = 'color:#64748B;display:flex;flex-wrap:wrap;gap:10px;align-items:center';
      const tier = document.createElement('span');
      tier.textContent = `tier ${tierLabel(item)}`;
      const rback = document.createElement('span');
      rback.textContent = `回读 ${item.readback || '—'}${item.gate_status === 'failed' ? ' ❌' : ''}`;
      rback.style.color = readbackColor(item.readback, item.gate_status === 'failed');
      const url = document.createElement('a');
      url.href = item.url || '#';
      url.target = '_blank';
      url.rel = 'noreferrer';
      url.textContent = item.url ? '来源' : '来源缺失';
      url.style.color = '#1D4ED8';
      const sha = document.createElement('code');
      sha.textContent = `sha256 ${String(item.sha256 || '').slice(0, 16)}…`;
      sha.title = item.sha256 || '';
      const date = document.createElement('span');
      date.textContent = String(item.published_at || '').slice(0, 10) || '日期未标注';
      line.append(date, tier, rback, url, sha);
      row.append(title, line);
      result.append(row);
    });
    if (items.length > 50) {
      const more = document.createElement('p');
      more.style.color = '#64748B';
      more.textContent = `仅显示前 50 条，共 ${items.length} 条；完整清单见 outputs/intel-query。`;
      result.append(more);
    }
    const failures = gate.failures || [];
    if (failures.length) {
      const box = document.createElement('div');
      box.style.cssText = 'margin-top:8px;padding:8px;background:#FDECEC;color:#B42318;border-radius:6px';
      box.textContent = `门禁失败 ${failures.length} 条：` + failures.slice(0, 5).join('；');
      result.append(box);
    }
    const trace = data.trace || [];
    if (trace.length) {
      const details = document.createElement('details');
      details.style.marginTop = '8px';
      const sum = document.createElement('summary');
      sum.textContent = `DAG trace（${trace.length} 节点，跳过 ${(data.skipped || []).length}）`;
      sum.style.cursor = 'pointer';
      const pre = document.createElement('pre');
      pre.style.cssText = 'white-space:pre-wrap;font-size:11px;color:#475569;margin:6px 0';
      pre.textContent = trace.map((t) => `${t.node_id} [${t.status}] ${t.duration_ms}ms ${t.summary || ''}`).join('\n');
      details.append(sum, pre);
      result.append(details);
    }
  }

  async function runQuery() {
    const input = $('#intel-query-input');
    const btn = $('#intel-query-btn');
    const meta = $('#intel-query-meta');
    const result = $('#intel-query-result');
    const question = (input.value || '').trim();
    if (!question) { meta.textContent = '请先输入一句话问题。'; return; }
    btn.disabled = true;
    btn.textContent = '查询中…';
    meta.textContent = '正在跑语义 → DAG → 门禁…';
    result.replaceChildren();
    try {
      const resp = await fetch('/api/intel-workflow/query', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question }),
      });
      const data = await resp.json();
      if (!resp.ok || data.status === 'error') throw new Error(data.error || '查询失败');
      renderQuery(data);
    } catch (e) {
      meta.textContent = `查询失败：${e.message}（若为 404，说明新接口需重启 7860 后生效）`;
    } finally {
      btn.disabled = false;
      btn.textContent = '查询';
    }
  }

  async function refresh() {
    try {
      const r = await fetch('/api/intel-workflow/status');
      render(await r.json());
    } catch (e) {
      $('#intel-wf-meta').textContent = `状态读取失败：${e}`;
    }
  }

  function open() {
    $('#intel-wf-modal').style.display = 'flex';
    refresh();
    timer = setInterval(refresh, 5000);
  }
  function close() {
    $('#intel-wf-modal').style.display = 'none';
    if (timer) { clearInterval(timer); timer = null; }
  }

  const init = () => {
    const btn = $('#intel-monitor-btn');
    if (!btn) return;
    refreshCard();
    btn.addEventListener('click', open);
    $('#intel-wf-close').addEventListener('click', close);
    $('#intel-wf-modal').addEventListener('click', (e) => { if (e.target.id === 'intel-wf-modal') close(); });
    const queryBtn = $('#intel-query-btn');
    const queryInput = $('#intel-query-input');
    if (queryBtn) queryBtn.addEventListener('click', runQuery);
    if (queryInput) queryInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') runQuery(); });
    $('#intel-wf-close').addEventListener('click', close);
    $('#intel-wf-modal').addEventListener('click', (e) => { if (e.target.id === 'intel-wf-modal') close(); });
    $('#intel-wf-daemon').addEventListener('click', async () => {
      const st = await fetch('/api/intel-workflow/status').then((x) => x.json());
      const action = st.daemon.running ? 'daemon_stop' : 'daemon_start';
      const r = await fetch('/api/intel-workflow/toggle', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      }).then((x) => x.json());
      alert(r.note || r.error);
      refresh();
    });
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
