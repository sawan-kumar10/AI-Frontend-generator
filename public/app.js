const form = document.getElementById('generate-form');
const submitBtn = document.getElementById('submit-btn');
const formError = document.getElementById('form-error');
const inputsStatus = document.getElementById('inputs-status');
const inputsStatusText = document.getElementById('inputs-status-text');
const charCountEl = document.getElementById('char-count');
const themeToggle = document.getElementById('theme-toggle');
const descriptionInput = document.getElementById('description-input');
const descriptionTextarea = document.getElementById('description');

const REQUIRED_FILE_TARGETS = ['repo', 'design_system'];
const DL_NAMES = {
  coverage: 'coverage_report.json',
  spec: 'module_spec.json',
  bundle: 'context_bundle.json',
  validation: 'validation_report.json',
};
const paneRawText = {};

// Theme
(function initTheme() {
  const stored = localStorage.getItem('mg-theme');
  if (stored === 'dark' || stored === 'light') {
    document.documentElement.setAttribute('data-theme', stored);
  }
}());

if (themeToggle) {
  themeToggle.addEventListener('click', () => {
    const root = document.documentElement;
    const isDark = root.getAttribute('data-theme') === 'dark' ||
      (!root.getAttribute('data-theme') && window.matchMedia('(prefers-color-scheme: dark)').matches);
    const next = isDark ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    localStorage.setItem('mg-theme', next);
  });
}

function formatFileSize(bytes) {
  if (!bytes) return '';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function highlightJson(text) {
  const escaped = escapeHtml(text);
  return escaped.replace(
    /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false)\b|\b(null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g,
    (match, str, colon, bool, nil, num) => {
      if (str !== undefined) {
        return colon
          ? `<span class="json-key">${str}</span>${colon}`
          : `<span class="json-string">${str}</span>`;
      }
      if (bool) return `<span class="json-bool">${bool}</span>`;
      if (nil) return `<span class="json-null">${nil}</span>`;
      if (num) return `<span class="json-number">${num}</span>`;
      return match;
    }
  );
}

function wrapCodeBlock(html, lineCount) {
  const nums = Array.from({ length: lineCount }, (_, i) => i + 1).join('\n');
  return `<span class="line-nums" aria-hidden="true">${nums}</span><code class="code-body">${html}</code>`;
}

function colorizeLogLine(line) {
  const lower = line.toLowerCase();
  let cls = 'log-info';
  if (/\b(error|failed|exception|traceback)\b/.test(lower)) cls = 'log-error';
  else if (/\b(warn|warning|skip)\b/.test(lower)) cls = 'log-warn';
  else if (/\b(done|success|complete|ok|finished|approved)\b/.test(lower)) cls = 'log-success';
  return `<span class="${cls}">${escapeHtml(line)}</span>`;
}

function updateDropzoneUI(input) {
  const zone = input.closest('.dropzone');
  if (!zone) return;
  const target = zone.dataset.target;
  const label = zone.querySelector('.dz-file');
  const sizeEl = zone.querySelector(`[data-size-for="${target}"]`);
  const fileRow = zone.querySelector('.dz-file-row');
  const removeBtn = zone.querySelector(`[data-remove-for="${target}"]`);
  const file = input.files && input.files[0];

  if (file) {
    if (label) label.textContent = file.name;
    if (sizeEl) sizeEl.textContent = formatFileSize(file.size);
    if (fileRow) fileRow.hidden = false;
    if (removeBtn) removeBtn.hidden = false;
    zone.classList.add('has-file');
    zone.classList.remove('missing');
  } else {
    if (label) label.textContent = 'No file selected';
    if (sizeEl) sizeEl.textContent = '';
    if (fileRow) fileRow.hidden = true;
    if (removeBtn) removeBtn.hidden = true;
    zone.classList.remove('has-file');
    if (zone.dataset.required === 'true') zone.classList.add('missing');
  }
  updateFormReady();
}

function updateFormReady() {
  let uploaded = 0;
  REQUIRED_FILE_TARGETS.forEach((t) => {
    const input = document.querySelector(`.dropzone[data-target="${t}"] input[type="file"]`);
    if (input && input.files && input.files.length) uploaded += 1;
  });
  const desc = descriptionTextarea && descriptionTextarea.value.trim();
  const ready = uploaded === REQUIRED_FILE_TARGETS.length && Boolean(desc);

  if (inputsStatusText) {
    inputsStatusText.textContent = uploaded === REQUIRED_FILE_TARGETS.length
      ? 'Required files uploaded' + (hasApiFile() ? ' (+ API reference)' : '')
      : `${uploaded} of ${REQUIRED_FILE_TARGETS.length} required files uploaded`;
  }
  if (inputsStatus) {
    inputsStatus.classList.toggle('complete', uploaded === REQUIRED_FILE_TARGETS.length && Boolean(desc));
  }

  document.querySelectorAll('.dropzone[data-required="true"]').forEach((zone) => {
    const input = zone.querySelector('input[type="file"]');
    const has = input && input.files && input.files.length;
    zone.classList.toggle('missing', !has);
  });

  const apiFormatWrap = document.getElementById('api-format-wrap');
  if (apiFormatWrap) apiFormatWrap.classList.toggle('disabled-optional', !hasApiFile());

  if (submitBtn && !submitBtn.classList.contains('is-loading')) {
    submitBtn.disabled = !ready;
  }
}

function hasApiFile() {
  const input = document.getElementById('api-input');
  return Boolean(input && input.files && input.files.length);
}

function updateCharCount() {
  if (!charCountEl || !descriptionTextarea) return;
  const len = descriptionTextarea.value.length;
  charCountEl.textContent = len.toLocaleString();
  updateFormReady();
}

// Dropzone: change, drag-drop, remove
document.querySelectorAll('.dropzone input[type="file"]').forEach((input) => {
  input.addEventListener('change', () => updateDropzoneUI(input));

  const zone = input.closest('.dropzone');
  if (!zone) return;

  ['dragenter', 'dragover'].forEach((evt) => {
    zone.addEventListener(evt, (e) => {
      e.preventDefault();
      zone.classList.add('drag-over');
    });
  });
  ['dragleave', 'drop'].forEach((evt) => {
    zone.addEventListener(evt, (e) => {
      e.preventDefault();
      zone.classList.remove('drag-over');
    });
  });
  zone.addEventListener('drop', (e) => {
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length) {
      input.files = files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
  });
});

document.querySelectorAll('.dz-remove').forEach((btn) => {
  btn.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const target = btn.dataset.removeFor;
    const zone = document.querySelector(`.dropzone[data-target="${target}"]`);
    const input = zone && zone.querySelector('input[type="file"]');
    if (input) {
      input.value = '';
      updateDropzoneUI(input);
      if (target === 'description_file' && descriptionTextarea) {
        // keep textarea content — only clear the optional file
      }
    }
  });
});
const stage1 = document.getElementById('stage-1');
const stage2 = document.getElementById('stage-2');
const stage3 = document.getElementById('stage-3');
const summaryEl = document.getElementById('summary');
const paneSpec = document.getElementById('pane-spec');
const paneBundle = document.getElementById('pane-bundle');
const paneCoverage = document.getElementById('pane-coverage');
const paneValidation = document.getElementById('pane-validation');
const paneLog = document.getElementById('pane-log');
const downloadsEl = document.getElementById('downloads');
const runStatusEl = document.getElementById('run-status');
const runStatusStage = document.getElementById('run-status-stage');
const runStatusDetail = document.getElementById('run-status-detail');
const tokenUsageEl = document.getElementById('token-usage');

