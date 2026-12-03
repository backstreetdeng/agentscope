/* 竞品对标工作台（MKT-003）：单窗口发起 + 实时执行过程 + 结果回项目 */
(function () {
  'use strict';

  var MOUNT_ID = 'benchmark-mount';
  var SNAPSHOT_KEY = 'bm-run-snapshots-v1';
  var SNAPSHOT_LIMIT = 8;
  var RECENT_LIMIT = 5;

  var loaded = false;
  var loading = false;
  var running = false;
  var timer = null;
  var startedAt = 0;
  var finalReceived = false;
  var failureShown = false;

  var lastQuestion = '';
  var lastRunId = '';
  var lastHistoryId = '';
  var lastProject = null;
  var lastTarget = '';
  var lastCompetitors = [];
  var lastToolEvents = [];
  var lastPassed = true;

  var recentItems = [];
  var projectUrls = {};
  var recentEntries = [];
  var snapshots = [];

  // 实时过程：按回执/调用 ID 增量维护，不整块重渲染。
  var logEls = {};
  var logOrder = [];
  var logWave = 0;
  var logActive = 0;
  var logSeq = 0;
  var modelRound = 0;

  var lastPlan = [];
  var vehicleNames = [];

  var IDLE_HINT = '未启用的数据源会在报告「数据边界」中注明；缺失写 na / insufficient。';
  var RUNNING_HINT = '执行过程实时追加；失败项与 0 命中不折叠，跑完后仍保留在本页。';
  var DONE_HINT = '报告与对标矩阵已归档到项目；上方过程保留，可在历史记录里回看本轮。';
  var BLOCKED_HINT = '诊断保留在本页，0 命中不折叠。';
  var FAILED_HINT = '失败节点与 0 命中保留在本页，不折叠。';

  var DOMAIN_LABELS = {
    miit: '款型配置', reputation: '口碑', policy: '政策',
    knowledge: '知识库', sales: '销量', internet: '联网', react: '综合分析'
  };

  function domainLabel(value) {
    if (!value) return '';
    return DOMAIN_LABELS[String(value)] || String(value);
  }

  var BOARD_LABELS = {
    identify: '车型识别', price: '价格与版本', size: '尺寸与空间',
    powertrain: '三电与续航', adas: '智驾硬件', chassis: '底盘与制动',
    cockpit: '智能座舱', governance: '交付治理'
  };

  function boardLabel(value) {
    if (!value) return '';
    return BOARD_LABELS[String(value)] || String(value);
  }

  function humanizeEvidence(value) {
    return String(value || '')
      .replace(/款型与\s*car_id/g, '款型匹配')
      .replace(/\bcar_id\b/g, '车型 ID');
  }

  function cleanProgress(message) {
    var text = String(message || '');
    var match = text.match(/^对标DAG\s*\S+：\s*([^/]+)\s*\/\s*(.+)$/);
    if (match) {
      var source = domainLabel(match[1].trim());
      var question = humanizeEvidence(match[2]).replace(/\s+/g, ' ').trim();
      return source ? source + ' · ' + question : question;
    }
    return humanizeEvidence(text.replace(/^DAG 取证开始：/, '').replace(/…$/, ''));
  }

  function $(id) { return document.getElementById(id); }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function trimText(value, limit) {
    var text = String(value == null ? '' : value).replace(/\s+/g, ' ').trim();
    return text.length > limit ? text.slice(0, limit) + '…' : text;
  }

  /* ---------------- 状态文案 ---------------- */
  function elapsedShort() {
    var seconds = Math.max(0, Math.round((Date.now() - startedAt) / 1000));
    return Math.floor(seconds / 60) + ' 分 ' + (seconds % 60) + ' 秒';
  }

  function startTimer() {
    startedAt = Date.now();
    if (timer) clearInterval(timer);
    function tick() {
      var el = $('bm-runstatus-time');
      if (el) el.textContent = elapsedShort();
    }
    tick();
    timer = setInterval(tick, 1000);
  }

  function stopTimer() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function setChip(text) {
    var el = $('bm-run-chip');
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }

  function setHint(text, isError) {
    var el = $('bm-hint');
    if (!el) return;
    el.textContent = text;
    el.className = 'bm-hint' + (isError ? ' is-error' : '');
  }

  function setMeta(parts) {
    var el = $('bm-state-meta');
    if (!el) return;
    el.innerHTML = (parts || []).filter(Boolean).map(function (part) {
      return escapeHtml(part);
    }).join('<span class="sep">·</span>');
  }

  function setRunStatus(kind, title, iconHtml) {
    var box = $('bm-runstatus');
    if (!box) return;
    box.className = 'bm-runstatus' + (kind ? ' is-' + kind : '');
    var icon = $('bm-runstatus-icon');
    if (icon) icon.innerHTML = iconHtml || '';
    var titleEl = $('bm-runstatus-title');
    if (titleEl) titleEl.textContent = title || '';
  }

  function setLive(text, receiptId) {
    var box = $('bm-live');
    if (!box) return;
    if (!text) { box.hidden = true; return; }
    box.hidden = false;
    var textEl = $('bm-live-text');
    if (textEl) textEl.textContent = text;
    var idEl = $('bm-live-id');
    if (idEl) idEl.textContent = receiptId || '';
  }

  function spinnerIcon() { return '<span class="bm-spinner"></span>'; }

  function checkIcon() {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
  }

  function arrowIcon() {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">' +
      '<path d="M5 12h14M13 6l6 6-6 6"/></svg>';
  }

  function recentChip() {
    return recentItems.length ? '已归档 ' + recentItems.length + ' 次' : '';
  }

  /* ---------------- 实时执行过程 ---------------- */
  function normDagStatus(status, hits) {
    var value = String(status || '').toLowerCase();
    if (value === 'completed' || value === 'done' || value === 'hit' || value === 'success') {
      return hits === 0 ? 'empty' : 'done';
    }
    if (value === 'empty' || value === 'zero') return 'empty';
    if (value === 'failed' || value === 'error' || value === 'unavailable') return 'failed';
    if (value === 'running' || value === 'start') return 'running';
    if (value === 'pending') return 'pending';
    if (value === 'skipped' || value === 'skip') return 'skipped';
    return 'done';
  }

  function normToolStatus(state) {
    var value = String(state || '').toLowerCase();
    if (value === 'error' || value === 'failed') return 'failed';
    if (value === 'running' || value === 'start') return 'running';
    if (value === 'pending') return 'pending';
    if (value === 'skipped') return 'skipped';
    return 'done';
  }

  function parseRound(question) {
    var match = String(question || '').match(/第\s*(\d+)\s*轮/);
    return match ? Number(match[1]) : null;
  }

  // 从题面里粗提车型名，只用于给每一行标注「针对哪辆车」；匹配不到就留空，不臆造。
  function parseVehicleNames(question) {
    var generic = /重点|价格|权益|动力|续航|能耗|快充|配置|版本|落地|差异|对标|对比|分析|车型|竞品|纯电|插混|实测/;
    var names = [];
    String(question || '').split(/[对与和及、，,；;：:/|]/).forEach(function (token) {
      var name = token.trim().replace(/^[\s「"']+|[\s」"']+$/g, '');
      if (!name || name.length > 18) return;
      if (generic.test(name)) return;
      if (!/\d/.test(name) && !/\s/.test(name)) return;
      if (names.indexOf(name) < 0) names.push(name);
    });
    return names;
  }

  function matchVehicle(text) {
    var value = String(text || '');
    if (!value) return '';
    var pool = vehicleNames.concat([lastTarget]).concat(lastCompetitors).filter(Boolean);
    for (var i = 0; i < pool.length; i += 1) {
      if (value.indexOf(pool[i]) >= 0) return pool[i];
    }
    return '';
  }

  function elapsedText(ms) {
    if (ms == null || ms === '' || isNaN(Number(ms))) return '—';
    var value = Number(ms);
    if (value < 1000) return value + 'ms';
    return (value / 1000).toFixed(value < 10000 ? 1 : 0) + 's';
  }

  function displayRound(row) {
    if (row.explicitRound != null) return row.explicitRound;
    return row.wave || null;
  }

  function statusText(row) {
    if (row.status === 'running') return '执行中…';
    if (row.status === 'pending') return '待执行';
    if (row.status === 'skipped') return '跳过';
    if (row.status === 'notice') return '降级提示';
    if (row.status === 'failed') return '失败';
    if (row.status === 'empty') return '0 命中';
    if (row.hits === 0) return '0 命中';
    if (row.hits == null) return '完成';
    return '命中 ' + row.hits;
  }

  function pillClass(row) {
    if (row.status === 'running') return 'is-running';
    if (row.status === 'failed') return 'is-fail';
    if (row.status === 'notice') return 'is-zero';
    if (row.status === 'empty' || row.hits === 0) return 'is-zero';
    if (row.hits != null && row.hits > 0) return 'is-ok';
    return '';
  }

  function renderRow(el, row) {
    el.className = 'bm-log__row is-' + row.status + (row.kind === 'tool' ? ' bm-log__row--tool' : '');
    var parts = [];
    parts.push('<span class="bm-log__dot" aria-hidden="true"></span>');
    parts.push('<div class="bm-log__body">');
    parts.push('<div class="bm-log__line">');
    parts.push('<span class="bm-log__tool">' + escapeHtml(row.tool || '工具调用') + '</span>');
    var board = row.board || row.domain;
    if (board) parts.push('<span class="bm-log__tag">' + escapeHtml(board) + '</span>');
    var round = displayRound(row);
    if (round && row.kind !== 'notice') parts.push('<span class="bm-log__tag bm-log__tag--round">第 ' + escapeHtml(round) + ' 轮</span>');
    if (row.object) parts.push('<span class="bm-log__tag bm-log__tag--obj">' + escapeHtml(row.object) + '</span>');
    if (row.level) {
      parts.push('<span class="bm-log__tag bm-log__tag--level">L' + escapeHtml(row.level) +
        (row.reader ? ' · ' + escapeHtml(row.reader) : '') + '</span>');
    }
    parts.push('<span class="bm-log__spacer"></span>');
    parts.push('<span class="bm-log__pill ' + pillClass(row) + '">' + escapeHtml(statusText(row)) + '</span>');
    parts.push('<span class="bm-log__ms">' + escapeHtml(elapsedText(row.elapsed_ms)) + '</span>');
    parts.push('</div>');
    if (row.question) {
      parts.push('<div class="bm-log__q">' + escapeHtml(trimText(row.question, 150)) + '</div>');
    }
    if (row.error) {
      var label = row.status === 'failed' ? '失败原因：' : '切源说明：';
      parts.push('<div class="bm-log__reason">' + label + escapeHtml(trimText(row.error, 220)) + '</div>');
    }
    if (row.receiptId || row.fallbackOf) {
      var meta = row.receiptId ? '回执 ' + escapeHtml(row.receiptId) : '';
      if (row.fallbackOf) meta += (meta ? ' · ' : '') + '兜底自 ' + escapeHtml(row.fallbackOf);
      parts.push('<div class="bm-log__meta">' + meta + '</div>');
    }
    parts.push('</div>');
    el.innerHTML = parts.join('');
  }

  function updateLogCount() {
    var countEl = $('bm-process-count');
    var total = logOrder.length;
    var issues = 0;
    logOrder.forEach(function (key) {
      var row = logEls[key] && logEls[key]._bmRow;
      if (row && (row.status === 'failed' || row.status === 'empty' || row.hits === 0)) issues += 1;
    });
    if (countEl) {
      countEl.textContent = total
        ? '共 ' + total + ' 条' + (issues ? ' · 失败/0 命中 ' + issues + ' 条' : '')
        : '';
    }
    var empty = $('bm-log-empty');
    if (empty) empty.hidden = total > 0;
  }

  function autoScrollLog() {
    var box = $('bm-log');
    if (!box || box._bmPinned === false) return;
    box.scrollTop = box.scrollHeight;
  }

  function appendLogEl(el) {
    var box = $('bm-log');
    if (!box) return;
    box.appendChild(el);
    autoScrollLog();
  }

  function upsertLogRow(key, kind, fields, depthFallback) {
    var el = logEls[key];
    var isNew = !el;
    var row;
    if (isNew) {
      row = {
        key: key, kind: kind, status: 'pending', wave: 0, explicitRound: null,
        tool: '', board: '', domain: '', question: '', object: '',
        hits: null, zero: false, elapsed_ms: null, error: '', receiptId: '',
        level: '', reader: '', fallbackOf: '', phase: ''
      };
      el = document.createElement('div');
      el._bmRow = row;
      logEls[key] = el;
      logOrder.push(key);
    } else {
      row = el._bmRow;
    }

    var previous = row.status;
    if (fields.tool) row.tool = fields.tool;
    if (fields.toolFull) row.toolFull = fields.toolFull;
    if (fields.board) row.board = fields.board;
    if (fields.domain) row.domain = fields.domain;
    if (fields.phase) row.phase = fields.phase;
    if (fields.question) row.question = fields.question;
    if (fields.object) row.object = fields.object;
    if (fields.status) row.status = fields.status;
    if (fields.hits !== undefined) row.hits = fields.hits;
    if (fields.zero !== undefined) row.zero = fields.zero;
    if (fields.elapsed_ms !== undefined) row.elapsed_ms = fields.elapsed_ms;
    if (fields.error) row.error = fields.error;
    else if (row.status === 'done') row.error = '';
    if (fields.receiptId) row.receiptId = fields.receiptId;
    if (fields.level) row.level = fields.level;
    if (fields.reader) row.reader = fields.reader;
    if (fields.fallbackOf) row.fallbackOf = fields.fallbackOf;
    if (fields.explicitRound != null) row.explicitRound = fields.explicitRound;

    var now = row.status;
    var wasActive = previous === 'running' || previous === 'pending';
    var isActive = now === 'running' || now === 'pending';

    if (isNew) {
      if (isActive) {
        if (logActive === 0) logWave += 1;
        logActive += 1;
        row.wave = logWave;
      } else if (!logWave) {
        logWave = 1;
      }
      if (row.explicitRound == null && depthFallback) row.wave = depthFallback;
      if (!row.wave) row.wave = logWave;
    } else if (wasActive && !isActive) {
      logActive = Math.max(0, logActive - 1);
    } else if (!wasActive && isActive) {
      logActive += 1;
    }

    renderRow(el, row);
    if (isNew) appendLogEl(el);
    updateLogCount();
  }

  function upsertDagNode(payload, depthFallback) {
    var receiptId = payload.receipt_id || payload.id || '';
    var key = 'dag:' + (receiptId || ('auto-' + (++logSeq)));
    var status = normDagStatus(payload.status, payload.hits);
    upsertLogRow(key, 'dag', {
      tool: payload.tool || payload.tool_full || '工具调用',
      toolFull: payload.tool_full || '',
      board: boardLabel(payload.board) || '',
      domain: domainLabel(payload.domain) || '',
      phase: payload.phase || '',
      question: payload.question || '',
      object: payload.object || matchVehicle(payload.question || ''),
      status: status,
      hits: payload.hits === undefined ? null : payload.hits,
      zero: Boolean(payload.zero_hits || payload.hits === 0),
      elapsed_ms: payload.elapsed_ms === undefined ? null : payload.elapsed_ms,
      error: payload.error || payload.note || '',
      receiptId: receiptId,
      level: payload.fetch_level || '',
      reader: payload.reader_label || '',
      fallbackOf: payload.fallback_of || '',
      explicitRound: payload.round != null ? Number(payload.round) : parseRound(payload.question)
    }, depthFallback);
  }

  function upsertToolEvent(payload, state) {
    var id = payload.id || payload.name || ('auto-' + (++logSeq));
    var key = 'tool:' + id;
    var status = normToolStatus(state);
    upsertLogRow(key, 'tool', {
      tool: payload.name || '工具调用',
      board: '综合分析',
      status: status,
      hits: null,
      elapsed_ms: null,
      error: '',
      object: lastTarget || vehicleNames[0] || '',
      explicitRound: modelRound || null
    });
  }

  function computeDepths(ledger) {
    var byId = {};
    (ledger || []).forEach(function (row) {
      var id = row && (row.receipt_id || row.id);
      if (id) byId[id] = row;
    });
    var memo = {};
    function depth(id, seen) {
      if (memo[id] != null) return memo[id];
      if (seen[id]) return 1;
      seen[id] = true;
      var row = byId[id];
      var deps = (row && row.depends_on) || [];
      var value = 1;
      deps.forEach(function (dep) {
        value = Math.max(value, depth(dep, seen) + 1);
      });
      memo[id] = value;
      return value;
    }
    var result = {};
    Object.keys(byId).forEach(function (id) { result[id] = depth(id, {}); });
    return result;
  }

  function syncDag(dag) {
    var ledger = (dag && dag.ledger) || [];
    if (!ledger.length) return;
    var depths = computeDepths(ledger);
    ledger.forEach(function (row) {
      var id = row && (row.receipt_id || row.id);
      upsertDagNode(row, id ? depths[id] : 1);
    });
  }

  function syncChain(chain) {
    if (logOrder.length) return;
    var records = (chain && chain.records) || [];
    records.forEach(function (row, index) {
      var status = row.status === 'empty' ? 'empty'
        : row.status === 'error' ? 'failed'
        : row.status === 'skipped' ? 'skipped' : 'done';
      upsertLogRow('chain:' + (row.id || index), 'chain', {
        tool: row.tool || '检索',
        board: boardLabel(row.board) || '',
        domain: row.domain || '',
        question: row.query ? '查询词：' + row.query : '',
        object: lastTarget,
        status: status,
        hits: row.result_count === undefined ? null : row.result_count,
        elapsed_ms: null,
        error: row.error || '',
        receiptId: row.id || ''
      });
    });
  }

  function backfillObjects(target, competitors) {
    var names = vehicleNames.concat([target]).concat(competitors || []).filter(Boolean);
    if (!names.length) return;
    logOrder.forEach(function (key) {
      var row = logEls[key] && logEls[key]._bmRow;
      if (!row || row.object) return;
      var text = row.question || '';
      var found = '';
      for (var i = 0; i < names.length; i += 1) {
        if (text.indexOf(names[i]) >= 0) { found = names[i]; break; }
      }
      if (!found && row.kind === 'tool') found = target;
      if (found) {
        row.object = found;
        renderRow(logEls[key], row);
      }
    });
  }

  function clearLog() {
    logEls = {};
    logOrder = [];
    logWave = 0;
    logActive = 0;
    logSeq = 0;
    modelRound = 0;
    var box = $('bm-log');
    if (box) {
      box.innerHTML = '';
      box._bmPinned = true;
    }
    updateLogCount();
  }

  function setDiagnostics(text) {
    var box = $('bm-diagnostics');
    if (!box) return;
    box.textContent = text || '';
    box.hidden = !text;
  }

  /* ---------------- 历史记录 ---------------- */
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

  function loadSnapshots() {
    try {
      var raw = localStorage.getItem(SNAPSHOT_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      snapshots = Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      snapshots = [];
    }
  }

  function findSnapshot(runId) {
    if (!runId) return null;
    for (var i = 0; i < snapshots.length; i += 1) {
      if (snapshots[i] && snapshots[i].runId === runId) return snapshots[i];
    }
    return null;
  }

  function saveSnapshot() {
    if (!logOrder.length) return;
    var rows = logOrder.map(function (key) {
      var row = logEls[key] && logEls[key]._bmRow;
      return row ? JSON.parse(JSON.stringify(row)) : null;
    }).filter(Boolean);
    if (!rows.length) return;
    var snapshot = {
      runId: lastRunId || ('local-' + Date.now()),
      historyId: lastHistoryId || '',
      question: lastQuestion || '',
      target: lastTarget || '',
      competitors: lastCompetitors || [],
      finishedAt: new Date().toISOString(),
      passed: Boolean(lastPassed),
      rows: rows
    };
    snapshots = snapshots.filter(function (item) {
      return item && item.runId !== snapshot.runId;
    });
    snapshots.unshift(snapshot);
    snapshots = snapshots.slice(0, SNAPSHOT_LIMIT);
    try {
      localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(snapshots));
    } catch (e) { /* 本地快照写失败不影响主流程 */ }
  }

  function renderRecent() {
    var box = $('bm-recent');
    var list = $('bm-recent-list');
    if (!box || !list) return;
    var entries = [];
    var seen = {};
    recentItems.forEach(function (item) {
      if (!item) return;
      var runId = String(item.run_id || item.id || '');
      seen[runId] = true;
      entries.push({
        runId: runId,
        target: item.target || '未识别车型',
        time: formatHistoryTime(item.completed_at),
        passed: Boolean(item.report_check && item.report_check.passed),
        snapshot: findSnapshot(runId),
        url: projectUrls[runId] || ''
      });
    });
    snapshots.forEach(function (snap) {
      if (!snap || seen[String(snap.runId || '')]) return;
      entries.push({
        runId: String(snap.runId || ''),
        target: snap.target || '本次运行',
        time: formatHistoryTime(snap.finishedAt),
        passed: Boolean(snap.passed),
        snapshot: snap,
        url: projectUrls[String(snap.runId || '')] || ''
      });
    });
    entries = entries.slice(0, RECENT_LIMIT);
    recentEntries = entries;
    if (!entries.length) { box.hidden = true; list.innerHTML = ''; return; }
    list.innerHTML = entries.map(function (entry, index) {
      var hint = entry.snapshot ? '查看过程' : (entry.url ? '项目详情' : '');
      return '<button type="button" class="bm-recent__item" data-bm-recent-index="' + index + '">' +
        '<span class="bm-recent__dot' + (entry.passed ? '' : ' is-fail') + '"></span>' +
        '<span class="bm-recent__text">' + escapeHtml(entry.target + ' · ' + entry.time +
          ' · ' + (entry.passed ? '校验通过' : '校验未通过')) + '</span>' +
        (hint ? '<span class="bm-recent__hint">' + hint + '</span>' : '') +
        '</button>';
    }).join('');
    box.hidden = false;
  }

  async function loadRecent() {
    try {
      var results = await Promise.all([
        fetch('/api/benchmark/history', { cache: 'no-store' })
          .then(function (res) { return res.ok ? res.json() : { items: [] }; })
          .catch(function () { return { items: [] }; }),
        fetch('/api/projects', { cache: 'no-store' })
          .then(function (res) { return res.ok ? res.json() : { items: [] }; })
          .catch(function () { return { items: [] }; })
      ]);
      recentItems = (results[0] && results[0].items) || [];
      projectUrls = {};
      ((results[1] && results[1].items) || []).forEach(function (item) {
        if (item && item.run_id && item.detail_url) {
          projectUrls[String(item.run_id)] = item.detail_url;
        }
      });
      renderRecent();
      if (!running) setChip(recentChip());
    } catch (e) { /* 最近运行读取失败不阻断主流程 */ }
  }

  function openRecent(index) {
    var entry = recentEntries[index];
    if (!entry) return;
    if (entry.snapshot) {
      restoreSnapshot(entry.snapshot);
      return;
    }
    if (entry.url) window.location.href = entry.url;
    else goProjects();
  }

  function restoreSnapshot(snapshot) {
    running = false;
    stopTimer();
    clearLog();
    (snapshot.rows || []).forEach(function (row) {
      if (!row || !row.key) return;
      var el = document.createElement('div');
      el._bmRow = JSON.parse(JSON.stringify(row));
      logEls[row.key] = el;
      logOrder.push(row.key);
      renderRow(el, el._bmRow);
      var box = $('bm-log');
      if (box) box.appendChild(el);
    });
    updateLogCount();
    var box = $('bm-log');
    if (box) box._bmPinned = true;

    var state = $('bm-state');
    if (state) state.hidden = false;
    var templates = $('bm-templates-wrap');
    if (templates) templates.hidden = true;
    setMeta([
      snapshot.target || '历史运行',
      formatHistoryTime(snapshot.finishedAt),
      logOrder.length + ' 条过程'
    ]);
    setRunStatus(snapshot.passed ? 'done' : 'blocked',
      snapshot.passed ? '历史运行 · 校验通过' : '历史运行 · 校验未通过', snapshot.passed ? checkIcon() : '!');
    var time = $('bm-runstatus-time');
    if (time) time.textContent = '—';
    var progress = $('bm-progress');
    if (progress) progress.hidden = true;
    setLive('');
    setDiagnostics('');
    var actions = [];
    var historyId = snapshot.historyId || snapshot.runId;
    if (historyId && /^skill-/.test(String(historyId))) {
      actions.push('<a class="bm-btn bm-btn--text" href="/outputs/mkt001-benchmark/' +
        encodeURIComponent(historyId) + '/report.md" download>下载 Markdown</a>');
    }
    actions.push('<button type="button" class="bm-btn bm-btn--text" data-bm-projects>全部记录在项目</button>');
    var actionsBox = $('bm-state-actions');
    if (actionsBox) actionsBox.innerHTML = actions.join('');

    var input = $('bm-target');
    if (input && snapshot.question) input.value = snapshot.question;
    lastQuestion = snapshot.question || lastQuestion;
    lastRunId = snapshot.runId || '';
    lastHistoryId = snapshot.historyId || '';
    setChip('历史回放');
    setHint('正在回看 ' + formatHistoryTime(snapshot.finishedAt) + ' 的执行过程；重新输入可发起新一轮。');
    renderRecent();
    if (state) state.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  /* ---------------- 状态切换 ---------------- */
  function resetRunState() {
    clearLog();
    lastRunId = '';
    lastHistoryId = '';
    lastProject = null;
    lastTarget = '';
    lastCompetitors = [];
    lastToolEvents = [];
    lastPassed = true;
    lastPlan = [];
    vehicleNames = [];
    finalReceived = false;
    failureShown = false;
  }

  function showIdle(question) {
    running = false;
    stopTimer();
    var form = $('bm-form');
    var state = $('bm-state');
    var templates = $('bm-templates-wrap');
    var input = $('bm-target');
    if (form) form.hidden = false;
    if (state) state.hidden = true;
    if (templates) templates.hidden = false;
    if (input && question !== undefined) input.value = question;
    var runBtn = $('bm-run');
    if (runBtn) runBtn.disabled = false;
    renderRecent();
    setChip(recentChip());
    setHint(IDLE_HINT);
    if (input) input.focus();
  }

  function showRunning(question) {
    lastQuestion = question;
    vehicleNames = parseVehicleNames(question);
    var state = $('bm-state');
    var templates = $('bm-templates-wrap');
    var recent = $('bm-recent');
    if (state) state.hidden = false;
    if (templates) templates.hidden = true;
    if (recent) recent.hidden = true;
    setMeta(['正在判定板块与数据源']);
    setRunStatus('running', '正在建立任务与取证', spinnerIcon());
    var time = $('bm-runstatus-time');
    if (time) time.textContent = '0 分 0 秒';
    var progress = $('bm-progress');
    if (progress) progress.hidden = false;
    setLive('');
    setDiagnostics('');
    var actions = $('bm-state-actions');
    if (actions) {
      actions.innerHTML = '<span class="bm-state__note">执行过程实时追加；完成后自动归档到项目</span>';
    }
    setChip('执行中');
    setHint(RUNNING_HINT);
  }

  function showDone(payload) {
    stopTimer();
    var check = payload.report_check || {};
    var conclusions = check.conclusions || {};
    var passed = check.passed !== false;
    var passedCount = Number(conclusions.passed || 0);
    var checkedCount = Number(conclusions.checked || 0);
    var target = (payload.dag && payload.dag.target) || lastTarget || '';
    var competitors = (payload.dag && payload.dag.competitors) || lastCompetitors || [];
    lastToolEvents = payload.tool_events || [];
    lastPassed = passed;

    var parts = [];
    if (target) parts.push(competitors.length ? target + ' × ' + competitors.join('、') : target);
    parts.push('用时 ' + elapsedShort());
    parts.push(lastToolEvents.length + ' 次工具调用');
    setMeta(parts);

    var title = passed
      ? '已完成 · 七段 / So What 通过（' + passedCount + '/' + checkedCount + '）'
      : '已完成 · 校验未通过（' + passedCount + '/' + checkedCount + '）';
    setRunStatus(passed ? 'done' : 'blocked', title, passed ? checkIcon() : '!');
    var time = $('bm-runstatus-time');
    if (time) time.textContent = elapsedShort();
    var progress = $('bm-progress');
    if (progress) progress.hidden = true;
    setLive('');
    setDiagnostics('');

    var actions = [];
    if (lastProject && lastProject.detail_url) {
      actions.push('<a class="bm-btn bm-btn--primary" href="' + escapeHtml(lastProject.detail_url) + '">在项目中查看' + arrowIcon() + '</a>');
    } else {
      actions.push('<button type="button" class="bm-btn bm-btn--primary" data-bm-projects>去项目列表' + arrowIcon() + '</button>');
    }
    if (lastHistoryId) {
      actions.push('<a class="bm-btn bm-btn--text" href="/outputs/mkt001-benchmark/' +
        encodeURIComponent(lastHistoryId) + '/report.md" download>下载 Markdown</a>');
    }
    var actionsBox = $('bm-state-actions');
    if (actionsBox) actionsBox.innerHTML = actions.join('');

    setChip('本轮已完成');
    setHint(DONE_HINT);
  }

  function showFailed(kind, message) {
    stopTimer();
    failureShown = true;
    lastPassed = false;
    var blocked = kind === 'blocked';
    var time = $('bm-runstatus-time');
    if (time) time.textContent = elapsedShort();
    setRunStatus(blocked ? 'blocked' : 'failed',
      blocked ? '未通过交付门禁，报告未交付' : '执行中断', '!');
    setMeta([message || (blocked ? '校验未通过，请查看诊断。' : '请稍后重试。')]);
    var progress = $('bm-progress');
    if (progress) progress.hidden = true;
    setLive('');
    var actions = $('bm-state-actions');
    if (actions) {
      actions.innerHTML = '<button type="button" class="bm-btn bm-btn--text" id="bm-retry">重新填写</button>';
    }
    setChip(blocked ? '门禁未通过' : '执行中断');
    setHint(blocked ? BLOCKED_HINT : FAILED_HINT);
  }

  function goProjects() {
    var nav = document.querySelector('.nav-item[data-view="projects"]');
    if (nav) nav.click();
    else window.location.hash = '#projects';
  }

  /* ---------------- 流式事件 ---------------- */
  function handleEvent(payload) {
    var type = payload && payload.type;
    if (type === 'start') {
      lastRunId = payload.run_id || lastRunId;
      var enabled = (payload.enabled_sources || []).length;
      setMeta(['已自动启用 ' + enabled + ' 个数据源']);
      setRunStatus('running', '正在规划取证查询', spinnerIcon());
      setLive('已启动 · ' + (payload.skill || 'competitor-benchmarking'));
      return;
    }
    if (type === 'round') {
      modelRound = Number(payload.round || 0) || modelRound;
      setRunStatus('running', '第 ' + payload.round + ' 轮分析', spinnerIcon());
      return;
    }
    if (type === 'dag_progress') {
      setRunStatus('running', '正在取证', spinnerIcon());
      setLive(cleanProgress(payload.message));
      return;
    }
    if (type === 'dag_node') {
      upsertDagNode(payload);
      var isActive = payload.status === 'running' || payload.status === 'pending';
      var hitsText = isActive ? '查询中'
        : payload.hits === 0 ? '0 命中'
        : (payload.hits === null || payload.hits === undefined ? '命中未知' : '命中 ' + payload.hits);
      var sourceLabel = domainLabel(payload.domain) || boardLabel(payload.board);
      setRunStatus('running', sourceLabel ? '正在取证 · ' + sourceLabel : '正在取证', spinnerIcon());
      setLive(cleanProgress(payload.question || payload.tool || '查询') + ' · ' + hitsText, payload.receipt_id || '');
      return;
    }
    if (type === 'dag_summary') {
      if (payload.target) lastTarget = payload.target;
      if (payload.competitors) lastCompetitors = payload.competitors;
      backfillObjects(lastTarget, lastCompetitors);
      if (payload.degraded || payload.degradation_reason) {
        upsertLogRow('notice:degrade', 'notice', {
          tool: 'DAG 规划降级',
          board: '取证',
          status: 'notice',
          question: payload.degradation_message || '已降级为确定性查询',
          error: payload.degradation_reason || ''
        });
      }
      setLive('取证完成 · 证据 ' + (payload.evidence_count || 0) + ' 条 · 0 命中 ' +
        (payload.zero_hit_nodes || 0) + ' 个');
      return;
    }
    if (type === 'task_update') {
      lastPlan = Array.isArray(payload.plan) ? payload.plan : [];
      return;
    }
    if (type === 'reasoning_delta') {
      return;
    }
    if (type === 'tool_start') {
      upsertToolEvent(payload, 'running');
      setLive('调用 ' + payload.name);
      return;
    }
    if (type === 'tool_result') {
      upsertToolEvent(payload, payload.state);
      return;
    }
    if (type === 'final') {
      finalReceived = true;
      lastToolEvents = payload.tool_events || [];
      if (payload.dag) syncDag(payload.dag);
      else if (payload.retrieval_chain) syncChain(payload.retrieval_chain);
      lastRunId = payload.run_id || lastRunId;
      lastHistoryId = payload.history_id || '';
      lastProject = payload.project || null;
      lastTarget = (payload.dag && payload.dag.target) || lastTarget || '';
      lastCompetitors = (payload.dag && payload.dag.competitors) || lastCompetitors || [];
      backfillObjects(lastTarget, lastCompetitors);
      if (payload.blocked) {
        setDiagnostics(payload.answer || '');
        showFailed('blocked', '校验未通过，报告未交付。诊断已保留在本页。');
      } else {
        showDone(payload);
      }
      saveSnapshot();
      loadRecent();
      return;
    }
    if (type === 'error') {
      showFailed('error', payload.message || '未知错误');
      saveSnapshot();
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
    var input = $('bm-target');
    var question = input ? input.value.trim() : '';
    if (!question) {
      setHint('请输入分析问题。', true);
      if (input) input.focus();
      return;
    }
    running = true;
    finalReceived = false;
    resetRunState();
    showRunning(question);
    var runBtn = $('bm-run');
    if (runBtn) runBtn.disabled = true;
    startTimer();

    try {
      var response = await fetch('/api/benchmark/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: question })
      });
      if (!response.ok) {
        var detail = '';
        try {
          var data = await response.json();
          detail = data && data.error ? data.error : '';
        } catch (e) { /* 忽略 */ }
        throw new Error(detail || ('请求失败 HTTP ' + response.status));
      }
      await consumeStream(response);
      if (!finalReceived && !failureShown) showFailed('error', '连接已结束，未收到最终结果。');
    } catch (error) {
      if (!failureShown) {
        var message = error && error.message ? error.message : String(error);
        if (/Failed to fetch|NetworkError|Load failed/i.test(message)) {
          message = '网络连接中断，未收到服务端响应。';
        }
        showFailed('error', message);
      }
    } finally {
      running = false;
      stopTimer();
      if (runBtn) runBtn.disabled = false;
      saveSnapshot();
      loadRecent();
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
      loadSnapshots();
      bind(root);
      loadRecent();
      loaded = true;
    } catch (error) {
      root.textContent = (error && error.message ? error.message : String(error)) + ' 请刷新页面重试。';
    } finally {
      loading = false;
    }
  }

  function bind(root) {
    var form = $('bm-form');
    if (form) form.addEventListener('submit', run);

    var input = $('bm-target');
    if (input) {
      input.addEventListener('input', function () {
        var hint = $('bm-hint');
        if (hint && hint.classList.contains('is-error')) setHint(IDLE_HINT);
      });
      input.addEventListener('keydown', function (event) {
        if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
          event.preventDefault();
          run();
        }
      });
    }

    root.querySelectorAll('[data-bm-template]').forEach(function (button) {
      button.addEventListener('click', function () {
        var text = button.getAttribute('data-bm-template') || '';
        if (input) {
          input.value = text;
          input.focus();
          input.setSelectionRange(text.length, text.length);
        }
      });
    });

    var logBox = $('bm-log');
    if (logBox) {
      logBox._bmPinned = true;
      logBox.addEventListener('scroll', function () {
        logBox._bmPinned = (logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight) < 48;
      });
    }

    root.addEventListener('click', function (event) {
      var recent = event.target.closest('[data-bm-recent-index]');
      if (recent) { openRecent(Number(recent.getAttribute('data-bm-recent-index'))); return; }
      if (event.target.closest('[data-bm-projects]')) { event.preventDefault(); goProjects(); return; }
      if (event.target.closest('#bm-retry')) { showIdle(lastQuestion); }
    });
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
