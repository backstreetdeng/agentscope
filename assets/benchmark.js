/* 竞品对标工作台（MKT-003）：单窗口发起 + 实时执行过程 + 结果回项目 */
(function () {
  'use strict';

  var MOUNT_ID = 'benchmark-mount';
  var SNAPSHOT_KEY = 'bm-run-snapshots-v1';
  var ACTIVE_JOB_KEY = 'bm-active-job-v1';
  var SNAPSHOT_LIMIT = 8;
  var RECENT_LIMIT = 5;
  var JOB_POLL_MS = 1600;

  var activeJobId = '';
  var lastEventSeq = 0;
  var jobSource = null;
  var jobPollTimer = null;
  var finishing = false;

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
  var lastPartialMarkdown = '';
  var lastPartialFilename = 'benchmark-partial-report.md';
  var lastGateFailureCount = 0;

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
    var kbItems = (row.kbResult && row.kbResult.items) || [];
    if (kbItems.length) {
      var list = kbItems.map(function (item) {
        var head = '<span class="bm-log__kb-title">' + escapeHtml(trimText(item.title, 120)) + '</span>';
        if (item.relevance) head += '<span class="bm-log__tag">' + escapeHtml(item.relevance) + '</span>';
        if (item.knowledge_base_name) head += '<span class="bm-log__kb-src">' + escapeHtml(item.knowledge_base_name) + '</span>';
        return '<li>' + head +
          '<div class="bm-log__kb-snippet">' + escapeHtml(trimText(item.snippet, 120)) + '</div></li>';
      }).join('');
      parts.push('<details class="bm-log__details"><summary>查看明细（' + kbItems.length + ' 条）</summary>' +
        '<ol class="bm-log__kb-list">' + list + '</ol></details>');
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
        level: '', reader: '', fallbackOf: '', phase: '', kbResult: null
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
    if (fields.kbResult) row.kbResult = fields.kbResult;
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
      kbResult: payload.kb_result || null,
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

  /* ---------------- 未通过项明细（门禁阻断时的部分交付） ---------------- */
  function gateFailuresFromCheck(check) {
    check = check || {};
    var out = [];
    (check.matrix_failures || []).forEach(function (text) {
      var title = String(text);
      out.push({
        category: '矩阵',
        title: title,
        missing: /读取失败|未找到/.test(title) ? '完整可解析的 benchmark-matrix.json' : '矩阵内对补证回执的来源引用'
      });
    });
    var sections = check.sections || {};
    (sections.missing || []).forEach(function (name) {
      out.push({ category: '结构', title: '七段结构缺失：' + name, missing: '报告该段正文' });
    });
    (sections.empty || []).forEach(function (name) {
      out.push({ category: '结构', title: '七段结构空段：' + name, missing: '该段正文内容' });
    });
    var conclusions = check.conclusions || {};
    if (!Number(conclusions.checked || 0)) {
      out.push({
        category: '结论',
        title: '未识别到可校验的 So What 结论',
        missing: '至少 1 条可回溯矩阵回执的结论'
      });
    }
    (conclusions.items || []).forEach(function (item) {
      if (item && item.passed) return;
      var issues = (item && item.issues) || [];
      out.push({
        category: '结论',
        title: '结论 ' + (item && item.index) + ' 未通过：' + (issues.join('；') || '证据不足'),
        missing: '该结论对应的矩阵单元格与回执',
        refs: (item && item.receipt_ids) || []
      });
    });
    ((check.depth || {}).failures || []).forEach(function (text) {
      out.push({ category: '深度', title: String(text) });
    });
    ((check.sales_labels || {}).issues || []).forEach(function (text) {
      out.push({ category: '口径', title: '月销量口径：' + text });
    });
    (check.coverage_failures || []).forEach(function (text) {
      out.push({ category: '覆盖', title: String(text), missing: '对应板块的缺口清单与数据边界声明' });
    });
    (check.chain_failures || []).forEach(function (text) {
      if (isEmptyQueryIssue(text)) return;
      out.push({ category: '检索链路', title: String(text) });
    });
    out.forEach(function (item) {
      if (typeof item.blocking !== 'boolean') {
        item.blocking = item.category !== '覆盖' && item.category !== '装配';
      }
    });
    return out;
  }

  function isEmptyQueryIssue(text) {
    var low = String(text || '').toLowerCase();
    return ['缺查询词', '查询词为空', 'empty_query', 'empty query'].some(function (marker) {
      return low.indexOf(marker) >= 0;
    });
  }

  function chainDefectsFromCheck(check) {
    check = check || {};
    var out = [];
    function push(value) {
      if (!value) return;
      var text = typeof value === 'string' ? value : String(value.title || value.message || '');
      if (text && out.indexOf(text) < 0) out.push(text);
    }
    (check.chain_defects || []).forEach(push);
    (check.chain_failures || []).forEach(function (text) {
      if (isEmptyQueryIssue(text)) push(text);
    });
    var chain = check.retrieval_chain || {};
    (chain.defects || []).forEach(push);
    return out;
  }

  function chainDefectItems(payload) {
    payload = payload || {};
    var out = [];
    function push(value) {
      if (!value) return;
      var text = typeof value === 'string' ? value : String(value.title || value.message || '');
      if (text && !out.some(function (item) { return item.title === text; })) {
        out.push({ category: '检索链路缺陷', title: text, detail: '查询词为空·已拦截；不拦交付', blocking: false });
      }
    }
    (payload.chain_defects || []).forEach(push);
    chainDefectsFromCheck(payload.report_check || {}).forEach(push);
    return out;
  }

  function failureIsBlocking(item) {
    if (item && typeof item.blocking === 'boolean') return item.blocking;
    var category = String((item && item.category) || '');
    return category !== '覆盖' && category !== '装配';
  }

  function splitFailures(failures) {
    var blocking = [];
    var advisory = [];
    (failures || []).forEach(function (item) {
      (failureIsBlocking(item) ? blocking : advisory).push(item);
    });
    return { blocking: blocking, advisory: advisory };
  }

  function renderBlockedDetails(payload) {
    var box = $('bm-diagnostics');
    if (!box) return;
    payload = payload || {};
    var failures = Array.isArray(payload.gate_failures) && payload.gate_failures.length
      ? payload.gate_failures : gateFailuresFromCheck(payload.report_check);
    var summary = payload.partial_summary || {};
    var report = payload.partial_report || {};
    if (!failures.length && !report.markdown) {
      setDiagnostics(payload.answer || '');
      return;
    }
    var counts = {};
    failures.forEach(function (item) {
      var key = item.category || '其他';
      counts[key] = (counts[key] || 0) + 1;
    });
    var countText = Object.keys(counts).map(function (key) {
      return key + ' ' + counts[key] + ' 项';
    }).join(' · ');
    var html = [];
    var headLabel = payload.delivery_label || (report.markdown
      ? '部分交付 · 未通过校验 · 仅供内部参考'
      : '未通过交付门禁 · 本轮未产出可用报告');
    html.push('<div class="bm-blocked__head">');
    html.push('<b>' + escapeHtml(headLabel) + '</b>');
    html.push('<span>未通过 ' + failures.length + ' 项</span>');
    html.push('</div>');
    if (countText) html.push('<div class="bm-blocked__counts">' + escapeHtml(countText) + '</div>');
    if (summary.evidence_count || summary.confirmed_fact_count || summary.gap_count) {
      html.push('<div class="bm-blocked__stats">' +
        '<span>证据 ' + Number(summary.evidence_count || 0) + ' 条</span>' +
        '<span>有效证据 ' + Number(summary.valid_evidence_count || 0) + ' 条</span>' +
        '<span>已确认事实 ' + Number(summary.confirmed_fact_count || 0) + ' 条</span>' +
        '<span>缺口 ' + Number(summary.gap_count || 0) + ' 条</span></div>');
    }
    function failureList(rows) {
      if (!rows.length) return '<p class="bm-blocked__empty">无</p>';
      var items = ['<ol class="bm-blocked__list">'];
      rows.forEach(function (item) {
        var body = [];
        if (item.missing) body.push('<p><em>缺什么：</em>' + escapeHtml(item.missing) + '</p>');
        if (item.detail) body.push('<p><em>说明：</em>' + escapeHtml(item.detail) + '</p>');
        if (item.refs && item.refs.length) body.push('<p><em>引用：</em>' + escapeHtml(item.refs.join('、')) + '</p>');
        items.push('<li><details><summary><span class="bm-blocked__cat">' +
          escapeHtml(item.category || '校验') + '</span>' +
          escapeHtml(item.title || '') + '</summary>' +
          (body.length ? '<div class="bm-blocked__body">' + body.join('') + '</div>' : '') +
          '</details></li>');
      });
      items.push('</ol>');
      return items.join('');
    }
    var chainDefects = chainDefectItems(payload);
    if (chainDefects.length) {
      html.push('<div class="bm-blocked__group"><b>检索链路缺陷（' +
        chainDefects.length + ' 条，不拦交付）</b></div>');
      html.push(failureList(chainDefects));
    }
    var groups = splitFailures(failures);
    html.push('<div class="bm-blocked__group"><b>阻断项（' + groups.blocking.length + ' 项）</b></div>');
    html.push(failureList(groups.blocking));
    html.push('<div class="bm-blocked__group"><b>不拦交付项（' + groups.advisory.length + ' 项）</b></div>');
    html.push(failureList(groups.advisory));
    if (report.markdown) {
      html.push('<details class="bm-blocked__report"><summary>查看本轮部分交付报告（已完成的板块、已确认事实、缺口清单）</summary>' +
        '<pre>' + escapeHtml(report.markdown) + '</pre></details>');
    }
    box.innerHTML = html.join('');
    box.hidden = false;
    lastPartialMarkdown = report.markdown || '';
    lastPartialFilename = report.filename || 'benchmark-partial-report.md';
    lastGateFailureCount = failures.length;
  }

  function downloadPartialReport() {
    if (!lastPartialMarkdown) return;
    var blob = new Blob([lastPartialMarkdown], { type: 'text/markdown;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = lastPartialFilename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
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

  function durationBreakdown(entry) {
    entry = entry || {};
    var exec = entry.executionText || entry.execution_text || '';
    var queue = entry.queueText || entry.queue_text || '';
    var total = entry.durationText || entry.duration_text || '';
    var parts = [];
    if (exec && exec !== '—') parts.push('执行耗时 ' + exec);
    if (queue && queue !== '—') parts.push('排队时长 ' + queue);
    if (parts.length) return parts.join(' · ');
    if (total && total !== '—') return '总耗时 ' + total;
    return '';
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
        id: String(item.id || runId),
        runId: runId,
        target: item.target || '未识别车型',
        time: formatHistoryTime(item.completed_at),
        statusLabel: item.status_label || '',
        durationText: item.duration_text || '',
        executionText: item.execution_text || '',
        queueText: item.queue_text || '',
        question: item.question || '',
        reason: item.reason || '',
        hasReport: Boolean(item.has_report),
        reportUrl: item.report_url || '',
        passed: Boolean(item.report_check && item.report_check.passed),
        partial: Boolean(item.final && item.final.delivery === 'partial'),
        replayed: Boolean(item.replayed),
        originalStatusLabel: item.original_status_label || '',
        originalGateFailures: item.original_gate_failures || [],
        originalFailureCount: Number(item.original_failure_count || 0),
        reuse: (item.reuse && Object.keys(item.reuse).length) ? item.reuse : null,
        sourceCompletedAt: item.source_completed_at || '',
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
      var hint = entry.snapshot ? '查看过程' : (entry.hasReport ? '查看详情' : (entry.url ? '项目详情' : '查看详情'));
      if (entry.reuse) hint = '查看复用报告';
      var label = entry.statusLabel || (entry.passed ? '已通过' : (entry.partial ? '部分交付 · 未通过校验' : '未通过'));
      var timing = durationBreakdown(entry);
      var meta;
      if (entry.reuse) {
        label = '复用 · 未重新分析';
        var sourceTime = formatHistoryTime(entry.sourceCompletedAt || entry.reuse.source_completed_at);
        meta = entry.target + ' · ' + label + ' · 复用 ' + entry.time +
          (sourceTime && sourceTime !== '—' ? ' · 上次生成 ' + sourceTime : '');
      } else {
        meta = entry.target + ' · ' + label + ' · ' + entry.time +
          (timing ? ' · ' + timing : '');
      }
      var sub = entry.question || '';
      var reason = entry.reason ? '原因：' + entry.reason : '';
      return '<button type="button" class="bm-recent__item" data-bm-recent-index="' + index + '">' +
        '<span class="bm-recent__dot' + (entry.passed ? '' : ' is-fail') + '"></span>' +
        '<span class="bm-recent__main">' +
          '<span class="bm-recent__text">' + escapeHtml(meta) + '</span>' +
          (sub ? '<span class="bm-recent__sub">' + escapeHtml(sub) + '</span>' : '') +
          (reason ? '<span class="bm-recent__sub bm-recent__sub--fail">' + escapeHtml(reason) + '</span>' : '') +
        '</span>' +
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
    if (entry.id) {
      showHistoryDetail(entry);
      return;
    }
    if (entry.url) window.location.href = entry.url;
    else goProjects();
  }

  function closeHistoryDetail() {
    var modal = document.getElementById('bm-history-modal');
    if (modal && modal._bmKeyHandler) document.removeEventListener('keydown', modal._bmKeyHandler);
    if (modal && modal.parentNode) modal.parentNode.removeChild(modal);
    document.body.classList.remove('bm-modal-open');
  }

  function gateFailureTable(failures) {
    if (!failures || !failures.length) return '';
    var groups = splitFailures(failures);
    function table(rows) {
      if (!rows.length) return '<p class="bm-history__row">无</p>';
      return '<table class="bm-history__table"><thead><tr>' +
        '<th>类别</th><th>未通过项</th><th>缺什么</th></tr></thead><tbody>' +
        rows.map(function (item) {
          return '<tr><td>' + escapeHtml(String(item.category || '')) + '</td>' +
            '<td>' + escapeHtml(String(item.title || '')) + '</td>' +
            '<td>' + escapeHtml(String(item.missing || item.detail || '—')) + '</td></tr>';
        }).join('') + '</tbody></table>';
    }
    return '<p class="bm-history__row"><b>阻断项（' + groups.blocking.length + '）：</b></p>' +
      table(groups.blocking) +
      '<p class="bm-history__row"><b>不拦交付项（' + groups.advisory.length + '）：</b></p>' +
      table(groups.advisory);
  }

  function showHistoryDetail(entry) {
    closeHistoryDetail();
    var modal = document.createElement('div');
    modal.className = 'bm-modal';
    modal.id = 'bm-history-modal';
    modal.innerHTML =
      '<div class="bm-modal__mask" data-bm-history-close></div>' +
      '<div class="bm-modal__panel">' +
        '<div class="bm-modal__head">' +
          '<div><h3 class="bm-modal__title">' +
            escapeHtml((entry.target || '历史运行') + ' · ' + (entry.statusLabel || '')) +
          '</h3><p class="bm-modal__sub">' + escapeHtml(entry.id || '') +
          (function () {
            var timing = durationBreakdown(entry);
            return timing ? ' · ' + escapeHtml(timing) : '';
          })() +
          '</p></div>' +
          '<button type="button" class="bm-modal__close" data-bm-history-close aria-label="关闭">×</button>' +
        '</div>' +
        '<div class="bm-modal__body"><p class="bm-history__loading">正在读取历史明细…</p></div>' +
        '<div class="bm-modal__foot"><span>历史记录只读，不会重新触发模型运行。</span></div>' +
      '</div>';
    document.body.appendChild(modal);
    document.body.classList.add('bm-modal-open');
    modal.addEventListener('click', function (event) {
      if (event.target.closest('[data-bm-history-close]')) closeHistoryDetail();
    });
    modal._bmKeyHandler = function (event) {
      if (event.key === 'Escape') closeHistoryDetail();
    };
    document.addEventListener('keydown', modal._bmKeyHandler);

    fetch('/api/benchmark/history/' + encodeURIComponent(entry.id), { cache: 'no-store' })
      .then(function (res) { return res.ok ? res.json() : Promise.reject(new Error('读取失败')); })
      .then(function (payload) {
        var body = modal.querySelector('.bm-modal__body');
        if (!body) return;
        var summary = payload.summary || {};
        var run = payload.run || {};
        var sub = modal.querySelector('.bm-modal__sub');
        if (sub) {
          var timing = durationBreakdown(summary);
          sub.textContent = (summary.id || entry.id || '') + (timing ? ' · ' + timing : '');
        }
        var failures = summary.gate_failures || run.gate_failures || [];
        var chainDefects = chainDefectItems({
          chain_defects: summary.chain_defects || [],
          report_check: run.report_check || summary.report_check || {},
        });
        var replayed = Boolean(summary.replayed || entry.replayed);
        var originalStatus = summary.original_status_label || entry.originalStatusLabel || '';
        var originalFailures = summary.original_gate_failures || entry.originalGateFailures || [];
        var originalCount = summary.original_failure_count != null
          ? Number(summary.original_failure_count) : originalFailures.length;
        var statusLabel = summary.status_label || entry.statusLabel || '';
        var reason = summary.reason || entry.reason || '';
        var question = summary.question || run.question || entry.question || '';
        var reportUrl = summary.report_url || entry.reportUrl || '';
        var actions = [];
        if (summary.has_report && reportUrl) {
          actions.push('<a class="bm-btn bm-btn--text" href="' + escapeHtml(reportUrl) +
            '" target="_blank" rel="noopener">打开部分交付报告</a>');
        }
        var rejudge = '';
        var split = '';
        if (replayed) {
          rejudge = '<p class="bm-history__row bm-history__row--notice"><b>按新口径复判</b> · 原始判定：' +
            escapeHtml(originalStatus || '部分交付 · 未通过校验') + '（' + originalCount + ' 项）</p>';
          split = '<div class="bm-history__split">' +
            '<div class="bm-history__split-col"><p class="bm-history__row"><b>原始阻断项（' +
            originalCount + ' 项，当时口径）：</b></p>' +
            (originalFailures.length
              ? '<ul class="bm-blocked__list">' + originalFailures.map(function (item) {
                  return '<li><b>' + escapeHtml(item.category || '') + '</b> ' +
                    escapeHtml(item.title || '') + '</li>';
                }).join('') + '</ul>'
              : '<p class="bm-history__row">—</p>') +
            '</div>' +
            '<div class="bm-history__split-col"><p class="bm-history__row"><b>新口径检索链路缺陷（' +
            chainDefects.length + ' 条）：</b></p>' +
            (chainDefects.length
              ? '<ul class="bm-blocked__list">' + chainDefects.map(function (item) {
                  return '<li>' + escapeHtml(item.title) + '</li>';
                }).join('') + '</ul>'
              : '<p class="bm-history__row">无</p>') +
            '</div></div>';
        }
        var reuse = summary.reuse || run.reuse || entry.reuse || null;
        var reuseNotice = '';
        if (reuse) {
          reuseNotice = '<p class="bm-history__row bm-history__row--notice"><b>复用 · 未重新分析</b>' +
            ' · 来源 ' + escapeHtml(reuse.source_history_id || '—') +
            ' · 上次生成 ' + escapeHtml(formatHistoryTime(reuse.source_completed_at)) +
            ' · 本次复用 ' + escapeHtml(formatHistoryTime(reuse.reused_at)) + '</p>';
        }
        body.innerHTML =
          '<p class="bm-history__row"><b>状态：</b>' + escapeHtml(statusLabel) + '</p>' +
          reuseNotice +
          rejudge +
          '<p class="bm-history__row"><b>题面：</b>' + escapeHtml(question || '—') + '</p>' +
          '<p class="bm-history__row"><b>原因：</b>' + escapeHtml(reason || '—') + '</p>' +
          (replayed
            ? split
            : ((chainDefects.length
                ? '<p class="bm-history__row"><b>检索链路缺陷（' + chainDefects.length +
                  ' 条，不拦交付）：</b></p><ul class="bm-blocked__list">' +
                  chainDefects.map(function (item) {
                    return '<li>' + escapeHtml(item.title) + '</li>';
                  }).join('') + '</ul>'
                : '') +
              (failures.length
                ? '<p class="bm-history__row"><b>未通过项（' + failures.length + '）：</b></p>' +
                  gateFailureTable(failures)
                : '<p class="bm-history__row">' + escapeHtml(summary.has_report ? '该运行未记录逐项未通过明细，见部分交付报告。' : '该运行未产生报告，仅保留状态与原因。') + '</p>'))) +
          (actions.length ? '<div class="bm-history__actions">' + actions.join('') + '</div>' : '');
      })
      .catch(function () {
        var body = modal.querySelector('.bm-modal__body');
        if (body) {
          body.innerHTML = '<p class="bm-history__row"><b>状态：</b>' + escapeHtml(entry.statusLabel || '') + '</p>' +
            '<p class="bm-history__row"><b>题面：</b>' + escapeHtml(entry.question || '—') + '</p>' +
            '<p class="bm-history__row"><b>原因：</b>' + escapeHtml(entry.reason || '历史明细读取失败。') + '</p>';
        }
      });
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
    lastPartialMarkdown = '';
    lastGateFailureCount = 0;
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
      actions.innerHTML = '<button type="button" class="bm-btn bm-btn--text" data-bm-cancel>取消任务</button>' +
        '<span class="bm-state__note">后台执行，关掉页面也不会中断；回来可按任务号恢复</span>';
    }
    setChip('执行中');
    setHint(RUNNING_HINT);
  }

  function showReuse(payload) {
    stopTimer();
    var reuse = payload.reuse || {};
    var target = (payload.dag && payload.dag.target) || lastTarget || '';
    var competitors = (payload.dag && payload.dag.competitors) || lastCompetitors || [];
    lastToolEvents = [];
    lastPassed = payload.blocked !== true;
    lastRunId = payload.run_id || lastRunId;
    lastHistoryId = payload.history_id || '';
    lastTarget = target;
    lastCompetitors = competitors;
    backfillObjects(target, competitors);

    var sourceTime = formatHistoryTime(reuse.source_completed_at);
    var parts = [];
    if (target) parts.push(competitors.length ? target + ' × ' + competitors.join('、') : target);
    parts.push('复用上次结果 · 未重新调用模型');
    parts.push('上次生成 ' + sourceTime);
    setMeta(parts);
    setRunStatus(
      payload.blocked ? 'blocked' : 'done',
      '复用上次分析结果 · 未重新分析（来源 ' + (reuse.source_history_id || '历史运行') + '）',
      payload.blocked ? '!' : checkIcon()
    );
    var time = $('bm-runstatus-time');
    if (time) time.textContent = '0 秒';
    var progress = $('bm-progress');
    if (progress) progress.hidden = true;
    setLive('');
    setDiagnostics(payload.diagnostics || '');
    if (payload.blocked) renderBlockedDetails(payload);

    var actions = [];
    // 显式给用户的一键入口：不认可旧结论时立即强制重跑。
    actions.push('<button type="button" class="bm-btn bm-btn--primary" data-bm-force-rerun>强制重新分析（现在重跑）' + arrowIcon() + '</button>');
    if (lastHistoryId) {
      actions.push('<a class="bm-btn bm-btn--text" href="/outputs/mkt001-benchmark/' +
        encodeURIComponent(lastHistoryId) + '/report.md" download>下载 Markdown</a>');
    }
    var actionsBox = $('bm-state-actions');
    if (actionsBox) actionsBox.innerHTML = actions.join('');
    setChip('复用结果');
    setHint('本次未重新分析，结论生成于 ' + sourceTime +
      '。要拿最新市场、价格与权益结论，请点「强制重新分析」。');
  }

  function showDone(payload) {
    if (payload && payload.reuse) { showReuse(payload); return; }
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
    var chainDefects = chainDefectsFromCheck(check);
    if (chainDefects.length) {
      parts.push('检索链路缺陷 ' + chainDefects.length + ' 条（不拦交付）');
    }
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
    var cancelled = kind === 'cancelled';
    var time = $('bm-runstatus-time');
    if (time) time.textContent = elapsedShort();
    setRunStatus(
      blocked ? 'blocked' : 'failed',
      blocked
        ? ((lastPartialMarkdown ? '部分交付 · 未通过校验' : '未通过交付门禁') +
          '（' + lastGateFailureCount + ' 项）')
        : (cancelled ? '任务已取消，未交付' : '执行中断'),
      '!');
    setMeta([message || (blocked ? '未通过项与已产出内容见下方，仅供内部参考。' : (cancelled ? '取消已生效。' : '请稍后重试。'))]);
    var progress = $('bm-progress');
    if (progress) progress.hidden = true;
    setLive('');
    var actions = [];
    if (blocked && lastPartialMarkdown) {
      actions.push('<button type="button" class="bm-btn bm-btn--text" data-bm-partial-download>下载部分交付报告</button>');
    }
    if (blocked && lastProject && lastProject.detail_url) {
      actions.push('<a class="bm-btn bm-btn--text" href="' + escapeHtml(lastProject.detail_url) + '">在项目中查看</a>');
    }
    actions.push('<button type="button" class="bm-btn bm-btn--text" id="bm-retry">重新填写</button>');
    var actionsBox = $('bm-state-actions');
    if (actionsBox) actionsBox.innerHTML = actions.join('');
    setChip(blocked ? '部分交付' : (cancelled ? '已取消' : '执行中断'));
    setHint(blocked ? BLOCKED_HINT : (cancelled ? '已取消的任务不会登记交付；可重新提交。' : FAILED_HINT));
  }

  function goProjects() {
    var nav = document.querySelector('.nav-item[data-view="projects"]');
    if (nav) nav.click();
    else window.location.hash = '#projects';
  }

  /* ---------------- 后台任务（job）订阅 ---------------- */
  function saveActiveJob(jobId, question) {
    try {
      localStorage.setItem(ACTIVE_JOB_KEY, JSON.stringify({
        jobId: jobId, question: question, startedAt: Date.now()
      }));
    } catch (e) { /* 本地标记失败不影响任务本身 */ }
  }

  function readActiveJob() {
    try { return JSON.parse(localStorage.getItem(ACTIVE_JOB_KEY) || 'null'); } catch (e) { return null; }
  }

  function clearActiveJob() {
    try { localStorage.removeItem(ACTIVE_JOB_KEY); } catch (e) { /* 忽略 */ }
  }

  function stopJobStream() {
    if (jobSource) {
      try { jobSource.close(); } catch (e) { /* 忽略 */ }
      jobSource = null;
    }
    if (jobPollTimer) { clearInterval(jobPollTimer); jobPollTimer = null; }
  }

  function handleJobEvent(payload) {
    if (!payload) return;
    if (payload.seq && payload.seq <= lastEventSeq) return;
    if (payload.seq) lastEventSeq = payload.seq;
    handleEvent(payload);
    if (payload.type === 'final' || payload.type === 'error') {
      stopJobStream();
    }
  }

  function pollJob(jobId) {
    if (jobPollTimer) return;
    function tick() {
      fetch('/api/benchmark/jobs/' + encodeURIComponent(jobId) + '/events?after=' + lastEventSeq,
        { cache: 'no-store' })
        .then(function (res) { if (!res.ok) throw new Error('HTTP ' + res.status); return res.json(); })
        .then(function (data) {
          (data.events || []).forEach(handleJobEvent);
          if (data.terminal) stopJobStream();
        })
        .catch(function () { /* 轮询失败留待下一轮 */ });
    }
    tick();
    jobPollTimer = setInterval(tick, JOB_POLL_MS);
  }

  function subscribeJob(jobId, after) {
    stopJobStream();
    activeJobId = jobId;
    lastEventSeq = after || 0;
    if (typeof window.EventSource !== 'function') { pollJob(jobId); return; }
    try {
      jobSource = new EventSource('/api/benchmark/jobs/' + encodeURIComponent(jobId) +
        '/events?after=' + lastEventSeq + '&follow=1');
    } catch (e) { pollJob(jobId); return; }
    jobSource.onmessage = function (message) {
      var payload = null;
      try { payload = JSON.parse(message.data); } catch (e) { return; }
      handleJobEvent(payload);
    };
    jobSource.onerror = function () {
      // SSE 断开不代表任务结束：关闭订阅，改为轮询从断点续拉。
      if (jobSource) { try { jobSource.close(); } catch (e) { /* 忽略 */ } jobSource = null; }
      if (running) pollJob(jobId);
    };
  }

  function cancelActiveJob(button) {
    if (!activeJobId) return;
    if (button) { button.disabled = true; button.textContent = '正在取消…'; }
    fetch('/api/benchmark/jobs/' + encodeURIComponent(activeJobId) + '/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}'
    }).catch(function () {
      if (button) { button.disabled = false; button.textContent = '取消任务'; }
    });
  }

  function finishRun() {
    if (finishing) return;
    finishing = true;
    running = false;
    stopTimer();
    var runBtn = $('bm-run');
    if (runBtn) runBtn.disabled = false;
    saveSnapshot();
    loadRecent();
    clearActiveJob();
  }

  function restoreActiveJob() {
    var saved = readActiveJob();
    if (!saved || !saved.jobId) return;
    // 先拉快照（状态 + 全量事件 + 产物），再决定是否续流，避免刷新变重跑。
    fetch('/api/benchmark/jobs/' + encodeURIComponent(saved.jobId) + '/session',
      { cache: 'no-store' })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (snapshot) {
        if (!snapshot) { clearActiveJob(); return; }
        finishing = false;
        running = true;
        finalReceived = false;
        failureShown = false;
        resetRunState();
        lastQuestion = saved.question || snapshot.payload && snapshot.payload.question || '';
        var input = $('bm-target');
        if (input && lastQuestion) input.value = lastQuestion;
        showRunning(lastQuestion);
        startTimer();
        var runBtn = $('bm-run');
        if (runBtn) runBtn.disabled = true;
        (snapshot.events || []).forEach(handleJobEvent);
        if (!snapshot.terminal) {
          subscribeJob(saved.jobId, snapshot.last_seq || lastEventSeq);
        } else {
          stopJobStream();
          clearActiveJob();
        }
      })
      .catch(function () { /* 服务暂不可达，保留标记下次再试 */ });
  }

  /* ---------------- 流式事件 ---------------- */
  function handleEvent(payload) {
    var type = payload && payload.type;
    if (type === 'job_status' || type === 'heartbeat') {
      if (payload.status === 'queued') {
        setRunStatus('running', '排队等待执行', spinnerIcon());
      }
      return;
    }
    if (type === 'report_retry') {
      setRunStatus('running', '报告段重试中', spinnerIcon());
      setLive(payload.message || '');
      return;
    }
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
      if (payload.reuse) {
        // 复用结果单独呈现：明确“未重新分析”，并提供一键强制重跑。
        showReuse(payload);
      } else if (payload.blocked) {
        renderBlockedDetails(payload);
        showFailed('blocked', '校验未通过，已按「部分交付」落盘报告。');
      } else {
        showDone(payload);
      }
      finishRun();
      return;
    }
    if (type === 'error') {
      if (payload.cancelled) showFailed('cancelled', payload.message || '任务已取消。');
      else showFailed('error', payload.message || '未知错误');
      finishRun();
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
    finishing = false;
    running = true;
    finalReceived = false;
    failureShown = false;
    resetRunState();
    showRunning(question);
    var runBtn = $('bm-run');
    if (runBtn) runBtn.disabled = true;
    startTimer();

    try {
      // 只提交任务：服务端立即返回 job_id，执行在后台线程，断线不影响。
      var forceInput = $('bm-force');
      var response = await fetch('/api/benchmark/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          question: question,
          force_refresh: Boolean(forceInput && forceInput.checked)
        })
      });
      if (!response.ok) {
        var detail = '';
        try {
          var data = await response.json();
          detail = data && data.error ? data.error : '';
        } catch (e) { /* 忽略 */ }
        throw new Error(detail || ('请求失败 HTTP ' + response.status));
      }
      var job = await response.json();
      if (!job || !job.job_id) throw new Error('服务端未返回任务编号。');
      saveActiveJob(job.job_id, question);
      subscribeJob(job.job_id, 0);
    } catch (error) {
      if (!failureShown) {
        var message = error && error.message ? error.message : String(error);
        if (/Failed to fetch|NetworkError|Load failed/i.test(message)) {
          message = '网络连接中断，未收到服务端响应。';
        }
        showFailed('error', message);
      }
      finishRun();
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
      // 刷新或重新进入页面：按本地 job_id 恢复历史事件与当前状态。
      restoreActiveJob();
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
      if (event.target.closest('[data-bm-partial-download]')) { event.preventDefault(); downloadPartialReport(); return; }
      if (event.target.closest('[data-bm-force-rerun]')) {
        event.preventDefault();
        var forceInput = $('bm-force');
        if (forceInput) forceInput.checked = true;
        run();
        return;
      }
      if (event.target.closest('#bm-retry')) { showIdle(lastQuestion); return; }
      var cancel = event.target.closest('[data-bm-cancel]');
      if (cancel) { cancelActiveJob(cancel); }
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