const deliveryEl = document.getElementById('delivery');
const deliveryInfo = document.getElementById('delivery-info');
const previewBtn = document.getElementById('preview-btn');
const previewStatus = document.getElementById('preview-status');
const previewFrame = document.getElementById('preview-frame');
const regenToggle = document.getElementById('regen-toggle');
const regenBox = document.getElementById('regen-box');
const regenSubmit = document.getElementById('regen-submit');
const modifyToggle = document.getElementById('modify-toggle');
const modifyBox = document.getElementById('modify-box');
const modifyText = document.getElementById('modify-text');
const modifySubmit = document.getElementById('modify-submit');
const modifyScreenshot = document.getElementById('modify-screenshot');
const modifyScreenshotPreview = document.getElementById('modify-screenshot-preview');
const versionsEl = document.getElementById('versions');

const historyBtn = document.getElementById('history-btn');
const historyOverlay = document.getElementById('history-overlay');
const historyClose = document.getElementById('history-close');
const historyList = document.getElementById('history-list');

const clarifyOverlay = document.getElementById('clarify-overlay');
const clModule = document.getElementById('cl-module');
const clReference = document.getElementById('cl-reference');
const clApiMode = document.getElementById('cl-api-mode');
const clDepth = document.getElementById('cl-depth');
const clRules = document.getElementById('cl-rules');
const clarifySubmit = document.getElementById('clarify-submit');
const clarifyError = document.getElementById('clarify-error');

const gateEl = document.getElementById('gate');
const gateTitle = document.getElementById('gate-title');
const gateVerdicts = document.getElementById('gate-verdicts');
const gateGaps = document.getElementById('gate-gaps');
const approveBtn = document.getElementById('approve-btn');
const reviseBtn = document.getElementById('revise-btn');
const rejectBtn = document.getElementById('reject-btn');
const reviseBox = document.getElementById('revise-box');
const reviseText = document.getElementById('revise-text');
const reviseSubmit = document.getElementById('revise-submit');

let currentJobId = null;
let pollTimer = null;
let lastAutoOpenedJob = null;

// Description file upload -> read as text and drop it into the textarea
if (descriptionInput) {
  descriptionInput.addEventListener('change', () => {
    const file = descriptionInput.files && descriptionInput.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      descriptionTextarea.value = String(reader.result || '').trim();
      updateCharCount();
    };
    reader.onerror = () => {
      formError.hidden = false;
      formError.textContent = 'Could not read ' + file.name + ' as text.';
    };
    reader.readAsText(file);
  });
}

if (descriptionTextarea) {
  descriptionTextarea.addEventListener('input', updateCharCount);
  updateCharCount();
}

// Init required dropzone missing state
document.querySelectorAll('.dropzone[data-required="true"]').forEach((z) => z.classList.add('missing'));
updateFormReady();

const STAGE_LABELS = {
  ingest: 'Stage 1 — Ingest',
  clarify: 'Clarifying questions',
  plan: 'Stage 2 — Plan',
  coverage: 'Stage 3 — Coverage',
  gate: 'Coverage gate',
  generate: 'Stage 4 — Generate',
  validate: 'Stage 5 — Validate',
  deliver: 'Delivery',
  done: 'Complete',
};

