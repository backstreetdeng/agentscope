/* 竞品对标工作台（MKT-003）：片段注入 + NDJSON 流式过程展示 + 报告渲染 */
(function () {
  'use strict';

  var MOUNT_ID = 'benchmark-mount';
  var loaded = false;
  var loading = false;
  var running = false;
  var timer = null;
  var startedAt = 0;
  var toolRows = {};

  function $(id) { return document.getElementById(id); }

  function setStatus(message, kind) {
    var el = $('bm-status');
    if (!el) return;
    el.textContent = message;
    el.className = 'bm-status' + (kind ? ' is-' + kind : '');
  }

  function setProgress(text, meta, kind) {
    var bar = document.querySelector('.bm-progress');
    if (bar) bar.className = 'bm-progress' + (kind ? ' is-' + kind : '');
    if ($('bm-progress-text')) $('bm-progress-text').textContent = text;
    if (meta !== undefined && $('bm-progress-meta')) $('bm-progress-meta').textContent = meta;
  }

  function elapsedText() {
    var seconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
    return '已用时 ' + Math.floor(seconds / 60) + ' 分 ' + (seconds % 60) + ' 秒';
  }

  function startTimer() {
    startedAt = Date.now();
    if (timer) clearInterval(timer);
    timer = setInterval(function () {
      if ($('bm-progress-meta')) $('bm-progress-meta').textContent = elapsedText();
    }, 1000);
  }

  function stopTimer() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  /* ---------------- 三源接线状态 ---------------- */
  var SOURCE_LABELS = { reputation: '口碑', interview: '访谈', survey: '问卷' };

  function renderDataSources(status) {
    var box = $('bm-sources');
    if (!box) return;
    var state = status || {};
    box.innerHTML = Object.keys(SOURCE_LABELS).map(function (key) {
      var wired = state[key] === 'wired';
      return '<span class="bm-source ' + (wired ? 'is-wired' : 'is-missing') + '">' +
        escapeHtml(SOURCE_LABELS[key]) + '：' + (wired ? '已接入' : 'not_connected') + '</span>';
    }).join('');
    box.hidden = false;
  }

  /* ---------------- 任务清单 ---------------- */
  var PLAN_ICON = {
    completed: '✓', running: '◐', failed: '✕', blocked: '⊘', pending: '○'
  };

  function renderPlan(plan) {
    var box = $('bm-plan');
    if (!box) return;
    var list = Array.isArray(plan) ? plan : [];
    if (!list.length) {
      box.innerHTML = '<div class="bm-empty">尚未建立任务清单</div>';
      $('bm-plan-count').textContent = '';
      return;
    }
    var done = list.filter(function (t) { return t.status === 'completed'; }).length;
    $('bm-plan-count').textContent = done + ' / ' + list.length;
    box.innerHTML = list.map(function (task) {
      var status = task.status || 'pending';
      var summary = task.summary ? '<span class="bm-plan__summary">' + escapeHtml(task.summary) + '</span>' : '';
      return '<li class="is-' + escapeHtml(status) + '">' +
        '<span class="bm-plan__icon">' + (PLAN_ICON[status] || '○') + '</span>' +
        '<span>' + escapeHtml(task.title || task.id) + summary + '</span>' +
        '</li>';
    }).join('');
  }

  /* ---------------- 工具流水 ---------------- */
  function toolStatusClass(state) {
    var value = String(state || '').toLowerCase();
    if (value === 'success' || value === 'completed' || value === 'ok') return 'is-success';
    if (value === 'error' || value === 'failed') return 'is-error';
    if (value === 'running' || value === 'start') return 'is-running';
    return 'is-warning';
  }

  function ensureToolRow(id, name) {
    var box = $('bm-tools');
    if (!box) return null;
    if (!toolRows[id]) {
      var row = document.createElement('div');
      row.className = 'bm-tool';
      row.innerHTML = '<span class="bm-tool__status is-running">…</span>' +
        '<span class="bm-tool__name">' + escapeHtml(name) + '</span>' +
        '<span class="bm-tool__note"></span>';
      box.appendChild(row);
      toolRows[id] = row;
    }
    return toolRows[id];
  }

  function updateToolRow(id, name, state) {
    var row = ensureToolRow(id, name);
    if (!row) return;
    var status = row.querySelector('.bm-tool__status');
    if (status) {
      status.className = 'bm-tool__status ' + toolStatusClass(state);
      status.textContent = String(state || '').toLowerCase() === 'error' ? '✕' : '✓';
    }
    var count = $('bm-tools').children.length;
    $('bm-tool-count').textContent = count + ' 次调用';
  }

  function appendToolNote(id, name, note) {
    var row = ensureToolRow(id, name);
    if (!row) return;
    var cell = row.querySelector('.bm-tool__note');
    if (cell) cell.textContent = String(note || '').slice(0, 120);
  }

  /* ---------------- 轻量 Markdown 渲染 ---------------- */
  function inline(text) {
    return escapeHtml(text)
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>');
  }

  function splitCells(line) {
    return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(function (c) {
      return c.trim();
    });
  }

  function renderMarkdown(source) {
    var lines = String(source || '').split('\n');
    var html = [];
    var index = 0;
    var inCode = false;
    var codeBuffer = [];
    var listType = '';
    var listBuffer = [];

    function flushList() {
      if (!listBuffer.length) return;
      html.push('<' + listType + '>' + listBuffer.join('') + '</' + listType + '>');
      listBuffer = [];
      listType = '';
    }

    while (index < lines.length) {
      var raw = lines[index];
      var line = raw.trim();

      if (/^```/.test(line)) {
        if (inCode) {
          html.push('<pre>' + escapeHtml(codeBuffer.join('\n')) + '</pre>');
          codeBuffer = [];
          inCode = false;
        } else {
          flushList();
          inCode = true;
        }
        index += 1;
        continue;
      }
      if (inCode) { codeBuffer.push(raw); index += 1; continue; }

      if (!line) { flushList(); index += 1; continue; }

      // 表格
      if (/^\|.*\|$/.test(line) && index + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[index + 1].trim())) {
        flushList();
        var head = splitCells(line).map(function (c) { return '<th>' + inline(c) + '</th>'; }).join('');
        var rows = [];
        index += 2;
        while (index < lines.length && /^\|.*\|$/.test(lines[index].trim())) {
          var cells = splitCells(lines[index]).map(function (c) { return '<td>' + inline(c) + '</td>'; }).join('');
          rows.push('<tr>' + cells + '</tr>');
          index += 1;
        }
        html.push('<div class="bm-table-wrap"><table><thead><tr>' + head + '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>');
        continue;
      }

      var heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        flushList();
        var level = heading[1].length;
        html.push('<h' + level + '>' + inline(heading[2]) + '</h' + level + '>');
        index += 1;
        continue;
      }

      if (/^([-*_])\1{2,}$/.test(line)) { flushList(); html.push('<hr>'); index += 1; continue; }

      if (/^>\s?/.test(line)) {
        flushList();
        html.push('<blockquote>' + inline(line.replace(/^>\s?/, '')) + '</blockquote>');
        index += 1;
        continue;
      }

      var ordered = line.match(/^(\d+)[.、]\s+(.*)$/);
      var bullet = line.match(/^[-*+]\s+(.*)$/);
      if (ordered || bullet) {
        var wanted = ordered ? 'ol' : 'ul';
        if (listType && listType !== wanted) flushList();
        listType = wanted;
        listBuffer.push('<li>' + inline(ordered ? ordered[2] : bullet[1]) + '</li>');
        index += 1;
        continue;
      }

      flushList();
      html.push('<p>' + inline(line) + '</p>');
      index += 1;
    }

    flushList();
    if (inCode && codeBuffer.length) html.push('<pre>' + escapeHtml(codeBuffer.join('\n')) + '</pre>');
    return html.join('');
  }

  /* ---------------- 报告与审计 ---------------- */
  function renderCheck(check) {
    var box = $('bm-check');
    if (!box) return;
    if (!check) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    var conclusions = check.conclusions || { checked: 0, passed: 0, items: [] };
    var failures = (check.matrix_failures || []).slice();
    var sections = check.sections;
    if (sections && sections.missing && sections.missing.length) {
      failures.push('缺少章节：' + sections.missing.join('、'));
    }
    if (sections && sections.empty && sections.empty.length) {
      failures.push('章节为空：' + sections.empty.join('、'));
    }
    var failedItems = (conclusions.items || []).filter(function (item) { return !item.passed; });
    var head = check.passed
      ? '自动校验通过：结论 ' + conclusions.passed + '/' + conclusions.checked + ' 条，七段结构齐全'
      : '自动校验未通过：结论 ' + conclusions.passed + '/' + conclusions.checked + ' 条通过' +
        (sections && !sections.passed ? '，结构不合格' : '');
    var parts = ['<div class="bm-check__head ' + (check.passed ? 'is-pass' : 'is-fail') + '">' + escapeHtml(head) + '</div>'];
    if (failures.length) {
      parts.push('<ul class="bm-check__list">' + failures.map(function (item) {
        return '<li class="is-fail">' + escapeHtml(item) + '</li>';
      }).join('') + '</ul>');
    }
    if (failedItems.length) {
      parts.push('<ul class="bm-check__list">' + failedItems.map(function (item) {
        return '<li class="is-fail">#' + item.index + ' ' + escapeHtml(item.text) +
          '<span class="bm-check__issue">' + escapeHtml((item.issues || []).join('；')) + '</span></li>';
      }).join('') + '</ul>');
    }
    box.innerHTML = parts.join('');
    box.hidden = false;
  }

  function renderReport(answer, meta) {
    var body = $('bm-report-body');
    if (!body) return;
    var text = String(answer || '').trim();
    if (!text) {
      body.innerHTML = '<div class="bm-empty">本轮未返回可展示的报告正文，请查看下方工具审计。</div>';
    } else {
      body.innerHTML = renderMarkdown(text);
    }
    var metaBox = $('bm-report-meta');
    if (metaBox) {
      var parts = [];
      if (meta.runId) parts.push('run_id ' + meta.runId);
      if (meta.elapsed) parts.push(meta.elapsed);
      if (meta.validationStatus) parts.push('验收 ' + meta.validationStatus);
      metaBox.textContent = parts.join(' · ');
    }
    $('bm-report').hidden = false;
    renderCheck(meta.reportCheck);
  }

  function renderAudit(events) {
    var box = $('bm-audit-body');
    if (!box) return;
    var list = Array.isArray(events) ? events : [];
    if (!list.length) {
      box.innerHTML = '<div class="bm-empty">无工具调用记录</div>';
      return;
    }
    box.innerHTML = list.map(function (ev) {
      var cls = String(ev.status || '') === 'success' ? 'is-success'
        : String(ev.status || '') === 'error' ? 'is-error' : 'is-warning';
      return '<div class="bm-tool">' +
        '<span class="bm-tool__status ' + cls + '">' + escapeHtml(ev.status || '') + '</span>' +
        '<span class="bm-tool__name">' + escapeHtml(ev.name || '') + '</span>' +
        '<span class="bm-tool__note">' + escapeHtml(String(ev.detail || '').slice(0, 200)) + '</span>' +
        '</div>';
    }).join('');
    $('bm-audit').hidden = false;
  }

  /* ---------------- 历史记录 ---------------- */
  var historyLoading = false;
  var activeHistoryId = '';

  function formatHistoryTime(value) {
    if (!value) return '—';
    var date = new Date(value);
    if (isNaN(date.getTime())) return String(value);
    try {
      return new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hour12: false
      }).format(date).replace(/\//g, '-');
    } catch (e) {
      return String(value);
    }
  }

  function renderHistory(items) {
    var section = $('bm-history');
    var list = $('bm-history-list');
    if (!section || !list) return;
    var rows = Array.isArray(items) ? items : [];
    historyItemsCache = rows;
    section.hidden = false;
    if ($('bm-history-count')) {
      $('bm-history-count').textContent = rows.length ? rows.length + ' 条已完成' : '';
    }
    if (!rows.length) {
      list.innerHTML = '<div class="bm-empty">暂无已完成的竞品对标记录。</div>';
      return;
    }
    list.innerHTML = rows.map(function (item) {
      var check = item.report_check || {};
      var checkClass = check.passed ? 'is-pass' : 'is-fail';
      var checkText = check.passed
        ? '七段/So What 通过'
        : '校验未通过';
      return '<button type="button" class="bm-history__item' +
        (item.id === activeHistoryId ? ' is-active' : '') +
        '" data-history-id="' + escapeHtml(item.id) + '">' +
        '<span class="bm-history__target">' + escapeHtml(item.target || '未识别车型') + '</span>' +
        '<span class="bm-history__competitors">竞品：' +
          escapeHtml((item.competitors || []).join('、') || '—') + '</span>' +
        '<span class="bm-history__time">' + escapeHtml(formatHistoryTime(item.completed_at)) + '</span>' +
        '<span class="bm-history__check ' + checkClass + '">' + escapeHtml(checkText) +
          ' · 结论 ' + Number(check.conclusions_passed || 0) + '/' + Number(check.conclusions_checked || 0) +
        '</span>' +
        '</button>';
    }).join('');
  }

  async function loadHistory() {
    if (historyLoading) return;
    var section = $('bm-history');
    if (!section) return;
    historyLoading = true;
    try {
      var response = await fetch('/api/benchmark/history', { cache: 'no-store' });
      var data = await response.json();
      if (!response.ok) throw new Error(data.error || '历史记录读取失败');
      renderHistory(data.items || []);
    } catch (error) {
      section.hidden = false;
      if ($('bm-history-list')) {
        $('bm-history-list').innerHTML = '<div class="bm-empty">历史记录读取失败：' +
          escapeHtml(error && error.message ? error.message : error) + '</div>';
      }
    } finally {
      historyLoading = false;
    }
  }

  function renderMatrixTable(matrix) {
    if (!matrix || !Array.isArray(matrix.models) || !Array.isArray(matrix.dimensions)) {
      return '<div class="bm-empty">本轮未产出可展示的对标矩阵。</div>';
    }
    var dimensions = matrix.dimensions.map(function (item) { return String(item.name || ''); });
    var cells = {};
    (matrix.cells || []).forEach(function (cell) {
      cells[cell.model + '|' + cell.dimension] = cell;
    });
    var head = '<thead><tr><th>车型</th>' + dimensions.map(function (name) {
      return '<th>' + escapeHtml(name) + '</th>';
    }).join('') + '</tr></thead>';
    var body = matrix.models.map(function (model) {
      var name = String(model.name || '');
      var tds = dimensions.map(function (dimension) {
        var cell = cells[name + '|' + dimension];
        var value = cell && cell.value != null && cell.value !== ''
          ? String(cell.value) + (cell.unit ? ' ' + cell.unit : '')
          : '—';
        return '<td>' + escapeHtml(value) + '</td>';
      }).join('');
      return '<tr' + (model.is_target ? ' class="is-target"' : '') + '>' +
        '<td>' + escapeHtml(name + (model.is_target ? '（目标）' : '')) + '</td>' + tds + '</tr>';
    }).join('');
    return '<table>' + head + '<tbody>' + body + '</tbody></table>';
  }

  async function openHistory(historyId) {
    var detail = $('bm-history-detail');
    if (!detail) return;
    activeHistoryId = historyId;
    detail.hidden = false;
    if ($('bm-history-report-body')) {
      $('bm-history-report-body').innerHTML = '<div class="bm-empty">正在读取已有产出…</div>';
    }
    try {
      var response = await fetch('/api/benchmark/history/' + encodeURIComponent(historyId), { cache: 'no-store' });
      var data = await response.json();
      if (!response.ok) throw new Error(data.error || '历史详情读取失败');
      var summary = data.summary || {};
      var check = summary.report_check || {};
      if ($('bm-history-detail-title')) {
        $('bm-history-detail-title').textContent = (summary.target || '竞品对标') + ' · 七段报告与矩阵';
      }
      if ($('bm-history-detail-meta')) {
        var meta = [];
        meta.push('竞品：' + ((summary.competitors || []).join('、') || '—'));
        meta.push('完成时间：' + formatHistoryTime(summary.completed_at));
        meta.push('校验：' + (check.passed ? '通过' : '未通过') +
          '（七段 ' + (check.sections_passed ? '齐全' : '缺失') +
          '；So What ' + Number(check.conclusions_passed || 0) + '/' + Number(check.conclusions_checked || 0) + '）');
        $('bm-history-detail-meta').textContent = meta.join(' · ');
      }
      if ($('bm-history-files')) {
        var files = [];
        if (summary.report_url) {
          files.push('<a href="' + escapeHtml(summary.report_url) + '" target="_blank" rel="noopener">报告 Markdown</a>');
        }
        if (summary.matrix_url) {
          files.push('<a href="' + escapeHtml(summary.matrix_url) + '" target="_blank" rel="noopener">对标矩阵 JSON</a>');
        }
        $('bm-history-files').innerHTML = files.join('');
      }
      if ($('bm-history-report-body')) {
        $('bm-history-report-body').innerHTML = data.report
          ? renderMarkdown(data.report)
          : '<div class="bm-empty">该记录没有保存报告正文。</div>';
      }
      if ($('bm-history-matrix')) {
        $('bm-history-matrix').innerHTML = renderMatrixTable(data.matrix);
      }
      detail.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      renderHistory(historyItemsCache);
    } catch (error) {
      if ($('bm-history-report-body')) {
        $('bm-history-report-body').innerHTML = '<div class="bm-empty">历史详情读取失败：' +
          escapeHtml(error && error.message ? error.message : error) + '</div>';
      }
    }
  }

  var historyItemsCache = [];

  /* ---------------- 运行 ---------------- */
  function resetRunUi() {
    toolRows = {};
    var tools = $('bm-tools');
    if (tools) tools.innerHTML = '';
    var plan = $('bm-plan');
    if (plan) plan.innerHTML = '<div class="bm-empty">等待模型建立任务清单…</div>';
    var think = $('bm-think-body');
    if (think) think.textContent = '';
    $('bm-plan-count').textContent = '';
    $('bm-tool-count').textContent = '';
    $('bm-report').hidden = true;
    $('bm-audit').hidden = true;
    var check = $('bm-check');
    if (check) { check.hidden = true; check.innerHTML = ''; }
    var sources = $('bm-sources');
    if (sources) { sources.hidden = true; sources.innerHTML = ''; }
    $('bm-workbench').hidden = false;
  }

  function handleEvent(payload) {
    var type = payload && payload.type;
    if (type === 'start') {
      setProgress('已启动', elapsedText());
      renderDataSources(payload.data_sources);
      var plugins = payload.plugins || {};
      var pluginNote = 'skill=' + (payload.skill || '');
      if (plugins.total !== undefined) {
        pluginNote += '；数据插件 ' + (plugins.ready || 0) + '/' + plugins.total + ' 就绪';
      }
      appendToolNote('_start', 'skill_runtime_activate', pluginNote);
      updateToolRow('_start', 'skill_runtime_activate', 'success');
      return;
    }
    if (type === 'round') {
      setProgress('第 ' + payload.round + ' 轮取证', elapsedText());
      return;
    }
    if (type === 'task_update') {
      renderPlan(payload.plan);
      var runningTask = (payload.plan || []).filter(function (t) { return t.status === 'running'; })[0];
      if (runningTask) setProgress('正在执行：' + (runningTask.title || runningTask.id), elapsedText());
      return;
    }
    if (type === 'reasoning_delta') {
      var think = $('bm-think-body');
      if (think) think.textContent += payload.text || '';
      return;
    }
    if (type === 'tool_start') {
      updateToolRow(payload.id || payload.name, payload.name, 'running');
      setProgress('调用 ' + payload.name, elapsedText());
      return;
    }
    if (type === 'tool_result') {
      updateToolRow(payload.id || payload.name, payload.name, payload.state);
      return;
    }
    if (type === 'final') {
      var validation = payload.validation || {};
      setProgress('已完成', elapsedText(), 'done');
      renderPlan(payload.plan || []);
      renderReport(payload.answer, {
        runId: payload.run_id,
        elapsed: elapsedText(),
        validationStatus: validation.status || '',
        reportCheck: payload.report_check || null
      });
      renderAudit(payload.tool_events || []);
      setStatus('完成。报告与工具审计已生成。', 'ok');
      loadHistory();
      return;
    }
    if (type === 'error') {
      setProgress('执行中断', elapsedText(), 'error');
      setStatus('出错：' + (payload.message || '未知错误'), 'error');
      return;
    }
  }

  async function consumeStream(response) {
    var reader = response.body.getReader();
    var decoder = new TextDecoder('utf-8');
    var buffer = '';
    while (true) {
      var chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      var lines = buffer.split('\n');
      buffer = lines.pop();
      for (var i = 0; i < lines.length; i += 1) {
        var line = lines[i].trim();
        if (!line) continue;
        try { handleEvent(JSON.parse(line)); } catch (e) { /* 忽略非 JSON 行 */ }
      }
    }
    if (buffer.trim()) {
      try { handleEvent(JSON.parse(buffer)); } catch (e) { /* 忽略 */ }
    }
  }

  async function run(event) {
    if (event) event.preventDefault();
    if (running) return;
    var target = $('bm-target');
    var question = target ? target.value.trim() : '';
    if (!question) { setStatus('请输入分析问题。', 'error'); return; }

    running = true;
    var button = $('bm-run');
    if (button) button.disabled = true;
    setStatus('已提交，正在建立任务并取证…', 'running');
    resetRunUi();
    startTimer();

    try {
      var response = await fetch('/api/benchmark/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: question })
      });
      if (!response.ok) {
        var detail = '';
        try { var data = await response.json(); detail = data && data.error ? data.error : ''; } catch (e) { /* 忽略 */ }
        throw new Error(detail || ('请求失败 HTTP ' + response.status));
      }
      await consumeStream(response);
    } catch (error) {
      setProgress('执行中断', elapsedText(), 'error');
      setStatus('出错：' + (error && error.message ? error.message : error), 'error');
    } finally {
      stopTimer();
      running = false;
      if (button) button.disabled = false;
    }
  }

  /* ---------------- 片段加载 ---------------- */
  async function load() {
    if (loaded || loading) return;
    loading = true;
    var root = $(MOUNT_ID);
    if (!root) { loading = false; return; }
    try {
      var response = await fetch('/benchmark-view');
      if (!response.ok) throw new Error('竞品对标工作区加载失败。');
      root.innerHTML = await response.text();
      var form = $('bm-form');
      if (form) form.addEventListener('submit', run);
      var historyList = $('bm-history-list');
      if (historyList) {
        historyList.addEventListener('click', function (event) {
          var item = event.target.closest('[data-history-id]');
          if (item) openHistory(item.dataset.historyId);
        });
      }
      var refresh = $('bm-history-refresh');
      if (refresh) refresh.addEventListener('click', loadHistory);
      var close = $('bm-history-close');
      if (close) {
        close.addEventListener('click', function () {
          activeHistoryId = '';
          var detail = $('bm-history-detail');
          if (detail) detail.hidden = true;
          renderHistory(historyItemsCache);
        });
      }
      loadHistory();
      loaded = true;
    } catch (error) {
      root.textContent = (error && error.message ? error.message : String(error)) + ' 请刷新页面重试。';
    } finally {
      loading = false;
    }
  }

  document.addEventListener('view:enter', function (event) {
    if (event.detail && event.detail.view === 'benchmark') load();
  });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { if (location.hash === '#benchmark') load(); });
  } else if (location.hash === '#benchmark') {
    load();
  }
}());
