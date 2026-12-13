(function () {
  'use strict';
  let loaded = false;
  let loading = false;
  const state = { mode: 'forecast', busy: false, runId: '', result: null, events: [], chronos: null, sarimax: null, engine: null, chronosRuns: {}, modelRuns: { forecast: {}, backtest: {} }, priorQuestions: [] };
  const productionCacheKey = () => 'forecast-production-v2-' + (state.engine?.data_cutoff || '');
  const readProductionCache = () => { try { const raw = sessionStorage.getItem(productionCacheKey()); return raw ? JSON.parse(raw) : null; } catch (_) { return null; } };
  const writeProductionCache = (job) => { try { sessionStorage.setItem(productionCacheKey(), JSON.stringify(job)); } catch (_) { /* 会话缓存不可用时仍展示本次结果。 */ } };
  const storageKey = 'forecast-engine-model-runs-v1';
  const names = { total: '乘用车总量', bev: '纯电', phev: '插混 / 增程', hev: '普通混动', ice: '燃油' };
  const $ = (id) => document.getElementById(id);
  const text = (id, value) => { if ($(id)) $(id).textContent = value; };
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const number = (n, digits = 0) => Number(n).toLocaleString('zh-CN', { maximumFractionDigits: digits, minimumFractionDigits: digits });

  async function request(url, options = {}, timeout = 20000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal });
      let data = {};
      try { data = await response.json(); } catch (_) { data = {}; }
      if (!response.ok) {
        const error = new Error(data.error || `请求未完成（HTTP ${response.status}），请重试。`);
        error.status = response.status;
        throw error;
      }
      return data;
    } finally { clearTimeout(timer); }
  }

  function setState(title, detail, error = false) {
    text('nf-state-text', title); text('nf-state-detail', detail);
    $('nf-state-dot').style.background = error ? '#d45a56' : state.busy ? '#5274ed' : '#2d9d8f';
  }

  function setEmptyState(title, body, foot) {
    const empty = $('nf-empty'); if (!empty) return;
    const heading = empty.querySelector('h2'), copy = empty.querySelector('p'), note = empty.querySelector('span');
    if (heading) heading.textContent = title;
    if (copy) copy.innerHTML = body;
    if (note) note.textContent = foot;
  }

  function clearAssistant() {
    state.priorQuestions = [];
    if ($('nf-chat-answer')) { $('nf-chat-answer').replaceChildren(); $('nf-chat-answer').hidden = true; }
    text('nf-chat-context', '请先运行销量预测或历史回测，再向助手提问。');
  }

  function resetProvinceSplit() {
    const block = $('nf-province-block');
    if (block) { block.hidden = true; block.open = false; }
    if ($('nf-province-split')) $('nf-province-split').replaceChildren();
  }

  function downloadCsv(filename, rows) {
    const body = rows.map((row) => row.map((cell) => {
      const value = cell === null || cell === undefined ? '' : String(cell);
      return /[",\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
    }).join(',')).join('\r\n');
    const blob = new Blob(['\uFEFF' + body], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = filename;
    document.body.appendChild(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const wan = (value, digits = 2) => (value === null || value === undefined) ? '—' : number(value / 10000, digits);
  const tierBadge = (row) => `<span class="nf-tier nf-tier-${esc(row.tier || 'interval')}">${esc(row.tier_label || '—')}</span><span class="nf-tier-reason">${esc(row.tier_reason || '')}</span>`;

  async function loadProvinceSplit(nationalP50, range) {
    const block = $('nf-province-block'), target = $('nf-province-split');
    if (!block || !target || !Number.isFinite(nationalP50)) { resetProvinceSplit(); return; }
    const label = range && range.start && range.end ? `${range.start}~${range.end} 滚动 12 个月` : '滚动 12 个月';
    const summary = block.querySelector('summary');
    if (summary) summary.textContent = `分省结构（份额法，31 省） · ${label}`;
    block.hidden = false;
    target.textContent = '正在按真实分省份额拆解全国预测…';
    try {
      const data = await request(`/api/forecast-engine/province-shares?national_p50=${Math.round(nationalP50)}`, {}, 60000);
      const rows = data.rows;
      target.innerHTML = `<p class="nf-hint">${esc(data.method)} · 份额窗口 ${esc(data.window[0])}—${esc(data.window[1])} · 数据截止 ${esc(data.as_of)} · 本次重跑只刷新全国文件，分省落盘 CSV 未刷新，因此份额拆解不带误差带（区间标记为「无区间」）。</p>`
        + `<div class="nf-province-toolbar"><span class="nf-hint">共 ${number(data.province_count)} 省 · 全部展示</span><button type="button" class="nf-text-button" id="nf-province-export">导出 CSV（${number(data.province_count)} 省）</button></div>`
        + `<div class="nf-province-scroll"><table class="nf-province-table"><caption class="sr-only">${esc(label)}分省零售 P50，单位万辆</caption><thead><tr><th>省份</th><th>份额</th><th>${esc(label)} P50 · 万辆</th><th>标注</th></tr></thead><tbody>`
        + rows.map((row) => `<tr><td>${esc(row.province)}</td><td>${number(row.share_pct, 2)}%</td><td>${wan(row.forecast_p50)}</td><td><span class="nf-tier nf-tier-interval">无区间</span><span class="nf-tier-reason">份额拆分口径，不携带 P10–P90 误差带；省级区间与三档标注以页面默认载入的落盘快照为准。</span></td></tr>`).join('')
        + '</tbody></table></div>'
        + `<p class="nf-hint">${number(data.province_count)} 省 P50 加总 ${wan(data.forecast_total)} 万辆 = 全国 ${wan(data.national_p50)} 万辆。</p>`;
      const button = $('nf-province-export');
      if (button) button.addEventListener('click', () => downloadCsv(
        `分省预测_${label.replace(/[~ ]/g, '_')}_份额拆分.csv`,
        [['省份', '份额(%)', '12个月P50(辆)', '标注', '原因'],
          ...rows.map((row) => [row.province, row.share_pct, row.forecast_p50, '无区间', '份额拆分口径，不携带 P10–P90 误差带'])]));
    } catch (error) {
      if (error.status === 404) { resetProvinceSplit(); return; }
      target.innerHTML = `<p class="nf-hint">分省拆分未完成：${esc(error.message)}</p>`;
    }
  }

  function renderSnapshotProvince(province) {
    const block = $('nf-province-block'), target = $('nf-province-split');
    if (!block || !target) return;
    const label = province.window_label || `${province.window[0]}~${province.window[1]} 滚动 12 个月`;
    const summary = block.querySelector('summary');
    if (summary) summary.textContent = `分省结构（落盘预测累加，${number(province.province_count)} 省） · ${label}`;
    block.hidden = false;
    const rows = province.rows;
    const tiers = province.tier_counts || {};
    target.innerHTML = `<p class="nf-hint">${esc(province.method)} · 数据截止 ${esc(province.as_of)} · 来源 ${esc(province.file)}（修改时间 ${esc(province.modified_at)}，${number(province.row_count)} 行） · 区间 ${esc(province.interval_method || '')} · 区间来源 ${esc(province.interval_source || '—')}</p>`
      + `<p class="nf-hint">三档标注：<strong>可出点值</strong>=四类 12 月均通过可用性判据；<strong>仅区间</strong>=部分动力类别仅参考，只给区间；<strong>仅合计</strong>=多数类别样本不足，仅计入全国合计。本次 ${number(tiers.point || 0)} 省可出点值、${number(tiers.interval || 0)} 省仅区间、${number(tiers.total_only || 0)} 省仅合计。</p>`
      + `<div class="nf-province-toolbar"><span class="nf-hint">共 ${number(province.province_count)} 省 · 全部展示</span><button type="button" class="nf-text-button" id="nf-province-export">导出 CSV（${number(province.province_count)} 省）</button></div>`
      + `<div class="nf-province-scroll"><table class="nf-province-table"><caption class="sr-only">${esc(label)}分省零售预测，单位万辆</caption><thead><tr><th>省份</th><th>份额</th><th>12月合计 P10 / P50 / P90 · 万辆</th><th>累计 P50 · h1 / h3 / h6 / h12 · 万辆</th><th>标注（原因）</th></tr></thead><tbody>`
      + rows.map((row) => {
        const horizons = {};
        (row.by_horizon || []).forEach((item) => { horizons[item.horizon] = item; });
        const range = row.p10 === null
          ? '<span class="nf-no-interval">无区间</span>'
          : `${wan(row.p10)} / <strong>${wan(row.forecast_p50)}</strong> / ${wan(row.p90)}`;
        const cumulative = [1, 3, 6, 12].map((h) => (horizons[h] ? wan(horizons[h].p50, 1) : '—')).join(' / ');
        return `<tr><td>${esc(row.province)}</td><td>${number(row.share_pct, 2)}%</td><td>${range}</td><td>${cumulative}</td><td>${tierBadge(row)}</td></tr>`;
      }).join('')
      + '</tbody></table></div>'
      + `<p class="nf-hint">${number(province.province_count)} 省 12 个月 P50 加总 ${wan(province.forecast_total)} 万辆；区间为四类历史回测误差带逐月相加，仅反映历史误差分布，不含结构突变；标记「仅合计」的省份不建议单独引用。</p>`;
    const button = $('nf-province-export');
    if (button) button.addEventListener('click', () => downloadCsv(
      `分省预测_${label.replace(/[~ ]/g, '_')}.csv`,
      [['省份', '份额(%)', '12月P10(辆)', '12月P50(辆)', '12月P90(辆)', 'h1累计(辆)', 'h3累计(辆)', 'h6累计(辆)', 'h12累计(辆)', '标注', '原因', '区间口径'],
        ...rows.map((row) => {
          const horizons = {};
          (row.by_horizon || []).forEach((item) => { horizons[item.horizon] = item; });
          return [row.province, row.share_pct, row.p10, row.forecast_p50, row.p90,
            horizons[1]?.p50, horizons[3]?.p50, horizons[6]?.p50, horizons[12]?.p50,
            row.tier_label, row.tier_reason, province.interval_method || ''];
        })]));
  }

  function matchingRun(job, operation) {
    if (!job || job.status !== 'completed' || job.operation !== operation || !job.data) return false;
    const data = job.data;
    return data.province === $('nf-chronos-region').value && data.energy === $('nf-chronos-energy').value &&
      data.data_cutoff === $('nf-chronos-cutoff').value && data.source_sha256 === state.chronos?.source_sha256 &&
      (operation !== 'forecast' || (Array.isArray(data.forecast) && data.forecast.length === Number($('nf-chronos-horizon').value)));
  }

  function refreshCompareHint() {
    const operation = state.mode === 'chronos-backtest' ? 'backtest' : 'forecast';
    const available = state.mode.startsWith('chronos') && $('nf-forecast-model').value !== 'oil';
    $('nf-compare').hidden = !available; $('nf-compare-hint').hidden = !available;
    if (!available) return;
    const label = operation === 'forecast' ? '预测' : '回测';
    text('nf-compare', `比较两个模型的${label} →`);
    const runs = state.modelRuns[operation];
    const missing = [['chronos','Chronos-2'],['sarimax','SARIMAX']].filter(([key]) => !matchingRun(runs[key], operation)).map(([,label]) => label);
    text('nf-compare-hint', missing.length ? `当前条件下还需运行：${missing.join('、')}。` : `两个模型的${label}已就绪，可以比较。`);
  }

  function rememberRun(job, operation, model) {
    state.modelRuns[operation][model] = job;
    try {
      const ids = {};
      for (const op of ['forecast','backtest']) {
        ids[op] = {};
        for (const key of ['chronos','sarimax','oil']) if (state.modelRuns[op][key]) ids[op][key] = state.modelRuns[op][key].run_id;
      }
      localStorage.setItem(storageKey, JSON.stringify({ ids, last: { operation, model } }));
    } catch (_) { /* Storage may be unavailable; current page can still compare. */ }
    refreshCompareHint();
  }

  async function restoreRuns() {
    let saved;
    try { saved = JSON.parse(localStorage.getItem(storageKey) || 'null'); } catch (_) { return; }
    if (!saved || !saved.ids || !saved.last) return;
    for (const op of ['forecast','backtest']) for (const key of ['chronos','sarimax','oil']) {
      const id = saved.ids[op]?.[key];
      const endpointKey = key === 'oil' ? 'sarimax' : key;
      if (typeof id !== 'string' || !new RegExp(`^${endpointKey}-[a-f0-9]{32}$`).test(id)) continue;
      try {
        const job = await request(`/api/forecast-engine/${endpointKey}-jobs?run_id=${encodeURIComponent(id)}`);
        if (job.status === 'completed' && job.operation === op && job.data) state.modelRuns[op][key] = job;
      } catch (_) { /* Missing receipts do not block a new run. */ }
    }
    const { operation, model } = saved.last;
    const job = state.modelRuns[operation]?.[model];
    if (!state.mode.startsWith('chronos')) return; // 默认页是生产口径，不被历史探索结果抢占
    if (!job || !job.data || job.data.source_sha256 !== state.chronos?.source_sha256) return;
    const data = job.data;
    if (![...$('nf-chronos-region').options].some((o) => o.value === data.province) || ![...$('nf-chronos-energy').options].some((o) => o.value === data.energy)) return;
    $('nf-chronos-region').value = data.province; $('nf-chronos-energy').value = data.energy; $('nf-chronos-cutoff').value = data.data_cutoff;
    if (operation === 'forecast' && Array.isArray(data.forecast)) $('nf-chronos-horizon').value = data.forecast.length;
    $('nf-forecast-model').value = model;
    $('nf-forecast-model').dispatchEvent(new Event('change'));
    mode(operation === 'backtest' ? 'chronos-backtest' : 'chronos');
    if (matchingRun(job, operation)) { renderChronos(job); setState('已恢复上次结果', '已从本机任务回执恢复，可继续比较。'); }
  }

  function mode(modeName) {
    if (state.mode !== modeName) {
      state.result = null;
      $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
      resetProvinceSplit();
      if ($('nf-result-scope')) { $('nf-result-scope').hidden = true; $('nf-result-scope').className = 'nf-result-scope'; $('nf-result-scope').textContent = ''; }
      if ($('nf-source-line')) $('nf-source-line').textContent = '';
      if (modeName !== 'forecast') setEmptyState('让预测从可核验的数据开始', '运行后查看总量、动力结构与区间；<br>每份结果保留情景、数据截止和来源。', '尚未生成本次预测结果');
      setState('等待运行', '已切换操作，请运行以获取对应结果。');
      clearAssistant();
    }
    state.mode = modeName;
    document.querySelectorAll('[data-nf-mode]').forEach((button) => {
      const active = button.dataset.nfMode === modeName;
      button.classList.toggle('is-active', active); button.setAttribute('aria-selected', String(active));
    });
    const fields = { chronos: ['chronos-model', 'chronos-region', 'chronos-energy', 'chronos-cutoff', 'chronos-horizon'], 'chronos-backtest': ['chronos-model', 'chronos-region', 'chronos-energy', 'chronos-cutoff'], forecast: ['scenario'], 'engine-backtest': [], 'province-backtest': [], scenario: ['event', 'mult'], indicator: ['powertrain', 'range'], explain: ['scenario', 'powertrain', 'month'] }[modeName];
    document.querySelectorAll('[data-nf-field]').forEach((field) => { field.hidden = !fields.includes(field.dataset.nfField); });
    text('nf-mode-description', { chronos: '即时探索：Chronos-2 实时推理，可查任意省 × 动力；非生产口径，与交付报告不同源。', 'chronos-backtest': '即时探索：用滚动历史切分检查 Chronos-2 / SARIMAX 误差；非生产口径，与交付报告不同源。', forecast: '生产口径：M2 分位数模型，按情景输出 12 个月滚动窗口 P50，与交付文件 forecast-engine/outputs/forecast_{base,bull,bear}.csv 同模型、同数据快照。重跑只刷新全国文件，分省 CSV 需另行重跑；任意省 × 动力即时查询已移至「即时探索 / 基线对照」的 Chronos-2 入口。', 'engine-backtest': '用当前入库数据滚动回测引擎的 M1 季节基线与 M2 分位数模型，检查误差与区间覆盖。', 'province-backtest': '用 31 省入库数据回测份额法：省份额乘以全国实际值，对比省级季节基线，并按省规模分层查看误差。', scenario: '改变单项事件假设，与基准情景比较；其他假设保持一致。', indicator: '查询当前输入版本中的历史零售数据。', explain: '查看上一次预测任务的模型、数据截止和事件修正链。' }[modeName]);
    text('nf-run', { chronos: '运行即时预测 →', 'chronos-backtest': '运行即时回测 →', forecast: '重跑生产预测（仅全国）→', 'engine-backtest': '运行引擎回测 →', 'province-backtest': '运行分省回测 →', scenario: '重算这个假设 →', indicator: '查询指标 →', explain: '查看预测依据 →' }[modeName]);
    $('nf-comparison').hidden = true; $('nf-comparison').replaceChildren();
    refreshCompareHint();
    const current = modeName.startsWith('chronos') ? state.chronos : state.engine;
    if (current) {
      text('nf-cutoff', current.last_month || current.data_cutoff);
      text('nf-history-count', modeName.startsWith('chronos') ? '依选择范围计算' : `${current.months} 个月`);
    }
    if (modeName.startsWith('chronos')) {
      const operation = modeName === 'chronos-backtest' ? 'backtest' : 'forecast';
      const saved = state.modelRuns[operation][$('nf-forecast-model').value];
      if (matchingRun(saved, operation)) { renderChronos(saved); setState('已恢复模型结果', '当前条件下的结果已从本机记录恢复。'); }
    }
    if (modeName === 'forecast' && !state.result) ensureProduction();
  }

  function controls(disabled) {
    state.busy = disabled;
    document.querySelectorAll('#nf-form input,#nf-form select,#nf-form button,[data-nf-mode]').forEach((el) => { el.disabled = disabled; });
    $('nf-compare').disabled = disabled;
  }

  function render(job) {
    const data = job.data;
    const snapshot = job.tool === 'forecast_snapshot' ? data.snapshot : null;
    state.result = job;
    clearAssistant();
    if (['run_forecast', 'adjust_scenario'].includes(job.tool)) state.runId = job.run_id;
    $('nf-empty').hidden = true; $('nf-result-content').hidden = false; $('nf-download').disabled = false;
    $('nf-decision').hidden = true;
    text('nf-result-meta', `${({ base: '基准', bull: '政策不落地', bear: '保守' })[data.scenario] || data.scenario}情景 · ${data.metric_definition || '零售口径'} · 数据截止 ${data.data_cutoff} · ${data.data_status === 'synthetic' ? '模拟数据' : '待业务验收'}${snapshot ? ' · 落盘快照未重算' : ''}`);
    const scope = $('nf-result-scope'), sourceLine = $('nf-source-line');
    if (scope) {
      scope.hidden = false;
      scope.className = 'nf-result-scope ' + (['run_forecast', 'forecast_snapshot'].includes(job.tool) ? 'is-production' : job.tool === 'adjust_scenario' ? 'is-explore' : 'is-neutral');
      scope.textContent = job.tool === 'forecast_snapshot'
        ? `生产预测 · 落盘快照（只读，未重算） · 数据截止 ${data.data_cutoff}`
        : job.tool === 'run_forecast'
          ? `生产预测 · 数据截止 ${data.data_cutoff}`
          : job.tool === 'adjust_scenario'
            ? `假设推演 · 数据截止 ${data.data_cutoff}（非交付口径，基于基准情景重算）`
            : `预测依据 / 历史指标 · 数据截止 ${data.data_cutoff}`;
    }
    if (sourceLine) {
      const file = `forecast-engine/outputs/forecast_${data.scenario || 'base'}.csv`;
      sourceLine.textContent = job.tool === 'forecast_snapshot'
        ? `数据来源：落盘文件 ${snapshot.national.file}（修改时间 ${snapshot.national.modified_at}，${snapshot.national.row_count} 行） · 数据截止 ${data.data_cutoff} · 分省文件 ${snapshot.province ? `${snapshot.province.file}（${snapshot.province.row_count} 行）` : '未生成'} · 只读快照，未触发重算`
        : job.tool === 'run_forecast'
          ? `数据来源：模型 ${data.model_version} · 生成时间 ${job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id} · 对应交付文件 ${file}`
          : job.tool === 'adjust_scenario'
            ? `数据来源：模型 ${data.model_version} · 生成时间 ${job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id} · 交付文件不变（假设仅内存重算）`
            : `数据来源：${data.source || '—'} · 模型 ${data.model_version || 'M2LGBM-Q-v0.1'} · 生成时间 ${job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id}`;
    }
    $('nf-intervals').replaceChildren(); $('nf-metrics').replaceChildren();
    if (data.annual_by_powertrain) {
      const total = data.annual_by_powertrain.total;
      const range = data.year_range || {};
      const span = range.start && range.end ? `${range.start} ~ ${range.end}` : `${range.months || 12} 个月`;
      if (range.end && $('nf-month')) $('nf-month').value = range.end;
      $('nf-metrics').innerHTML = `<div class="nf-metric"><p>${esc(span)} 零售总量 · P50</p><strong>${number(total.p50 / 10000, 2)}<small>万辆</small></strong><span>年度区间未校准，仅展示 P50</span></div><div class="nf-metric"><p>新能源渗透率 · P50</p><strong>${number(data.nev_penetration_pct, 1)}<small>%</small></strong><span>纯电与插混 / 增程合计</span></div>`;
      $('nf-result-table').innerHTML = `<table><caption class="sr-only">${esc(span)} 各动力预测，单位万辆</caption><thead><tr><th>动力 · 万辆</th><th>P50</th></tr></thead><tbody>` + Object.entries(data.annual_by_powertrain).map(([key, value]) => `<tr><td>${esc(names[key])}</td><td>${number(value.p50 / 10000, 2)}</td></tr>`).join('') + '</tbody></table>';
      if (data.delta !== undefined) text('nf-result-meta', `${$('nf-result-meta').textContent} · 本项假设重算变化 ${data.delta >= 0 ? '+' : ''}${number(data.delta / 10000, 2)} 万辆`);
      if (['run_forecast', 'forecast_snapshot'].includes(job.tool)) {
        const entries = Object.entries(data.annual_by_powertrain);
        const peak = Math.max(...entries.map(([, value]) => value.p50), 1);
        const rowHeight = 30, top = 8, labelWidth = 64, barSpace = 470;
        const bars = entries.map(([key, value], index) => {
          const y = top + index * rowHeight;
          const width = Math.max(2, value.p50 / peak * barSpace);
          return `<text x="0" y="${y + 15}" font-size="11" fill="#52647d">${esc(key === 'total' ? '总量' : names[key])}</text><rect x="${labelWidth}" y="${y + 3}" width="${width}" height="16" rx="4" fill="${key === 'total' ? '#5274ed' : '#9fb4f7'}"/><text x="${labelWidth + width + 8}" y="${y + 15}" font-size="11" fill="#172b49">${number(value.p50 / 10000, 2)} 万辆</text>`;
        }).join('');
        $('nf-intervals').innerHTML = `<p class="nf-chart-title">12 个月窗口 P50 · 分动力 <span>${esc(span)}</span></p><svg class="nf-production-chart" viewBox="0 0 600 ${top * 2 + entries.length * rowHeight}" role="img" aria-label="12 个月窗口分动力 P50，单位万辆">${bars}</svg>`;
      }
      $('nf-decision').hidden = false;
      text('nf-decision', [data.interval_note || '年度区间未校准，暂不提供；年度预测仅展示 P50 点值。', data.scenario_note || ''].filter(Boolean).join(' '));
      if (job.tool === 'forecast_snapshot') { if (data.province) renderSnapshotProvince(data.province); else resetProvinceSplit(); }
      else if (job.tool === 'run_forecast') loadProvinceSplit(total.p50, data.year_range); else resetProvinceSplit();
    } else if (data.data) {
      $('nf-result-table').innerHTML = '<table><thead><tr><th>月份</th><th>零售量 · 辆</th></tr></thead><tbody>' + Object.entries(data.data).map(([month, value]) => `<tr><td>${esc(month)}</td><td>${number(value)}</td></tr>`).join('') + '</tbody></table>';
    } else {
      const hasInterval = data.p10 !== null && data.p10 !== undefined;
      $('nf-result-table').innerHTML = `<table><thead><tr><th>月份 / 动力</th><th>P10 · 辆</th><th>P50 · 辆</th><th>P90 · 辆</th></tr></thead><tbody><tr><td>${esc(data.ym)} / ${esc(names[data.powertrain])}</td><td>${hasInterval ? number(data.p10) : '—'}</td><td>${number(data.p50)}</td><td>${hasInterval ? number(data.p90) : '—'}</td></tr></tbody></table>`;
    }
    text('nf-evidence-text', `数据来源：${data.source}\n模型版本：${data.model_version}\n数据截止：${data.data_cutoff}\n输入版本：${data.input_sha256}\n任务：${job.run_id}\n区间口径：${data.interval_note || '年度区间未校准，暂不提供；年度预测仅展示 P50 点值。'}` + (snapshot ? `\n快照文件：${snapshot.national.file}（修改时间 ${snapshot.national.modified_at}，${snapshot.national.row_count} 行）\n分省文件：${snapshot.province ? `${snapshot.province.file}（修改时间 ${snapshot.province.modified_at}，${snapshot.province.row_count} 行）` : '未生成'}\n读取说明：只读落盘结果，未重算、未生成任务副本` : `\n事件修正链：\n${JSON.stringify(data.adjustment_chain || [], null, 2)}`));
    if (job.tool === 'run_forecast') writeProductionCache(job);
  }

  function renderBacktest(job) {
    const data = job.data; state.result = job;
    clearAssistant(); resetProvinceSplit();
    const modelLabel = { m1: 'M1 季节基线', m2: 'M2 LightGBM', m3: 'M3 Chronos', ens: 'M2+M3 集成' };
    const pct = (v) => Number.isFinite(v) ? number(v, 2) + '%' : '—';
    const coverPct = (v) => Number.isFinite(v) ? number(v, 1) + '%' : '—';
    const models = data.models || ['m1', 'm2'];
    $('nf-empty').hidden = true; $('nf-result-content').hidden = false; $('nf-download').disabled = false;
    $('nf-intervals').replaceChildren();
    $('nf-decision').hidden = false;
    text('nf-decision', '引擎回测只检查方法与数据一致性：M1/M2 误差供内部比较，不代表业务精度或发布门槛；本页不包含广东插混的模型选择策略。');
    text('nf-result-meta', `引擎滚动起点回测 · ${data.origins} 个起点 · 前 ${data.horizon} 个月 · 零售 · 数据截止 ${data.data_cutoff} · 真实数据待验收`);
    if ($('nf-result-scope')) { $('nf-result-scope').hidden = false; $('nf-result-scope').className = 'nf-result-scope is-neutral'; $('nf-result-scope').textContent = `引擎回测 · M1/M2 · 数据截止 ${data.data_cutoff}（内部方法核验，非交付文件）`; }
    if ($('nf-source-line')) $('nf-source-line').textContent = `数据来源：${data.source}（${data.data_status}） · 模型 ${data.model_version} · 生成时间 ${job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id}`;
    $('nf-metrics').innerHTML = `<div class="nf-metric"><p>M2 总量 WAPE</p><strong>${pct(data.wape_pct?.m2?.total)}</strong><span>M1 季节基线 ${pct(data.wape_pct?.m1?.total)} · M2 MAPE ${pct(data.mape_pct?.m2?.total)}</span></div><div class="nf-metric"><p>总量区间覆盖 · M2</p><strong>${coverPct(data.coverage_pct?.m2?.total)}</strong><span>${number(data.origins)} 个起点 × ${number(data.horizon)} 个月</span></div>`;
    $('nf-result-table').innerHTML = '<table><caption class="sr-only">引擎回测各序列 WAPE 与 MAPE</caption><thead><tr><th>序列</th>' + models.map((m) => `<th>${esc(modelLabel[m] || m)} WAPE（MAPE）</th>`).join('') + '</tr></thead><tbody>' + data.series.map((c) => `<tr><td>${esc(names[c] || c)}</td>` + models.map((m) => `<td>${pct(data.wape_pct?.[m]?.[c])}（${pct(data.mape_pct?.[m]?.[c])}）</td>`).join('') + '</tr>').join('') + '</tbody></table>' + models.filter((m) => m !== 'm1').map((m) => `<p class="nf-hint">${esc(modelLabel[m] || m)} 总量 P10–P90 覆盖率：${coverPct(data.coverage_pct?.[m]?.total)}</p>`).join('') + `<p class="nf-hint">${esc(data.note)}</p>`;
    text('nf-evidence-text', `数据来源：${data.source}（${data.data_status}）\n模型版本：${data.model_version}\n数据截止：${data.data_cutoff}\n回测协议：最近 ${data.origins} 个滚动起点，逐月评估前 ${data.horizon} 个月\n输入版本：${data.input_sha256}\n任务：${job.run_id}\n说明：M1/M2 使用同一份入库数据；回测只评估月度 P10–P90，年度区间未校准。`);
  }

  function renderProvinceBacktest(job) {
    const data = job.data; state.result = job;
    clearAssistant(); resetProvinceSplit();
    const pct = (v) => Number.isFinite(v) ? number(v, 2) + '%' : '—';
    const tiers = data.tier_summary || [], big = tiers.find((row) => row.tier.startsWith('大省'));
    $('nf-empty').hidden = true; $('nf-result-content').hidden = false; $('nf-download').disabled = false;
    $('nf-intervals').replaceChildren(); $('nf-decision').hidden = false;
    text('nf-decision', '分省回测只检验份额法能否把全国总量精度传导到省份；分层误差供内部方法比较，不代表分省业务精度，也不改变任何省份的模型选择。');
    text('nf-result-meta', `分省份额法回测 · ${number(data.provinces)} 省 · 最近 ${number(data.origins)} 个月 · 1 月步长 · 零售 · 数据截止 ${data.data_cutoff} · ${data.data_status === 'synthetic' ? '模拟数据' : '真实数据待验收'}`);
    if ($('nf-result-scope')) { $('nf-result-scope').hidden = false; $('nf-result-scope').className = 'nf-result-scope is-neutral'; $('nf-result-scope').textContent = `分省回测 · 份额法 · 数据截止 ${data.data_cutoff}（内部方法核验，非交付文件）`; }
    if ($('nf-source-line')) $('nf-source-line').textContent = `数据来源：分省 ${data.province_source} · 全国 ${data.source}（${data.data_status}） · 模型 ${data.model_version} · 生成时间 ${job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id}`;
    $('nf-metrics').innerHTML = `<div class="nf-metric"><p>全省平均 WAPE · 份额法</p><strong>${pct(data.overall?.share_wape_pct)}</strong><span>省级季节基线 ${pct(data.overall?.naive_wape_pct)} · 份额法 MAPE ${pct(data.overall?.share_mape_pct)}</span></div><div class="nf-metric"><p>大省 WAPE · 份额法</p><strong>${pct(big?.share_wape_pct)}</strong><span>大省指份额 ≥ 5%</span></div>`;
    $('nf-result-table').innerHTML = '<table><caption class="sr-only">分省回测分层 WAPE 与 MAPE</caption><thead><tr><th>层级</th><th>省数</th><th>份额法 WAPE（MAPE）</th><th>省级基线 WAPE（MAPE）</th></tr></thead><tbody>' + tiers.map((row) => `<tr><td>${esc(row.tier)}</td><td>${number(row.provinces)}</td><td>${pct(row.share_wape_pct)}（${pct(row.share_mape_pct)}）</td><td>${pct(row.naive_wape_pct)}（${pct(row.naive_mape_pct)}）</td></tr>`).join('') + '</tbody></table><details class="nf-evidence"><summary>查看各省明细</summary><table><thead><tr><th>省份</th><th>层级</th><th>份额法 WAPE（MAPE）</th><th>省级基线 WAPE（MAPE）</th></tr></thead><tbody>' + (data.rows || []).map((row) => `<tr><td>${esc(row.province)}</td><td>${esc(row.tier)}</td><td>${pct(row.share_wape_pct)}（${pct(row.share_mape_pct)}）</td><td>${pct(row.naive_wape_pct)}（${pct(row.naive_mape_pct)}）</td></tr>`).join('') + '</tbody></table></details><p class="nf-hint">' + esc(data.note) + '</p>';
    text('nf-evidence-text', `分省数据来源：${data.province_source}\n全国数据来源：${data.source}（${data.data_status}）\n模型版本：${data.model_version}\n数据截止：${data.data_cutoff}\n回测协议：最近 ${data.origins} 个月，逐省 1 月步长；份额法为滚动 12 月份额 × 全国实际值\n分省输入版本：${data.province_input_sha256}\n任务：${job.run_id}\n说明：分省加总恒等于全国；误差只反映本样本，不替代业务验收。`);
  }

  function renderChronos(job) {
    const data = job.data; state.result = job;
    clearAssistant(); resetProvinceSplit();
    const operation = data.forecast ? 'forecast' : 'backtest';
    const isSarimax = job.run_id.startsWith('sarimax-');
    if (!isSarimax) state.chronosRuns[operation] = job;
    rememberRun(job, operation, data.profile === 'gd_oil' ? 'oil' : isSarimax ? 'sarimax' : 'chronos');
    text('nf-chat-context', `已关联${isSarimax ? 'SARIMAX' : 'Chronos-2'}${operation === 'forecast' ? '销量预测' : '历史回测'}：${data.province} / ${data.energy}，截止 ${data.data_cutoff}。`);
    $('nf-empty').hidden = true; $('nf-result-content').hidden = false; $('nf-download').disabled = false;
    $('nf-decision').hidden = false; text('nf-decision', `决策含义：${data.decision_meaning}${data.forecast && data.interval_note ? ' ' + data.interval_note : ''}`);
    text('nf-result-meta', `${data.model} · ${data.province} · ${data.energy} · 零售 · ${data.scenario} · 数据截止 ${data.data_cutoff} · 真实数据待验收`);
    const scope = $('nf-result-scope'), sourceLine = $('nf-source-line');
    if (scope) {
      scope.hidden = false; scope.className = 'nf-result-scope is-explore';
      scope.textContent = `非生产口径，与交付报告不同源 · ${isSarimax ? 'SARIMAX' : 'Chronos-2'} 即时推理`;
    }
    if (sourceLine) {
      sourceLine.textContent = `数据来源：模型 ${data.model}（${data.model_revision}） · 生成时间 ${job.started_at || job.created_at || '—'} · 数据截止 ${data.data_cutoff} · 数据版本 run ${job.run_id} · 交付报告使用 M2（forecast-engine/outputs/forecast_{base,bull,bear}.csv）`;
    }
    $('nf-intervals').replaceChildren(); $('nf-metrics').replaceChildren();
    if (data.forecast) {
      const first = data.forecast[0];
      $('nf-metrics').innerHTML = `<div class="nf-metric"><p>${esc(first.month)} ${isSarimax ? '预测均值' : '预测 · P50'}</p><strong>${number(first.p50)}<small>辆</small></strong><span>${isSarimax ? '条件区间' : 'P10–P90'} ${number(first.p10)} — ${number(first.p90)} 辆</span></div><div class="nf-metric"><p>历史数据</p><strong>${data.history_months}<small>个月</small></strong><span>${esc(data.history_start)} — ${esc(data.data_cutoff)}</span></div>`;
      if (data.forecast.length > 1) {
        const rows = data.forecast;
        const bandRows = rows.map((r, i) => ({ r, i })).filter(({ r }) => r.p10 !== null && r.p90 !== null);
        const max = Math.max(...rows.map((r) => r.p90 ?? r.p50), 1), x = (i) => 24 + i * 552 / (rows.length - 1), y = (v) => 140 - 120 * v / max;
        const middle = rows.map((r, i) => `${x(i)},${y(r.p50)}`).join(' ');
        const band = bandRows.length > 1 ? `<polygon points="${bandRows.map(({ r, i }) => `${x(i)},${y(r.p90)}`).join(' ')} ${bandRows.map(({ r, i }) => `${x(i)},${y(r.p10)}`).reverse().join(' ')}" fill="#dce6ff"/>` : '';
        const bandLabel = bandRows.length < rows.length ? `前 ${bandRows.length} 个月显示区间，其余仅 P50` : (isSarimax ? '蓝线预测均值 · 条件 80% 区间' : '蓝线 P50 · 浅色范围 P10–P90');
        $('nf-intervals').innerHTML = `<p class="nf-chart-scope">非生产口径，与交付报告不同源</p><p class="nf-chart-title">${isSarimax ? 'SARIMAX' : 'Chronos-2'} 月度预测区间 <span>${bandLabel}</span></p><svg class="nf-chronos-chart" viewBox="0 0 600 160" role="img" aria-label="月度预测及区间，详细数值见下表"><line x1="24" y1="140" x2="576" y2="140" stroke="#e2e8f3"/>${band}<polyline points="${middle}" fill="none" stroke="#5274ed" stroke-width="3" vector-effect="non-scaling-stroke"/></svg><div class="nf-chart-axis"><span>${esc(rows[0].month)}</span><span>${esc(rows[rows.length-1].month)}</span></div>`;
      }
      $('nf-result-table').innerHTML = '<table><thead><tr><th>预测月</th><th>' + (isSarimax ? '区间下界' : 'P10') + ' · 辆</th><th>' + (isSarimax ? '预测均值' : 'P50') + ' · 辆</th><th>' + (isSarimax ? '区间上界' : 'P90') + ' · 辆</th></tr></thead><tbody>' + data.forecast.map((row) => `<tr><td>${esc(row.month)}</td><td>${row.p10 === null ? '—' : number(row.p10)}</td><td>${number(row.p50)}</td><td>${row.p90 === null ? '—' : number(row.p90)}</td></tr>`).join('') + '</tbody></table>';
    } else {
      const b = data.backtest;
      const mape = b.mape_pct === null ? '无法计算' : number(b.mape_pct, 2) + '%';
      const ref = b.reference_1_6;
      if (!isSarimax && data.province === '31省份合计' && data.energy === '四类合计（不含燃料电池）' && (ref.mape_pct === null || ref.mape_pct > 10 || ref.interval_coverage_pct < 70 || ref.interval_coverage_pct > 90)) {
        text('nf-decision', '1–6 个月回测尚未达到迁移文档总量参考门槛（MAPE ≤ 10%，覆盖率 70%–90%）；四类合计不含燃料电池，口径不完全相同，仅作内部比较。');
      } else {
        text('nf-decision', '本次回测仅供内部核验；是否满足业务精度及发布要求仍需完整评审。');
      }
      $('nf-metrics').innerHTML = `<div class="nf-metric"><p>1–12 个月 MAPE · 内部核验</p><strong>${esc(mape)}</strong><span>正实际值样本 ${b.mape_eligible}；零值排除 ${b.zero_actual_excluded}</span></div><div class="nf-metric"><p>${isSarimax ? '条件区间覆盖率' : '月度 P10–P90 覆盖率'}</p><strong>${number(b.interval_coverage_pct, 1)}<small>%</small></strong><span>${b.origins} 个起点 · ${b.observations} 个预测点</span></div>`;
      const pct = (x) => x === null ? '无法计算' : number(x, 2) + '%';
      $('nf-result-table').innerHTML = '<p class="nf-hint">' + esc(b.note) + '</p><table><thead><tr><th>预测期</th><th>MAE · 辆</th><th>模型 WAPE</th><th>季节基线 WAPE</th><th>区间覆盖</th></tr></thead><tbody>' + Object.entries(b.by_horizon).map(([h, x]) => `<tr><td>${esc(h)} 个月</td><td>${number(x.mae)}</td><td>${pct(x.wape_pct)}</td><td>${pct(x.seasonal_naive_wape_pct)}</td><td>${pct(x.interval_coverage_pct)}</td></tr>`).join('') + '</tbody></table><details class="nf-evidence"><summary>查看各起点明细</summary><table><thead><tr><th>起点</th><th>目标月</th><th>实际 · 辆</th><th>' + (isSarimax ? '区间下界' : 'P10') + '</th><th>' + (isSarimax ? '预测均值' : 'P50') + '</th><th>' + (isSarimax ? '区间上界' : 'P90') + '</th></tr></thead><tbody>' + b.records.map((r) => `<tr><td>${esc(r.origin)}</td><td>${esc(r.month)}</td><td>${number(r.actual)}</td><td>${number(r.p10)}</td><td>${number(r.p50)}</td><td>${number(r.p90)}</td></tr>`).join('') + '</tbody></table></details>';
    }
    if (data.benchmark) {
      const labels = {oil_lag1:'油价滞后1月（主试验）',oil_lag3:'油价滞后3月（敏感性）',sarimax:data.model_revision.startsWith('log-constrained-') ? 'SARIMAX对数基线（无变量）' : 'SARIMAX线性基线（旧版）',chronos:'Chronos-2'};
      const pct = (v) => v === null ? '无法计算' : number(v,2)+'%';
      const failures = document.createElement('p'); failures.className = 'nf-hint';
      failures.textContent = (data.stability_passed ? '12个起点数值检查全部成功，业务精度未通过。' : `稳定性未通过：${data.failures.length} 次模型/起点失败；下表仅比较共同成功起点，不代表完整回测通过。`) + (data.recommendation || '');
      $('nf-result-table').appendChild(failures);
      $('nf-result-table').innerHTML += '<h3>共同窗口模型比较</h3><p>各模型历史从2020-04开始，使用相同起点；不按本次回测自动选模型。</p><table><thead><tr><th>模型</th><th>预测期</th><th>样本数</th><th>MAE · 辆</th><th>WAPE</th><th>条件/分位区间覆盖</th><th>季节基线WAPE</th></tr></thead><tbody>' + Object.entries(data.benchmark).flatMap(([key,value]) => Object.entries(value.by_horizon).map(([h,row]) => `<tr><td>${esc(labels[key])}</td><td>${esc(h)}月</td><td>${number(row.observations)}</td><td>${number(row.mae)}</td><td>${pct(row.wape_pct)}</td><td>${pct(row.interval_coverage_pct)}</td><td>${pct(row.seasonal_naive_wape_pct)}</td></tr>`)).join('') + '</tbody></table><details><summary>查看失败起点和原因</summary><pre>' + esc(JSON.stringify(data.failures,null,2)) + '</pre></details>';
    }
    text('nf-evidence-text', `来源：${data.source}\n输入 SHA256：${data.source_sha256}\n模型：${data.model}（${data.model_revision}）\n方法：${data.method}\n后处理：${data.postprocessing}\n历史：${data.history_start} — ${data.data_cutoff}\n缺项处理：${data.missing_combination}\n决策含义：${data.decision_meaning}\n任务：${job.run_id}` + (data.profile === 'gd_oil' ? '\n油价假设：' + JSON.stringify(data.assumptions || {}) + '\n油价文件指纹：' + JSON.stringify(data.oil_hashes) + '\n限制：' + data.limitations.join('；') : ''));
  }

  async function run(event) {
    event.preventDefault(); if (state.busy) return;
    const selected = state.mode;
    if (selected.startsWith('chronos')) {
      const selectedModel = $('nf-forecast-model').value;
      const currentModel = selectedModel !== 'chronos' ? state.sarimax : state.chronos;
      if (!currentModel || !currentModel.model_available) { setState('模型或数据不可用', '检查本地模型依赖与历史数据后重试。', true); return; }
      state.result = null; clearAssistant(); $('nf-comparison').hidden = true; $('nf-comparison').replaceChildren();
      $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
      controls(true); setState('正在提交', '使用本地预测模型，不调用大语言模型。');
      try {
        const endpoint = selectedModel !== 'chronos' ? '/api/forecast-engine/sarimax-jobs' : '/api/forecast-engine/chronos-jobs';
        let job = await request(endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ operation: selected === 'chronos' ? 'forecast' : 'backtest', province: $('nf-chronos-region').value, energy: $('nf-chronos-energy').value, cutoff: $('nf-chronos-cutoff').value, horizon: Number($('nf-chronos-horizon').value), ...(selectedModel === 'oil' ? {profile:'gd_oil'} : {}) }) });
        const started = Date.now();
        while (job.status === 'running') {
          setState('模型计算中', `已用时 ${Math.floor((Date.now() - started) / 1000)} 秒。`);
          if (Date.now() - started > 600000) throw new Error('等待超时，请稍后查看本地计算回执。');
          await new Promise((resolve) => setTimeout(resolve, 1200));
          job = await request(endpoint + '?run_id=' + encodeURIComponent(job.run_id));
        }
        if (job.status !== 'completed') throw new Error(job.message || '计算没有完成。');
        renderChronos(job); setState('结果已生成', '预测及回测仅供内部核验；数据和任务回执已保留。');
      } catch (error) { setState('本次操作未完成', error.message, true); }
      finally { controls(false); }
      return;
    }
    if (selected === 'engine-backtest') {
      state.result = null; clearAssistant(); resetProvinceSplit();
      $('nf-comparison').hidden = true; $('nf-comparison').replaceChildren();
      $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
      controls(true); setState('正在提交', '引擎回测只读取当前入库数据，不调用大语言模型。');
      try {
        let job = await request('/api/forecast-engine/engine-backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const started = Date.now();
        while (job.status === 'running') {
          setState('引擎回测中', `已用时 ${Math.floor((Date.now() - started) / 1000)} 秒；M1/M2 滚动起点回测。`);
          if (Date.now() - started > 420000) throw new Error('等待超时，后台回执已保留。');
          await new Promise((resolve) => setTimeout(resolve, 1500));
          job = await request('/api/forecast-engine/engine-backtest?run_id=' + encodeURIComponent(job.run_id));
        }
        if (job.status !== 'completed') throw new Error(job.message || '回测没有完成。');
        renderBacktest(job); setState('回测结果已生成', '滚动起点回测完成；仅供内部方法核验。');
      } catch (error) { setState('本次操作未完成', error.message, true); }
      finally { controls(false); }
      return;
    }
    if (selected === 'province-backtest') {
      state.result = null; clearAssistant(); resetProvinceSplit();
      $('nf-comparison').hidden = true; $('nf-comparison').replaceChildren();
      $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
      controls(true); setState('正在提交', '分省回测只读取当前入库数据，不调用大语言模型。');
      try {
        let job = await request('/api/forecast-engine/province-backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        const started = Date.now();
        while (job.status === 'running') {
          setState('分省回测中', `已用时 ${Math.floor((Date.now() - started) / 1000)} 秒；31 省份额法与省级季节基线。`);
          if (Date.now() - started > 360000) throw new Error('等待超时，后台回执已保留。');
          await new Promise((resolve) => setTimeout(resolve, 1500));
          job = await request('/api/forecast-engine/province-backtest?run_id=' + encodeURIComponent(job.run_id));
        }
        if (job.status !== 'completed') throw new Error(job.message || '分省回测没有完成。');
        renderProvinceBacktest(job); setState('分省回测结果已生成', '份额法与省级基线对比完成；仅供内部方法核验。');
      } catch (error) { setState('本次操作未完成', error.message, true); }
      finally { controls(false); }
      return;
    }
    if (selected === 'explain' && !state.runId) { setState('请先运行预测', '依据追溯需要本轮已完成的预测任务。', true); return; }
    let tool, args;
    if (selected === 'forecast') { tool = 'run_forecast'; args = { scenario: $('nf-scenario').value }; }
    else if (selected === 'scenario') { tool = 'adjust_scenario'; args = { event_id: $('nf-event').value, mult: Number($('nf-mult').value) }; }
    else if (selected === 'indicator') { tool = 'query_indicator'; args = { powertrain: $('nf-powertrain').value, start: $('nf-start').value, end: $('nf-end').value }; }
    else { tool = 'explain_forecast'; args = { ym: $('nf-month').value, powertrain: $('nf-powertrain').value, scenario: $('nf-scenario').value }; }
    if (selected === 'forecast') {
      setEmptyState(`生产预测 · 数据截止 ${state.engine?.data_cutoff || '—'}`, '正在运行 M2 分位数模型，读取与交付文件同模型、同数据快照的生产结果。', '与交付文件 forecast-engine/outputs/forecast_{base,bull,bear}.csv 同源');
    }
    controls(true); setState('正在提交', '只调用数学引擎，不调用大模型。');
    try {
      let job = await request('/api/forecast-engine/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tool, arguments: args, run_id: selected === 'explain' ? state.runId : '' }) });
      const started = Date.now();
      while (job.status === 'running') {
        setState('数学引擎计算中', `已用时 ${Math.floor((Date.now() - started) / 1000)} 秒；任务状态来自后端。`);
        if (Date.now() - started > 190000) throw new Error('等待结果超时，后台回执已保留。');
        await new Promise((resolve) => setTimeout(resolve, 1200));
        job = await request('/api/forecast-engine/jobs?run_id=' + encodeURIComponent(job.run_id));
      }
      if (job.status !== 'completed') throw new Error(job.message || '预测没有完成。');
      render(job); setState(selected === 'forecast' ? '生产预测已生成' : '结果已生成', selected === 'forecast' ? 'M2 生产口径；数据版本、情景与计算回执已保存。' : '数据版本、情景和计算回执已保存；当前仅供内部核验。');
    } catch (error) {
      setState('本次操作未完成', error.message, true);
      if (selected === 'forecast' && $('nf-result-scope')) {
        $('nf-result-scope').hidden = false; $('nf-result-scope').className = 'nf-result-scope is-neutral';
        $('nf-result-scope').textContent = `生产预测 · 数据截止 ${state.engine?.data_cutoff || '—'}（本次现算失败；交付文件仍为 forecast-engine/outputs/forecast_base.csv）`;
      }
    }
    finally { controls(false); }
  }

  let productionLoading = false;
  async function ensureProduction() {
    if (state.mode !== 'forecast' || state.busy || productionLoading) return;
    const cached = readProductionCache();
    if (cached && cached.status === 'completed' && cached.data) {
      render(cached);
      setState('已读取生产预测', `本次会话缓存 · M2 生产口径 · 数据截止 ${cached.data.data_cutoff}。`);
      return;
    }
    productionLoading = true;
    const scenario = $('nf-scenario').value || 'base';
    setEmptyState('生产预测', '正在读取已落盘的生产预测结果…', '直接读取 forecast-engine/outputs/forecast_{base,bull,bear}.csv，不重算');
    setState('正在读取落盘快照', '只读接口读取已生成结果，不会触发 M2 重算。');
    try {
      const job = await request(`/api/forecast-engine/snapshot?scenario=${encodeURIComponent(scenario)}`, {}, 15000);
      if (!job || job.status !== 'completed' || !job.data) throw new Error((job && job.message) || '预测快照读取失败。');
      if (state.mode !== 'forecast' || state.result) return;
      render(job);
      setState('已读取生产预测快照', `落盘文件 ${job.data.snapshot?.national?.file || '—'} · 数据截止 ${job.data.data_cutoff}；未重算。`);
    } catch (error) {
      if (state.mode !== 'forecast' || state.result) return;
      $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
      setEmptyState('数据未生成，请先运行预测', `${esc(error.message)}<br>可点击「重跑生产预测」生成后再查看；本页不会自动触发重算。`, '只读接口未读取到可用结果');
      setState('未找到预测快照', error.message, true);
    } finally { productionLoading = false; }
  }

  async function chat(event) {
    event.preventDefault(); const question = $('nf-question').value.trim(); if (!question) return;
    const job = state.result;
    if (!job || !/^(?:chronos|sarimax)-[a-f0-9]{32}$/.test(job.run_id || '') || job.status !== 'completed') {
      $('nf-chat-answer').hidden = false; text('nf-chat-answer', '请先运行销量预测或历史回测，再基于该结果提问。'); return;
    }
    const operation = job.data.forecast ? 'forecast' : 'backtest';
    const other = state.modelRuns[operation === 'forecast' ? 'backtest' : 'forecast'][job.run_id.startsWith('sarimax-') ? 'sarimax' : 'chronos'];
    const keys = ['source_sha256','data_cutoff','province','energy','model','scenario'];
    const related = other && keys.every((key) => other.data[key] === job.data[key]) ? other.run_id : '';
    const runId = job.run_id;
    $('nf-chat-submit').disabled = true; $('nf-chat-answer').hidden = false;
    const loading = document.createElement('p'); loading.textContent = '正在本机分析当前任务的数据…'; $('nf-chat-answer').appendChild(loading);
    try {
      const result = await request('/api/forecast-engine/local-insights', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ run_id: runId, related_run_id: related, question, prior_questions: state.priorQuestions.slice(-6) }) }, 60000);
      if (!state.result || state.result.run_id !== runId) return;
      loading.remove();
      const entry = document.createElement('div'); entry.className = 'nf-chat-entry';
      const prompt = document.createElement('strong'); prompt.textContent = '您：' + question; entry.appendChild(prompt);
      const list = document.createElement('ul');
      result.facts.forEach((fact) => { const item = document.createElement('li'); item.textContent = fact; list.appendChild(item); });
      entry.appendChild(list);
      const note = document.createElement('p'); note.className = 'nf-hint'; note.textContent = result.message; entry.appendChild(note);
      $('nf-chat-answer').appendChild(entry); state.priorQuestions.push(question); state.priorQuestions = state.priorQuestions.slice(-6); $('nf-question').value = '';
    } catch (error) { loading.textContent = '本次分析未完成：' + error.message; }
    finally { $('nf-chat-submit').disabled = false; }
  }

  async function deepseekAnalysis() {
    const job = state.result;
    if (!job || job.status !== 'completed' || !job.data || !job.data.forecast || !/^(?:chronos|sarimax)-[a-f0-9]{32}$/.test(job.run_id || '')) {
      $('nf-chat-answer').hidden = false;
      text('nf-chat-answer', '请先运行未来销量预测；历史回测不能发送给 DeepSeek。');
      return;
    }
    const runId = job.run_id;
    $('nf-ai-submit').disabled = true;
    $('nf-chat-answer').hidden = false;
    const loading = document.createElement('p');
    loading.textContent = '正在通过预测信息质量门并调用 DeepSeek…';
    $('nf-chat-answer').appendChild(loading);
    try {
      const result = await request('/api/forecast-engine/deepseek-insights', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId, intent: $('nf-ai-intent').value, model: $('nf-ai-model').value })
      }, 75000);
      if (!state.result || state.result.run_id !== runId) return;
      loading.remove();
      const entry = document.createElement('div'); entry.className = 'nf-chat-entry';
      const title = document.createElement('strong'); title.textContent = result.model + ' · 预测业务分析'; entry.appendChild(title);
      const analysis = document.createElement('p'); analysis.textContent = result.analysis; analysis.style.whiteSpace = 'pre-wrap'; entry.appendChild(analysis);
      const note = document.createElement('p'); note.className = 'nf-hint'; note.textContent = result.message + ' 分析仅供内部核验，不能替代业务验收。'; entry.appendChild(note);
      $('nf-chat-answer').appendChild(entry);
    } catch (error) { loading.textContent = 'DeepSeek 分析未完成：' + error.message; }
    finally { $('nf-ai-submit').disabled = false; }
  }

  async function compareModels() {
    const operation = state.mode === 'chronos-backtest' ? 'backtest' : 'forecast';
    const chronos = state.modelRuns[operation].chronos, sarimax = state.modelRuns[operation].sarimax;
    const target = $('nf-comparison'); target.hidden = false;
    if (![chronos, sarimax].every((job) => matchingRun(job, operation))) {
      target.textContent = `请按当前条件分别运行两种模型的${operation === 'forecast' ? '销量预测' : '历史回测'}。`; return;
    }
    const c = chronos.data, s = sarimax.data;
    const keys = ['source_sha256','data_cutoff','history_start','province','energy','metric','unit'];
    if (keys.some((key) => !c[key] || c[key] !== s[key])) {
      target.textContent = '两个结果的数据版本或统计范围不同，请按相同条件重新运行。'; return;
    }
    if (operation === 'forecast') {
      const cr = c.forecast, sr = s.forecast;
      if (!Array.isArray(cr) || !Array.isArray(sr) || !cr.length || cr.length !== sr.length || cr.some((row,i) => row.month !== sr[i]?.month || ![row.p10,row.p50,row.p90,sr[i].p10,sr[i].p50,sr[i].p90].every(Number.isFinite))) {
        target.textContent = '两个预测的月份或结果不一致，请重新运行。'; return;
      }
      target.innerHTML = '<h3>同条件销量预测比较</h3><p class="nf-hint">同一地区、动力类型、数据版本、截止月和预测月数。Chronos-2 是预测中位数，SARIMAX 是预测均值；两者的预测范围采用不同方法，不能直接视为同等准确。</p><table><thead><tr><th>预测月</th><th>Chronos-2 中位数 · 辆</th><th>Chronos-2 预测范围 · 辆</th><th>SARIMAX 均值 · 辆</th><th>SARIMAX 预测范围 · 辆</th></tr></thead><tbody>' + cr.map((row,i) => `<tr><td>${esc(row.month)}</td><td>${number(row.p50)}</td><td>${number(row.p10)} — ${number(row.p90)}</td><td>${number(sr[i].p50)}</td><td>${number(sr[i].p10)} — ${number(sr[i].p90)}</td></tr>`).join('') + '</tbody></table>';
      return;
    }
    target.textContent = '正在核对回测范围与起点…';
    try {
      const result = await request('/api/forecast-engine/model-comparison', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({chronos_run_id:chronos.run_id,sarimax_run_id:sarimax.run_id}) });
      if (state.modelRuns.backtest.chronos !== chronos || state.modelRuns.backtest.sarimax !== sarimax || state.mode !== 'chronos-backtest' || !matchingRun(chronos, operation) || !matchingRun(sarimax, operation)) return;
      const pct = (value) => value === null ? '无法计算' : number(value, 2) + '%';
      target.innerHTML = '<h3>同口径回测记分卡</h3><p>' + esc(result.province) + ' / ' + esc(result.energy) + ' · 截止 ' + esc(result.data_cutoff) + ' · ' + number(result.origins) + ' 个共同起点</p><p class="nf-hint">' + esc(result.note) + '</p><p class="nf-hint">' + esc(result.horizon_note) + '</p><table><thead><tr><th>预测期</th><th>样本数</th><th>Chronos MAE · 辆</th><th>SARIMAX MAE · 辆</th><th>季节基线 MAE · 辆</th><th>Chronos WAPE</th><th>SARIMAX WAPE</th><th>季节基线 WAPE</th><th>Chronos 覆盖率</th><th>SARIMAX 覆盖率</th><th>本组误差较低的方法</th></tr></thead><tbody>' + result.rows.map((row) => `<tr><td>第 ${number(row.horizon)} 个月</td><td>${number(row.observations)}</td><td>${number(row.chronos.mae)}</td><td>${number(row.sarimax.mae)}</td><td>${number(row.seasonal_naive_mae)}</td><td>${pct(row.chronos.wape_pct)}</td><td>${pct(row.sarimax.wape_pct)}</td><td>${pct(row.seasonal_naive_wape_pct)}</td><td>${pct(row.chronos.interval_coverage_pct)}</td><td>${pct(row.sarimax.interval_coverage_pct)}</td><td>${esc(row.lowest_wape_models?.join('、') || '无法判断')}</td></tr>`).join('') + '</tbody></table><p class="nf-hint">' + esc(result.selection_policy) + '</p>';
    } catch (error) { target.textContent = '无法比较：' + error.message; }
  }

  function renderCapability(data) {
    const pct = (value) => (value == null ? '—' : Number(value).toFixed(2) + '%');
    text('nf-capability-meta', `${data.total_cells} 格 · ${data.usable_cells} 可用 / ${data.reference_cells} 参考值 · ${data.model_version}`);
    text('nf-capability-summary', '可用格需同时满足体量（近 24 月月均 ≥300 辆）、样本（有效起点）与精度（WAPE ≤ 视界阈值）；未过门槛的格标注为参考值。');
    let html = '<table class="nf-capability-table"><thead><tr><th>结构维度</th><th>类别</th><th>覆盖省</th><th>h1</th><th>h3</th><th>h6</th><th>h12</th></tr></thead><tbody>';
    (data.structure.dimensions || []).forEach((dim) => {
      const horizons = dim.horizons || [1, 3, 6, 12];
      dim.categories.forEach((item, index) => {
        html += `<tr>${index === 0 ? `<td rowspan="${dim.categories.length}">${esc(dim.label)}</td>` : ''}<td>${esc(item.label)}</td><td>${esc(item.coverage)}</td>` +
          horizons.map((h) => `<td>${pct(item.values[String(h)])}</td>`).join('') + '</tr>';
      });
    });
    const basis = data.structure.h12_basis === 'naive'
      ? '；h12 为冻结季节基线（= h1 naive），不代表独立年度信息' : '';
    html += `</tbody></table><p class="nf-hint">结构窗：${esc(data.structure.window)}${basis}。</p>`;
    $('nf-capability-structure').innerHTML = html;

    let matrix = '';
    (data.powertrains || []).forEach((group) => {
      matrix += `<h3 class="nf-capability-pt">${esc(group.label)}（${group.cells.length} 省）</h3><table class="nf-capability-table"><thead><tr><th>省</th>` +
        data.horizons.map((h) => `<th>h${h}</th>`).join('') + '</tr></thead><tbody>';
      group.cells.forEach((cell) => {
        matrix += `<tr><td>${esc(cell.province)}</td>` + data.horizons.map((h) => {
          const wape = cell.wape[String(h)];
          const ok = cell.usable[String(h)];
          return `<td class="${ok ? 'nf-ok' : 'nf-ref'}">${wape == null ? '—' : Number(wape).toFixed(1) + '%'}${ok ? '' : ' ·参考'}</td>`;
        }).join('') + '</tr>';
      });
      matrix += '</tbody></table>';
    });
    $('nf-capability-matrix-body').innerHTML = matrix;
    $('nf-capability-matrix').hidden = false;
  }

  const MH_HORIZONS = [1, 3, 6, 12];
  const mhPct = (value) => (value === null || value === undefined) ? '—' : number(value, 2) + '%';
  const mhBadge = (data) => {
    if (data.recommendation === 'recommended') return '<span class="nf-tier nf-tier-point">推荐</span>';
    if (data.recommendation === 'not_recommended') return '<span class="nf-tier nf-tier-restricted">不推荐</span>';
    return '<span class="nf-tier nf-tier-shadow">参考 · shadow</span>';
  };

  async function renderMultiHorizon() {
    const national = $('nf-mh-national');
    if (!national) return;
    national.innerHTML = '<p class="nf-hint">正在读取多视界交付…</p>';
    try {
      const meta = await request('/forecast/v1/meta');
      const months = meta.prediction_months || {};
      const combo = (meta.recommended_combination || {}).national || {};
      text('nf-mh-meta', `数据截止 ${meta.data_cutoff} · 口径 ${meta.caliber} · 访问控制 ${meta.auth_mode === 'off' ? '已关闭（调试）' : 'IP 白名单'}`);
      if ($('nf-mh-limit')) text('nf-mh-limit', meta.combination_note || '');
      const nationalRows = await Promise.all(MH_HORIZONS.map((horizon) => {
        const model = String(combo[String(horizon)] || (horizon === 1 ? 'B0' : 'N0')).toLowerCase();
        return request(`/forecast/v1/national?month=${months[String(horizon)]}&model=${model}&horizon=${horizon}`);
      }));
      national.innerHTML = '<table><caption class="sr-only">全国多视界只读预测</caption><thead><tr><th>预测月</th><th>视界</th><th>模型</th><th>预测值 · 万辆</th><th>数据截止</th><th>回测 WAPE</th><th>生成方式 / 不确定性</th><th>标注</th></tr></thead><tbody>'
        + nationalRows.map((row) => `<tr><td>${esc(row.forecast_month)}</td><td>h${esc(row.horizon)}</td><td>${esc(row.model)}</td><td>${wan(row.forecast_value)}</td><td>${esc(row.data_cutoff)}</td><td>${mhPct(row.backtest && row.backtest.wape_pct)}</td><td>${esc(row.generation_method || '—')}<span class="nf-tier-reason">${esc(row.uncertainty || '')}</span></td><td>${mhBadge(row)}</td></tr>`).join('')
        + '</tbody></table>';

      const block = $('nf-mh-province-block'), target = $('nf-mh-province');
      if (!block || !target) return;
      target.textContent = '正在读取省级多视界交付…';
      const payloads = await Promise.all(MH_HORIZONS.map((horizon) => {
        const model = horizon === 12 ? 'p0' : 'a';
        return request(`/forecast/v1/province?month=${months[String(horizon)]}&model=${model}&horizon=${horizon}`, {}, 60000);
      }));
      const cellFor = (payload, province) => (payload.items || []).find((row) => row.province === province) || null;
      const provinces = (payloads[0].items || []).map((item) => item.province);
      const header = MH_HORIZONS.map((horizon) => `<th>h${horizon}${horizon === 12 ? ' · P0' : ' · A'}</th>`).join('');
      target.innerHTML = '<p class="nf-hint">A=滚动 12 月份额 × 全国锚（h1 锚 B0、h3/6/12 锚 N0），省加总等于全国锚；h12 展示 P0。东北三省与受限省推荐 P1/P0，表内标出差异；受限省仅参考，不作业务承诺。</p>'
        + '<div class="nf-province-scroll"><table class="nf-province-table"><caption class="sr-only">省级多视界只读预测</caption><thead><tr><th>省份</th>' + header + '<th>推荐模型</th><th>标注</th></tr></thead><tbody>'
        + provinces.map((province) => {
          const first = cellFor(payloads[0], province);
          const cells = payloads.map((payload, index) => {
            const item = cellFor(payload, province) || {};
            const display = MH_HORIZONS[index] === 12 ? 'P0' : 'A';
            const mismatch = item.recommended_model && item.recommended_model !== display;
            return `<td>${wan(item.forecast_value)}${mismatch ? `<span class="nf-tier-reason">该省推荐 ${esc(item.recommended_model)}</span>` : ''}</td>`;
          }).join('');
          const restricted = first && first.tier === '受限';
          const recommended = [...new Set(payloads.map((payload) => (cellFor(payload, province) || {}).recommended_model).filter(Boolean))].join(' / ') || '—';
          const badges = (restricted ? '<span class="nf-tier nf-tier-restricted">受限 · 仅参考</span>' : '')
            + (recommended === 'A' ? '<span class="nf-tier nf-tier-point">分配层</span>' : '')
            + (recommended !== 'A' && !restricted ? '<span class="nf-tier nf-tier-shadow">回退推荐</span>' : '');
          const context = first ? [first.region, first.size_group].filter(Boolean).join(' · ') : '';
          return `<tr><td>${esc(province)}</td>${cells}<td>${esc(recommended)}</td><td>${badges || '—'}<span class="nf-tier-reason">${esc(context)}</span></td></tr>`;
        }).join('')
        + '</tbody></table></div>';
      block.hidden = false;
      renderExtraCandidates(meta.extra_capabilities || {});
    } catch (error) {
      national.innerHTML = `<p class="nf-hint">多视界只读数据暂不可用：${esc(error.message)}</p>`;
    }
  }

  async function renderExtraCandidates(capabilities) {
    const energyHost = $('nf-mh-energy'), shadowHost = $('nf-mh-shadow');
    if (!energyHost && !shadowHost) return;
    if (capabilities.province_energy !== false) {
      try {
        const energy = await request('/forecast/v1/province/energy', {}, 60000);
        const tiers = energy.tier_summary || {};
        const methods = energy.method_summary || {};
        const items = energy.items || [];
        const groups = { ice: [], bev: [], phev_incl_erev: [], hev: [] };
        items.forEach((item) => { (groups[item.energy] = groups[item.energy] || []).push(item); });
        const methodLabel = { bu_recon: 'BU_recon', share_fallback: '份额回退' };
        let html = `<p class="nf-hint">混合口径：可用格为 <strong>BU_recon</strong>（四类池化 LightGBM 缩放至该省 A_share 总量），无样本/不可用格回退滚动 12 月份额（<strong>share_fallback</strong>）；四类加总精确等于省级总量锚，总量层 A_share 未改，TD_A 仅作对照。非生产、不作业务承诺。本次 ${number(items.length)} 格：BU_recon ${number(methods.bu_recon || 0)}、份额回退 ${number(methods.share_fallback || 0)}；可用 ${number(tiers['可用'] || 0)}、受限 ${number(tiers['受限'] || 0)}、不可用 ${number(tiers['不可用'] || 0)}。</p>`;
        Object.keys(groups).forEach((key) => {
          const rows = groups[key];
          if (!rows.length) return;
          html += `<h4 class="nf-capability-pt">${esc(rows[0].energy_class)}（${rows.length} 省）</h4>`
            + '<table class="nf-capability-table"><thead><tr><th>省</th><th>2026-12 预测 · 万辆</th><th>方法</th><th>h1 回测 WAPE（BU / TD_A）</th><th>判定</th></tr></thead><tbody>'
            + rows.map((row) => `<tr><td>${esc(row.province)}</td><td>${wan(row.forecast_value)}</td><td>${esc(methodLabel[row.method] || row.method || '')}</td><td>${mhPct(row.backtest && row.backtest.bu_recon_wape_pct)} / ${mhPct(row.backtest && row.backtest.td_a_wape_pct)}</td><td>${esc(row.tier)}</td></tr>`).join('')
            + '</tbody></table>';
        });
        energyHost.innerHTML = html;
        $('nf-energy-block').hidden = false;
      } catch (error) {
        energyHost.innerHTML = `<p class="nf-hint">省级能源四类数据暂不可用：${esc(error.message)}</p>`;
        $('nf-energy-block').hidden = false;
      }
    }
    if (capabilities.shadow === false) return;
    try {
      const shadow = await request('/forecast/v1/shadow', {}, 60000);
      const candidates = shadow.candidates || [];
      const runs = shadow.shadow_runs || [];
      let html = '<p class="nf-hint">影子候选只作方向/量级观察：不替换生产，不改默认展示；候选差值是模型差异，不是精度结论。</p>'
        + '<table class="nf-capability-table"><thead><tr><th>候选</th><th>状态</th><th>判定</th><th>关键指标</th><th>证据</th></tr></thead><tbody>'
        + candidates.map((row) => {
          const metrics = row.name === 'MinT_WLS'
            ? `A ${mhPct(row.metrics && row.metrics.A_fixed && row.metrics.A_fixed.h1)} / MinT ${mhPct(row.metrics && row.metrics.MinT_WLS && row.metrics.MinT_WLS.h1)}（h1）`
            : row.name === 'TFT(3.146)'
              ? `省级 h1 WAPE ${mhPct(row.metrics && row.metrics.province_wape_h1)}`
              : `最优 h1 ${esc(JSON.stringify(row.metrics && row.metrics.best_h1 || {}))}`;
          return `<tr><td>${esc(row.name)}</td><td>${esc(row.status)}</td><td>${esc(row.decision)}</td><td>${metrics}</td><td><code>${esc(row.evidence || '')}</code></td></tr>`;
        }).join('')
        + '</tbody></table>';
      if (runs.length) {
        html += '<h4 class="nf-capability-pt">影子比对索引</h4><table class="nf-capability-table"><thead><tr><th>预测月</th><th>视界</th><th>生成时间</th><th>全国 B0 差</th><th>省级 A 差</th></tr></thead><tbody>'
          + runs.map((run) => `<tr><td>${esc(run.month)}</td><td>h${esc(run.horizon)}</td><td>${esc(run.generated_at)}</td><td>${mhPct(run.national_b0_vs_prod_pct)}</td><td>${mhPct(run.province_a_vs_prod_pct)}</td></tr>`).join('')
          + '</tbody></table>';
      }
      shadowHost.innerHTML = html;
      $('nf-shadow-block').hidden = false;
    } catch (error) {
      shadowHost.innerHTML = `<p class="nf-hint">影子候选数据暂不可用：${esc(error.message)}</p>`;
      $('nf-shadow-block').hidden = false;
    }
  }

  async function load() {
    if (loaded || loading) return; loading = true;
    const root = $('forecast-engine-mount');
    try {
      const response = await fetch('/forecast-engine-view'); if (!response.ok) throw new Error('新版工作区加载失败。');
      root.innerHTML = await response.text();
      document.querySelectorAll('[data-nf-mode]').forEach((el) => el.addEventListener('click', () => mode(el.dataset.nfMode)));
      $('nf-form').addEventListener('submit', run); $('nf-chat-form').addEventListener('submit', chat);
      $('nf-ai-submit').addEventListener('click', deepseekAnalysis);
      $('nf-compare').addEventListener('click', compareModels);
      $('nf-forecast-model').addEventListener('change', () => {
        state.result = null; $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
        clearAssistant();
        text('nf-model-hint', $('nf-forecast-model').value === 'oil' ? '仅广东插混（含增程），最多12月。使用92号月均油价，固定滞后1月，未来油价保持最近水平；当前快照内部试验，非因果。回测同时计算共同窗口模型比较。' : $('nf-forecast-model').value === 'sarimax' ? '根据历史销量的趋势和季节变化预测未来销量，可与 Chronos-2 对比参考；暂未考虑价格、优惠和油价等因素。' : '根据历史销量走势预测未来销量，并给出可能范围，帮助您提前规划。');
        text('nf-interval-label', $('nf-forecast-model').value !== 'chronos' ? '1–3 月条件 80% 区间；4–12 月仅均值' : '1–3 月 P10 / P50 / P90；4–12 月仅 P50');
        const operation = state.mode === 'chronos-backtest' ? 'backtest' : 'forecast';
        const saved = state.modelRuns[operation][$('nf-forecast-model').value];
        if (state.mode.startsWith('chronos') && matchingRun(saved, operation)) { renderChronos(saved); setState('已恢复模型结果', '当前条件下的结果已从本机记录恢复。'); }
        else setState('模型已更改', '请运行当前条件下的预测或历史回测。');
        refreshCompareHint();
      });
      ['nf-chronos-region', 'nf-chronos-energy', 'nf-chronos-cutoff', 'nf-chronos-horizon'].forEach((id) => {
        $(id).addEventListener('change', () => {
          $('nf-comparison').hidden = true; $('nf-comparison').replaceChildren(); refreshCompareHint();
          if (!state.mode.startsWith('chronos') || !state.result) return;
          state.result = null; $('nf-empty').hidden = false; $('nf-result-content').hidden = true; $('nf-download').disabled = true;
          clearAssistant();
          setState('条件已更改', '请重新运行，避免把上一次结果当作新条件的预测。');
        });
      });
      $('nf-event').addEventListener('change', () => { const event = state.events.find((item) => item.event_id === $('nf-event').value); if (event) $('nf-mult').value = event.mult_base; });
      $('nf-download').addEventListener('click', () => { if (!state.result) return; const url = URL.createObjectURL(new Blob([JSON.stringify(state.result, null, 2)], { type: 'application/json' })); const link = document.createElement('a'); link.href = url; link.download = '新版市场预测-内部核验-' + state.result.run_id + '.json'; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); });
      const data = await request('/api/forecast-engine/status'); state.engine = data; state.events = data.events;
      text('nf-engine-status', '数学引擎已就绪'); $('nf-end').value = data.data_cutoff;
      const labels = data.labels || {};
      if (labels.scope_note) text('nf-scope-note', labels.scope_note);
      if (labels.powertrain_note) text('nf-energy-hint', labels.powertrain_note);
      if (labels.metric_definition) text('nf-metric-definition', labels.metric_definition);
      const banner = data.scenario_banner || {};
      const bannerEl = $('nf-scenario-banner');
      bannerEl.hidden = !banner.visible;
      if (banner.visible) {
        bannerEl.className = `nf-banner nf-banner-${banner.severity || 'notice'}`;
        bannerEl.dataset.statusLabel = banner.status_label || '';
        text('nf-banner-title', `${banner.status_label || '待补检'} · ${banner.title || ''}`);
        text('nf-banner-text', banner.message || '');
      }
      $('nf-event').innerHTML = data.events.map((item) => `<option value="${esc(item.event_id)}">${esc(item.review_status === 'unreviewed' ? `未评审 · ${item.label}` : item.label)}</option>`).join('');
      if (data.events[0]) $('nf-mult').value = data.events[0].mult_base;
      // 默认页先读落盘快照出结果；即时探索所需状态随后再加载，不阻塞首屏。
      mode('forecast');
      $('nf-run').disabled = false;
      await ensureProduction();
      try {
        const chronos = await request('/api/forecast-engine/chronos-status'); state.chronos = chronos;
        try { state.sarimax = await request('/api/forecast-engine/sarimax-status'); } catch (_) { state.sarimax = null; }
        $('nf-chronos-region').innerHTML = [chronos.region_all, ...chronos.provinces].map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join('');
        $('nf-chronos-energy').innerHTML = [...chronos.energies].reverse().map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join('');
        $('nf-chronos-cutoff').value = chronos.last_month; $('nf-chronos-cutoff').max = chronos.last_month;
      } catch (error) { setState('历史数据不可用', error.message, true); }
      try { renderCapability(await request('/api/forecast-engine/province-availability')); }
      catch (error) { text('nf-capability-meta', '口径数据暂不可用：' + error.message); }
      renderMultiHorizon();
      await restoreRuns(); refreshCompareHint();
      loaded = true;
    } catch (error) { root.textContent = error.message + ' 请刷新页面重试。'; }
    finally { loading = false; }
  }
  document.addEventListener('view:enter', (event) => { if (event.detail.view === 'forecast-engine') load(); });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { if (location.hash === '#forecast-engine') load(); });
  else if (location.hash === '#forecast-engine') load();
}());