const STAGE_DETAIL = {
  ingest: 'Reading repository, design system, and API reference…',
  clarify: 'Waiting for your answers to a few grounding questions.',
  plan: 'Planning module sections, routes, and data mappings…',
  coverage: 'Checking endpoint coverage for each data mapping…',
  gate: 'Waiting for your approval at the coverage gate.',
  generate: 'Generating HTML preview page with LLM…',
  validate: 'Finalising preview…',
  deliver: 'Preview ready — loading…',
  done: 'Pipeline finished.',
};

const PANE_PLACEHOLDERS = {
  coverage: 'Coverage report will appear after Stage 3 completes.',
  spec: 'Module spec will appear after Stage 2 completes.',
  bundle: 'Context bundle will appear after Stage 1 completes.',
  validation: 'Validation report will appear after Stage 5 completes.',
  log: 'Run log will stream here as the pipeline executes.',
};

function setPaneContent(pane, text, isPlaceholder) {
  const tabName = pane.id.replace('pane-', '');
  const shell = pane.closest('.tab-pane-shell');

  if (isPlaceholder) {
    paneRawText[tabName] = '';
    pane.innerHTML = escapeHtml(text);
    pane.classList.add('empty');
    pane.classList.remove('has-lines');
    if (shell) shell.classList.remove('has-content');
    return;
  }

  paneRawText[tabName] = text;
  pane.classList.remove('empty');
  if (shell) shell.classList.add('has-content');

  if (tabName === 'log') {
    pane.innerHTML = text.split('\n').map(colorizeLogLine).join('\n');
    const scroll = pane.closest('.pane-scroll');
    if (scroll) scroll.scrollTop = scroll.scrollHeight;
  } else {
    const lines = text.split('\n');
    pane.innerHTML = wrapCodeBlock(highlightJson(text), lines.length);
    pane.classList.add('has-lines');
  }
}

function markTabHasData(tabName, hasData) {
  const btn = document.querySelector(`.tab-btn[data-tab="${tabName}"]`);
  if (btn) btn.classList.toggle('has-data', !!hasData);
}

function showRunStatus(stage, detail, state) {
  runStatusEl.hidden = false;
  runStatusEl.classList.remove('done', 'error');
  if (state) runStatusEl.classList.add(state);
  runStatusStage.textContent = STAGE_LABELS[stage] || stage || 'Running…';
  runStatusDetail.textContent = detail || STAGE_DETAIL[stage] || '';
}

function hideRunStatus() {
  runStatusEl.hidden = true;
  runStatusEl.classList.remove('done', 'error');
}

function activateTab(tabName) {
  document.querySelectorAll('.tab-btn').forEach((b) => {
    b.classList.remove('active');
    b.setAttribute('aria-selected', 'false');
  });
  document.querySelectorAll('.tab-pane-shell').forEach((s) => s.classList.remove('active'));
  const btn = document.querySelector(`.tab-btn[data-tab="${tabName}"]`);
  const shell = document.querySelector(`.tab-pane-shell[data-pane="${tabName}"]`);
  if (btn) {
    btn.classList.add('active');
    btn.setAttribute('aria-selected', 'true');
  }
  if (shell) shell.classList.add('active');
}

function resetPanes() {
  Object.entries(PANE_PLACEHOLDERS).forEach(([tab, msg]) => {
    const placeholder = tab === 'log'
      ? 'Run the pipeline to see the run log stream here.'
      : msg;
    setPaneContent(document.getElementById('pane-' + tab), placeholder, true);
    markTabHasData(tab, false);
  });
  activateTab('log');
}

// Tabs
document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', () => activateTab(btn.dataset.tab));
});

resetPanes();

// Pane copy / download actions
document.querySelectorAll('.pane-action[data-copy]').forEach((btn) => {
  btn.addEventListener('click', async () => {
    const tab = btn.dataset.copy;
    const text = paneRawText[tab];
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      btn.classList.add('copied');
      const label = btn.querySelector('.pane-action-label');
      if (label) {
        const orig = label.textContent;
        label.textContent = 'Copied!';
        setTimeout(() => {
          btn.classList.remove('copied');
          label.textContent = orig;
        }, 1500);
      }
    } catch (_) { /* clipboard unavailable */ }
  });
});

document.querySelectorAll('.pane-action[data-download]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const tab = btn.dataset.download;
    const text = paneRawText[tab];
    if (!text) return;
    const blob = new Blob([text], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = DL_NAMES[tab] || tab + '.json';
    a.click();
    URL.revokeObjectURL(url);
  });
});

function setStage(el, state) {
  el.classList.remove('active', 'done', 'waiting', 'error');
  if (!state) return;
  state.split(/\s+/).forEach((s) => el.classList.add(s));
}

function resetStages() {
  setStage(stage1, null);
  setStage(stage2, null);
  setStage(stage3, null);
}

// Map the orchestrator's current_stage/status onto the three stage dots.
function reflectStages(job) {
  const stage = job.current_stage;
  // clarify sits between ingest (done) and plan.
  const done = { ingest: 0, clarify: 1, plan: 1, coverage: 2, gate: 3, generate: 3, done: 3 }[stage] ?? 0;
  setStage(stage1, done >= 1 ? 'done' : (stage === 'ingest' ? 'active' : null));
  setStage(stage2, done >= 2 ? 'done' : (stage === 'plan' || stage === 'clarify' ? 'active' : null));
  if (job.awaiting_approval) {
    setStage(stage3, 'active waiting');
  } else if (job.status === 'approved' || job.status === 'approved_pending_generation' ||
             job.status === 'rejected' || done >= 3) {
    setStage(stage3, 'done');
  } else if (stage === 'coverage') {
    setStage(stage3, 'active');
  }
}

