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

  function render(data) {
    const body = $('#intel-wf-body');
    $('#intel-wf-meta').textContent = `刷新于 ${data.generated_at}　调度：` +
      (data.daemon.running ? `运行中 (pid ${data.daemon.pid})` : '未运行');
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
    btn.addEventListener('click', open);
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