function buildSummary(spec, coverage) {
  if (!spec) return '';
  const routes = (spec.routes || []).map((r) => r.path).join(', ') || '—';
  const lines = [
    `module        ${spec.module_name || '—'}`,
    `sections      ${(spec.sections || []).length}`,
    `data mappings ${(spec.data_mappings || []).length}`,
    `routes        ${routes}`,
  ];
  if (coverage && coverage.counts) {
    const c = coverage.counts;
    lines.push(`coverage      direct ${c.direct || 0} · adapter ${c.adapter || 0} · no_source ${c.no_source || 0}`);
  }
  if (spec.open_questions && spec.open_questions.length) {
    lines.push('open questions:');
    spec.open_questions.forEach((q) => lines.push('  - ' + q));
  }
  return lines.join('\n');
}

let clarifyRendered = false;

function fillSelect(sel, options, placeholder) {
  sel.innerHTML = '';
  if (placeholder) {
    const o = document.createElement('option');
    o.value = '';
    o.textContent = placeholder;
    sel.appendChild(o);
  }
  (options || []).forEach((opt) => {
    const o = document.createElement('option');
    o.value = opt.value;
    o.textContent = opt.label;
    sel.appendChild(o);
  });
}

function fillRadios(container, name, options, defaultValue) {
  container.innerHTML = '';
  (options || []).forEach((opt, i) => {
    const checked = defaultValue ? opt.value === defaultValue : i === 0;
    const label = document.createElement('label');
    label.className = 'clarify-radio' + (checked ? ' checked' : '');
    label.innerHTML =
      `<input type="radio" name="${name}" value="${opt.value}" ${checked ? 'checked' : ''}>` +
      `<span>${opt.label}</span>`;
    container.appendChild(label);
  });
  container.addEventListener('change', () => {
    container.querySelectorAll('.clarify-radio').forEach((el) => {
      el.classList.toggle('checked', el.querySelector('input').checked);
    });
  });
}

function radioValue(container, fallback) {
  const checked = container.querySelector('input:checked');
  return checked ? checked.value : fallback;
}

function showClarify(options) {
  if (clarifyRendered) { clarifyOverlay.hidden = false; return; }
  const opts = options || {};
  fillSelect(clModule, opts.modules, 'Auto — from my instruction');
  fillSelect(clReference, opts.reference_pages, 'Auto — from my instruction');
  fillRadios(clApiMode, 'cl-api', opts.api_modes || [
    { value: 'mock', label: 'Mock data / placeholders for now' },
    { value: 'live', label: 'Wire to the backend APIs now' },
  ], 'mock');
  fillRadios(clDepth, 'cl-depth', opts.functional_depths || [
    { value: 'ui_only', label: 'UI implementation only' },
    { value: 'functional', label: 'Fully functional' },
  ], 'functional');
  clarifyRendered = true;
  clarifyOverlay.hidden = false;
}

function hideClarify() {
  clarifyOverlay.hidden = true;
}

async function submitClarify() {
  clarifyError.hidden = true;
  const answers = {
    target_module: clModule.value || '',
    reference_page: clReference.value || '',
    api_mode: radioValue(clApiMode, 'mock'),
    functional_depth: radioValue(clDepth, 'functional'),
    module_rules: clRules.value.trim(),
  };
  clarifySubmit.disabled = true;
  try {
    const res = await fetch(`/api/jobs/${currentJobId}/clarify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(answers),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      clarifyError.hidden = false;
      clarifyError.textContent = (err.detail || err.error || 'Failed to submit') + ` (${res.status})`;
      clarifySubmit.disabled = false;
      return;
    }
  } catch (err) {
    clarifyError.hidden = false;
    clarifyError.textContent = 'Failed to submit: ' + err.message;
    clarifySubmit.disabled = false;
    return;
  }
  hideClarify();
  clarifySubmit.disabled = false;
  showRunStatus('plan', 'Planning the module from your answers…', null);
  pollTimer = setTimeout(pollJob, 800);
}

clarifySubmit.addEventListener('click', submitClarify);

function renderGate(coverage) {
  const counts = (coverage && coverage.counts) || {};
  const blocked = coverage && coverage.requires_human_approval;
  gateTitle.textContent = blocked
    ? 'Coverage review — unresolved gaps. Approve only to proceed with them mocked / out of scope.'
    : 'Coverage review — approve to proceed to code generation.';

  gateVerdicts.innerHTML = `
    <span class="verdict direct">direct ${counts.direct || 0}</span>
    <span class="verdict adapter">adapter ${counts.adapter || 0}</span>
    <span class="verdict no_source">no_source ${counts.no_source || 0}</span>`;

  const gaps = (coverage && coverage.gaps) || [];
  if (gaps.length) {
    gateGaps.hidden = false;
    gateGaps.innerHTML = '<strong>Unresolved gaps (no backing endpoint):</strong>' +
      gaps.map((g) => `<div class="gap">• ${g.entity}.${g.field} — ${g.description || 'no source'}</div>`).join('');
  } else {
    gateGaps.hidden = true;
    gateGaps.innerHTML = '';
  }

  gateEl.hidden = false;
  reviseBox.hidden = true;
}

function hideGate() {
  gateEl.hidden = true;
  reviseBox.hidden = true;
}

function setGateButtonsDisabled(disabled) {
  [approveBtn, reviseBtn, rejectBtn, reviseSubmit].forEach((b) => { b.disabled = disabled; });
}

function renderArtifacts(job) {
  const a = job.artifacts || {};
  if (a.context_bundle) {
    setPaneContent(paneBundle, JSON.stringify(a.context_bundle, null, 2), false);
    markTabHasData('bundle', true);
  }
  if (a.module_spec) {
    setPaneContent(paneSpec, JSON.stringify(a.module_spec, null, 2), false);
    markTabHasData('spec', true);
  }
  if (a.coverage_report) {
    setPaneContent(paneCoverage, JSON.stringify(a.coverage_report, null, 2), false);
    markTabHasData('coverage', true);
  }
  if (a.validation_report) {
    setPaneContent(paneValidation, JSON.stringify(a.validation_report, null, 2), false);
    markTabHasData('validation', true);
  }
  const logText = (job.log || []).join('\n');
  if (logText) {
    setPaneContent(paneLog, logText, false);
    markTabHasData('log', true);
  }

  if (a.module_spec) {
    summaryEl.hidden = false;
    summaryEl.textContent = buildSummary(a.module_spec, a.coverage_report);
  }

  // Client-side downloads of the JSON artifacts produced so far.
  const links = [];
  const dl = (obj, name) => {
    const blob = new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    links.push(`<a href="${url}" download="${name}">${name} ↓</a>`);
  };
  if (a.context_bundle) dl(a.context_bundle, 'context_bundle.json');
  if (a.module_spec) dl(a.module_spec, 'module_spec.json');
  if (a.coverage_report) dl(a.coverage_report, 'coverage_report.json');
  if (a.validation_report) dl(a.validation_report, 'validation_report.json');
  downloadsEl.innerHTML = links.join('');
}

function fmtTime(epochSeconds) {
  if (!epochSeconds) return '';
  const d = new Date(epochSeconds * 1000);
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function renderTokenUsage(usage) {
  if (!tokenUsageEl) return;
  const t = (usage && usage.totals) || {};
  const calls = (usage && usage.calls) || [];
  if (!calls.length) {
    tokenUsageEl.hidden = true;
    tokenUsageEl.innerHTML = '';
    return;
  }
  tokenUsageEl.hidden = false;
  const tok = (t.total_tokens || 0).toLocaleString();
  const cost = (t.cost_usd || 0).toFixed(4);
  const ms = t.latency_ms || 0;
  const secs = Math.round(ms / 1000);
  const dur = secs >= 60 ? `${Math.floor(secs / 60)}m ${secs % 60}s` : `${secs}s`;
  const byStage = usage.by_stage || {};
  const stageRows = Object.entries(byStage).map(([st, b]) =>
    `<tr><td>${st}</td><td>${(b.call_count || 0)}</td>` +
    `<td>${(b.total_tokens || 0).toLocaleString()}</td>` +
    `<td>$${(b.cost_usd || 0).toFixed(4)}</td>` +
    `<td>${Math.round((b.latency_ms || 0) / 1000)}s</td></tr>`
  ).join('');
  tokenUsageEl.innerHTML =
    `<div class="token-usage-head">API usage this run</div>` +
    `<div class="token-usage-summary">${tok} tokens · ~$${cost} · ${dur} LLM time · ${t.call_count || 0} call(s)</div>` +
    (stageRows
      ? `<table class="token-usage-table"><thead><tr>` +
        `<th>Stage</th><th>Calls</th><th>Tokens</th><th>Est. cost</th><th>Time</th></tr></thead>` +
        `<tbody>${stageRows}</tbody></table>`
      : '');
}

function renderVersions(generations) {
  if (!generations || generations.length <= 1) {
    // With only one version there's nothing to navigate between yet.
    versionsEl.hidden = generations.length === 0;
    if (generations.length === 0) { versionsEl.innerHTML = ''; return; }
  }
  versionsEl.hidden = false;
  const latest = generations.length;
  const chips = generations.map((g) => {
    const isLatest = g.version === latest;
    const label = `v${g.version}${isLatest ? ' (latest)' : ''}`;
    const fb = (g.meta && g.meta.feedback) ? ` — ${g.meta.feedback}` : '';
    const title = `${fmtTime(g.created_at)}${fb}`;
    return `<a class="version-chip${isLatest ? ' latest' : ''}" href="${g.url}" target="_blank" rel="noopener" title="${title.replace(/"/g, '&quot;')}">${label}</a>`;
  }).join('');
  versionsEl.innerHTML = `<div class="versions-head">Versions (${generations.length}) — click to open</div>` +
    `<div class="version-chips">${chips}</div>`;
}

async function submitRegenerate() {
  if (!currentJobId) return;
  regenSubmit.disabled = true;
  regenToggle.disabled = true;
  modifyToggle.disabled = true;
  showRunStatus('generate', 'Generating a fresh variation from scratch…', null);
  try {
    const res = await fetch(`/api/jobs/${currentJobId}/regenerate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ feedback: '' }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      showRunStatus('done', (err.detail || err.error || 'Regenerate failed') + ` (${res.status})`, 'error');
      regenSubmit.disabled = false;
      regenToggle.disabled = false;
      modifyToggle.disabled = false;
      return;
    }
  } catch (err) {
    showRunStatus('done', 'Regenerate failed: ' + err.message, 'error');
    regenSubmit.disabled = false;
    regenToggle.disabled = false;
    modifyToggle.disabled = false;
    return;
  }
  regenBox.hidden = true;
  lastAutoOpenedJob = null;
  submitBtn.querySelector('.run-btn-label').textContent = 'Working…';
  setSubmitLoading(true);
  pollTimer = setTimeout(pollJob, 800);
}

function resetModifyScreenshot() {
  if (modifyScreenshot) modifyScreenshot.value = '';
  if (modifyScreenshotPreview) {
    modifyScreenshotPreview.hidden = true;
    modifyScreenshotPreview.src = '';
  }
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = reader.result || '';
      const comma = String(dataUrl).indexOf(',');
      resolve({
        b64: comma >= 0 ? String(dataUrl).slice(comma + 1) : String(dataUrl),
        type: file.type || 'image/png',
      });
    };
    reader.onerror = () => reject(reader.error || new Error('Failed to read file'));
    reader.readAsDataURL(file);
  });
}

if (modifyScreenshot) {
  modifyScreenshot.addEventListener('change', () => {
    const file = modifyScreenshot.files && modifyScreenshot.files[0];
    if (!file) {
      resetModifyScreenshot();
      return;
    }
    const url = URL.createObjectURL(file);
    modifyScreenshotPreview.src = url;
    modifyScreenshotPreview.hidden = false;
    modifyScreenshotPreview.onload = () => URL.revokeObjectURL(url);
  });
}

async function submitModify() {
  if (!currentJobId) return;
  const instructions = modifyText.value.trim();
  const file = modifyScreenshot && modifyScreenshot.files && modifyScreenshot.files[0];
  if (!instructions && !file) {
    modifyText.focus();
    return;
  }
  modifySubmit.disabled = true;
  modifyToggle.disabled = true;
  regenToggle.disabled = true;
  const statusMsg = file
    ? 'Comparing screenshots and patching the page…'
    : 'Patching the page from your instructions…';
  showRunStatus('generate', statusMsg, null);
  const payload = { instructions };
  try {
    if (file) {
      const img = await readFileAsBase64(file);
      payload.reference_image_b64 = img.b64;
      payload.reference_image_type = img.type;
    }
    const res = await fetch(`/api/jobs/${currentJobId}/modify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      showRunStatus('done', (err.detail || err.error || 'Modify failed') + ` (${res.status})`, 'error');
      modifySubmit.disabled = false;
      modifyToggle.disabled = false;
      regenToggle.disabled = false;
      return;
    }
  } catch (err) {
    showRunStatus('done', 'Modify failed: ' + err.message, 'error');
    modifySubmit.disabled = false;
    modifyToggle.disabled = false;
    regenToggle.disabled = false;
    return;
  }
  modifyBox.hidden = true;
  modifyText.value = '';
  resetModifyScreenshot();
  lastAutoOpenedJob = null;
  submitBtn.querySelector('.run-btn-label').textContent = 'Working…';
  setSubmitLoading(true);
  pollTimer = setTimeout(pollJob, 800);
}

regenToggle.addEventListener('click', () => {
  regenBox.hidden = !regenBox.hidden;
  if (!regenBox.hidden) modifyBox.hidden = true;
});
regenSubmit.addEventListener('click', submitRegenerate);
modifyToggle.addEventListener('click', () => {
  modifyBox.hidden = !modifyBox.hidden;
  if (!modifyBox.hidden) regenBox.hidden = true;
});
modifySubmit.addEventListener('click', submitModify);

// History drawer
async function openHistory() {
  historyOverlay.hidden = false;
  historyList.innerHTML = '<p class="history-empty">Loading…</p>';
  let runs = [];
  try {
    const data = await (await fetch('/api/history')).json();
    runs = data.runs || [];
  } catch (e) {
    historyList.innerHTML = '<p class="history-empty">Could not load history.</p>';
    return;
  }
  if (!runs.length) {
    historyList.innerHTML = '<p class="history-empty">No past generations yet.</p>';
    return;
  }
  historyList.innerHTML = runs.map((r) => {
    const vcount = r.version_count || 1;
    return `<div class="history-item" data-url="${r.preview_url || ''}">
      <div class="history-item-name">${r.module_name || r.run_id}</div>
      <div class="history-item-meta">${r.run_id} · ${fmtTime(r.updated_at)}</div>
      <span class="history-item-versions">${vcount} version${vcount === 1 ? '' : 's'}</span>
    </div>`;
  }).join('');
  historyList.querySelectorAll('.history-item').forEach((el) => {
    el.addEventListener('click', () => {
      const url = el.dataset.url;
      if (url) window.open(url, '_blank', 'noopener');
    });
  });
}
function closeHistory() { historyOverlay.hidden = true; }
historyBtn.addEventListener('click', openHistory);
historyClose.addEventListener('click', closeHistory);
historyOverlay.addEventListener('click', (e) => { if (e.target === historyOverlay) closeHistory(); });

function renderDelivery(job) {
  const urls = job.artifact_urls || {};
  const delivery = job.delivery;
  const gen = (job.artifacts || {}).generation || {};
  const previewReady = Boolean(job.preview_url) ||
    gen.status === 'html_generated' || gen.status === 'html_fallback' ||
    gen.status === 'jsx_generated' || gen.status === 'jsx_fallback';

  if (job.status === 'generation_unavailable') {
    deliveryEl.hidden = false;
    deliveryInfo.innerHTML =
      '<span class="warn-text">Generation was skipped — set an LLM API key on the server.</span>';
    previewBtn.hidden = true;
    return;
  }

  if (!delivery && job.status !== 'validation_failed') { deliveryEl.hidden = true; return; }

  deliveryEl.hidden = false;
  const parts = [];
  const dls = [];

  if (previewReady) {
    const previewUrl = job.preview_url || (delivery && delivery.preview_html_path
      ? `/outputs/${job.run_id}/preview/index.html`
      : null);
    previewFrame.hidden = true;
    previewFrame.src = 'about:blank';
    if (previewUrl) {
      parts.push('Page generated and ready.');
      previewBtn.hidden = false;
      previewBtn.textContent = 'Open preview in new window ↗';
      previewBtn.disabled = false;
      previewBtn.dataset.previewUrl = previewUrl;
      modifyToggle.hidden = false;
      regenToggle.hidden = false;
      if (lastAutoOpenedJob !== job.job_id && job.status === 'done') {
        lastAutoOpenedJob = job.job_id;
        window.open(previewUrl, '_blank', 'noopener');
      }
      dls.push(`<a href="${previewUrl}" target="_blank" rel="noopener">latest preview ↗</a>`);
    }
    if (gen.status === 'html_fallback' || gen.status === 'jsx_fallback') {
      parts.push('<span class="warn-text">Preview is structural only (LLM generation failed). ' +
                 'Check API key / quota, then use Modify or run again.</span>');
    }
    renderVersions(job.generations || []);
  } else if (delivery) {
    previewBtn.hidden = false;
    parts.push(`${delivery.file_count} file(s) in the module diff.`);
    if (urls.zip) dls.push(`<a href="${urls.zip}" download>module.zip ↓</a>`);
    if (urls.patch) dls.push(`<a href="${urls.patch}" download>module.patch ↓</a>`);
    if (urls.pr) {
      if (urls.pr.created) dls.push(`<a href="${urls.pr.url}" target="_blank">Pull Request ↗</a>`);
      else parts.push(`PR not opened: ${urls.pr.reason}`);
    }
  }

  if (job.status === 'validation_failed') {
    parts.push('Validation failed after retries — needs a human. See validation_report.');
  }
  deliveryInfo.innerHTML = parts.join('<br>') +
    (dls.length ? `<div class="downloads">${dls.join('')}</div>` : '');
}

let previewPollTimer = null;
async function openPreview() {
  if (!currentJobId) return;
  // MVP HTML preview: open the static page directly in a new window.
  const directUrl = previewBtn.dataset.previewUrl;
  if (directUrl) {
    window.open(directUrl, '_blank', 'noopener');
    return;
  }
  previewBtn.disabled = true;
  previewStatus.textContent = 'starting…';
  try {
    await fetch(`/api/jobs/${currentJobId}/preview`, { method: 'POST' });
  } catch (err) {
    previewStatus.textContent = 'failed: ' + err.message;
    previewBtn.disabled = false;
    return;
  }
  const poll = async () => {
    let info;
    try {
      info = await (await fetch(`/api/jobs/${currentJobId}/preview`)).json();
    } catch (e) { info = { status: 'error' }; }
    previewStatus.textContent = info.status + (info.reason ? ` — ${info.reason}` : '');
    if (info.url) {
      previewFrame.hidden = false;
      previewFrame.src = info.url;
      previewBtn.disabled = false;
      return;
    }
    if (info.status === 'starting') {
      previewPollTimer = setTimeout(poll, 2000);
    } else {
      previewBtn.disabled = false;
    }
  };
  previewPollTimer = setTimeout(poll, 1000);
}
previewBtn.addEventListener('click', openPreview);

function setSubmitLoading(loading) {
  submitBtn.classList.toggle('is-loading', loading);
  if (loading) {
    submitBtn.disabled = true;
  } else {
    submitBtn.querySelector('.run-btn-label').textContent = 'Run pipeline';
    updateFormReady();
  }
}

function finish(msg, isError) {
  setSubmitLoading(false);
  if (msg) {
    formError.hidden = false;
    formError.textContent = msg;
    if (isError) {
      showRunStatus('done', msg, 'error');
      activateTab('log');
    } else {
      showRunStatus('done', msg, 'done');
    }
  }
}

async function pollJob() {
  if (!currentJobId) return;
  let job;
  try {
    const res = await fetch(`/api/jobs/${currentJobId}`);
    job = await res.json();
  } catch (err) {
    finish('Polling failed: ' + err.message, true);
    return;
  }

  reflectStages(job);
  renderArtifacts(job);
  renderTokenUsage(job.token_usage);

  if (job.status === 'regenerating') {
    showRunStatus('generate', 'Generating a fresh variation…', null);
  } else if (job.status === 'modifying') {
    showRunStatus('generate', 'Applying edits (vision + patch)…', null);
  } else {
    const stage = job.awaiting_approval ? 'gate' : (job.current_stage || 'ingest');
    const detail = job.awaiting_approval
      ? 'Review coverage verdicts below, then approve, revise, or reject.'
      : (STAGE_DETAIL[stage] || `Status: ${job.status}`);
    showRunStatus(stage, detail, null);
  }

  if (job.status === 'error') {
    hideGate();
    hideClarify();
    return finish(job.error || 'Pipeline failed — see the run log.', true);
  }

  // Clarifying-questions gate (after ingest, before planning).
  if (job.awaiting_clarification && !job.running) {
    showClarify(job.clarification_options);
    showRunStatus('clarify', 'Answer a few questions so the page matches your codebase.', null);
    return finish(null);
  }

  // Only treat as a real gate pause when the job is actually waiting (not
  // mid-generation). Guards against a stale awaiting flag freezing the UI.
  if (job.awaiting_approval && !job.running) {
    renderGate(job.artifacts && job.artifacts.coverage_report);
    setGateButtonsDisabled(false);
    if (job.artifacts && job.artifacts.coverage_report) activateTab('coverage');
    return finish(null);
  }

  hideGate();

  if (job.status === 'rejected') {
    return finish('Run rejected at the coverage gate.', false);
  }
  if (job.status === 'generation_unavailable') {
    renderDelivery(job);
    showRunStatus('done', 'Stages 1–3 complete. Code generation is unavailable on this server.', 'done');
    return finish(null);
  }
  if (job.status === 'validation_failed') {
    renderDelivery(job);
    activateTab('validation');
    return finish('Validation failed after retries — see validation_report.', true);
  }
  if (job.status === 'done') {
    renderDelivery(job);
    modifySubmit.disabled = false;
    modifyToggle.disabled = false;
    regenSubmit.disabled = false;
    regenToggle.disabled = false;
    const gen = (job.artifacts || {}).generation || {};
    const isPreview = gen.status === 'html_generated' || gen.status === 'html_fallback' ||
      gen.status === 'jsx_generated' || gen.status === 'jsx_fallback' || Boolean(job.preview_url);
    const doneMsg = isPreview
      ? 'Preview ready — use Modify to refine or New variation for a fresh layout.'
      : 'Pipeline finished successfully.';
    showRunStatus('done', doneMsg, 'done');
    return finish(null);
  }

  // Auto-focus the most relevant tab as artifacts arrive
  const a = job.artifacts || {};
  if (a.coverage_report) activateTab('coverage');
  else if (a.module_spec) activateTab('spec');
  else if (a.context_bundle) activateTab('bundle');
  else activateTab('log');

  // still running (ingest/plan/coverage/generate/validate/deliver) — keep polling
  pollTimer = setTimeout(pollJob, 1500);
}

async function resolveGate(action, text) {
  setGateButtonsDisabled(true);
  try {
    const opts = { method: 'POST', headers: { 'Content-Type': 'application/json' } };
    if (action === 'revise') opts.body = JSON.stringify({ text: text || '' });
    const res = await fetch(`/api/jobs/${currentJobId}/${action}`, opts);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      finish((err.detail || err.error || 'Gate action failed') + ` (${res.status})`, true);
      setGateButtonsDisabled(false);
      return;
    }
  } catch (err) {
    finish('Gate action failed: ' + err.message, true);
    setGateButtonsDisabled(false);
    return;
  }
  hideGate();
  submitBtn.querySelector('.run-btn-label').textContent = 'Working…';
  setSubmitLoading(true);
  pollTimer = setTimeout(pollJob, 800);
}

approveBtn.addEventListener('click', () => resolveGate('approve'));
rejectBtn.addEventListener('click', () => resolveGate('reject'));
reviseBtn.addEventListener('click', () => { reviseBox.hidden = !reviseBox.hidden; });
reviseSubmit.addEventListener('click', () => {
  const text = reviseText.value.trim();
  if (!text) { reviseText.focus(); return; }
  resolveGate('revise', text);
});

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  formError.hidden = true;

  if (!descriptionTextarea.value.trim()) {
    formError.hidden = false;
    formError.textContent = 'Module description is required — type it or upload a .txt/.md file.';
    return;
  }

  if (pollTimer) clearTimeout(pollTimer);
  if (previewPollTimer) clearTimeout(previewPollTimer);
  currentJobId = null;

  submitBtn.querySelector('.run-btn-label').textContent = 'Running…';
  setSubmitLoading(true);

  summaryEl.hidden = true;
  hideGate();
  hideClarify();
  clarifyRendered = false;
  deliveryEl.hidden = true;
  modifyToggle.hidden = true;
  modifyBox.hidden = true;
  modifyText.value = '';
  resetModifyScreenshot();
  regenToggle.hidden = true;
  regenBox.hidden = true;
  versionsEl.hidden = true;
  versionsEl.innerHTML = '';
  if (tokenUsageEl) { tokenUsageEl.hidden = true; tokenUsageEl.innerHTML = ''; }
  previewFrame.hidden = true;
  previewFrame.src = 'about:blank';
  previewStatus.textContent = '';
  delete previewBtn.dataset.previewUrl;
  previewBtn.textContent = 'Open preview';
  lastAutoOpenedJob = null;
  downloadsEl.innerHTML = '';
  resetPanes();
  resetStages();
  setStage(stage1, 'active');
  showRunStatus('ingest', 'Uploading inputs and starting pipeline…', null);

  const formData = new FormData(form);
  if (!document.getElementById('heuristic').checked) formData.delete('heuristic');

  try {
    const res = await fetch('/api/jobs', { method: 'POST', body: formData });
    const data = await res.json();
    if (!res.ok || !data.job_id) {
      return finish(data.error || 'Failed to start job.', true);
    }
    currentJobId = data.job_id;
    pollTimer = setTimeout(pollJob, 800);
  } catch (err) {
    finish('Request failed: ' + err.message, true);
  }
});
