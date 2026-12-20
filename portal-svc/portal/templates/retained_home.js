const byId = id => document.getElementById(id);
const node = Object.fromEntries([
  'researchForm', 'question', 'ask', 'deep', 'advanced', 'sourceScope', 'seedField', 'seedUrls',
  'hostField', 'allowedHosts', 'scopeSummary', 'admissionStatus', 'retryAdmission', 'result',
  'resultTitle', 'resultMetadata', 'progress', 'cancelRun', 'answer', 'resultActions', 'copy',
  'download', 'again', 'actionStatus', 'manualCopy', 'sourceSection', 'sources', 'deleteRun',
  'historyTitle', 'historyStatus', 'history', 'moreHistory', 'clearHistory', 'suggestionsSection', 'suggestions',
  'confirm', 'confirmText'
].map(id => [id, byId(id)]));
const labels = {ask: 'Ask', deep: 'Deep Research'};
const phases = {accepted: 'Research queued.', running: 'Research in progress.',
  cancel_requested: 'Cancellation requested.', failed: 'Research failed.', cancelled: 'Research cancelled.'};
const pause = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const pollIntervals = {
  ask: [120, 250, 500, 900, 1500],
  deep: [350, 700, 1400, 2500, 5000],
  default: [200, 400, 800, 1600, 3200]
};
const historyItems = new Map();
let historyVersion = 0;
let nextPage;
let operations;
let selection;
let admitting = false;
let retryIntent;

function portalTiming(stage, runId, time = performance.now()) {
  window.dispatchEvent(new CustomEvent('groktocrawl:portal-timing', {detail: {stage, runId, time}}));
}

function markAnswerPaint(view) {
  // A second frame gives the browser a rendering opportunity after the DOM update.
  if (view.answerPaintPending) return;
  view.answerPaintPending = true;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    view.answerPaintPending = false;
    if (selection !== view || document.visibilityState !== 'visible') return;
    if (!view.firstPaint && (node.answer.textContent.trim() || node.sources.children.length)) {
      view.firstPaint = true;
      portalTiming('first_content', view.id);
    }
    if (!view.usablePaint && node.answer.textContent.trim() && !node.resultActions.hidden && !node.copy.disabled) {
      view.usablePaint = true;
      portalTiming('usable_answer', view.id);
    }
  }));
}

function enabled(profile) {
  return operations?.runs?.profiles?.[profile]?.available === true;
}

function scopeModes() {
  return operations?.runs?.profiles?.deep?.source_scope_modes ?? ['open'];
}

function updateScope() {
  const mode = node.sourceScope.value;
  node.seedField.hidden = mode === 'open';
  node.hostField.hidden = mode !== 'allowlist';
  node.scopeSummary.hidden = mode === 'open';
  const seeds = entries(node.seedUrls.value);
  const hosts = entries(node.allowedHosts.value);
  const description = mode === 'seeds_only' ? 'Seed URLs only' : 'Allowed hosts';
  node.scopeSummary.textContent = description + (hosts.length && mode === 'allowlist'
    ? ' · ' + hosts.join(', ') : '') + (seeds.length ? ' · ' + seeds.join(', ') : '');
}

function setAdmissionControls() {
  for (const profile of Object.keys(labels)) {
    const legacy = legacyAvailable(profile);
    node[profile].disabled = admitting || (!enabled(profile) && !legacy);
    node[profile].textContent = labels[profile] + (legacy ? ' without saving' : '');
  }
  node.retryAdmission.hidden = !retryIntent;
  node.retryAdmission.disabled = admitting;
  if (selection?.presentation) {
    node.again.hidden = !enabled(selection.presentation.profile);
    node.again.disabled = admitting;
  }
}

async function loadCapabilities() {
  try {
    const data = await request('/capabilities');
    operations = data.operations;
    node.advanced.hidden = (!enabled('deep') || !scopeModes().some(mode => mode !== 'open'))
      && node.sourceScope.value === 'open';
    for (const option of node.sourceScope.options) option.disabled = !scopeModes().includes(option.value);
    node.admissionStatus.textContent = Object.keys(labels).some(profile => enabled(profile) || legacyAvailable(profile))
      ? '' : 'New retained research is unavailable.';
  } catch (error) {
    node.admissionStatus.textContent = error.message;
  }
  setAdmissionControls();
}

function entries(value) {
  return value.split('\n').map(line => line.trim()).filter(Boolean);
}

function sourceScope(profile) {
  const mode = node.sourceScope.value;
  if (mode === 'open') return null;
  if (profile !== 'deep') throw new Error('Choose Deep Research or select Open discovery for Ask.');
  if (!scopeModes().includes(mode)) throw new Error('This source selection is unavailable.');
  const seeds = entries(node.seedUrls.value);
  const hosts = entries(node.allowedHosts.value);
  if (seeds.some(url => !httpUrl(url))) throw new Error('Enter complete HTTP or HTTPS seed URLs.');
  if (mode === 'seeds_only' && !seeds.length) throw new Error('Enter at least one seed URL.');
  if (mode === 'allowlist' && !hosts.length) throw new Error('Enter at least one allowed host.');
  return {mode, ...(seeds.length ? {seed_urls: seeds} : {}),
    ...(mode === 'allowlist' ? {allowed_hosts: hosts} : {})};
}

function submit(profile, objective, scope) {
  if (!objective || admitting) return;
  if (!enabled(profile)) {
    node.admissionStatus.textContent = 'This retained research mode is unavailable.';
    return;
  }
  const body = {objective, profile, ...(scope ? {source_scope: scope} : {})};
  admit({body, key: makeKey()});
}

async function admit(intent) {
  if (admitting) return;
  const submittedAt = performance.now();
  const previous = selection;
  admitting = true;
  retryIntent = undefined;
  setAdmissionControls();
  node.admissionStatus.textContent = 'Submitting research…';
  try {
    const run = await request('/runs', {method: 'POST', ...intent});
    if (!validId(run.run_id)) throw new Error('The response did not identify the new run.');
    portalTiming('submit', run.run_id, submittedAt);
    portalTiming('admitted', run.run_id);
    node.admissionStatus.textContent = '';
    if (previous === selection) selectRun(run.run_id, {fresh: true, focus: true, objective: intent.body.objective, profile: intent.body.profile});
    // Direct Ask refreshes history on publication. Avoid a competing
    // workspace query between admission and the first visible answer.
    if (selection?.id !== run.run_id || !selection.direct) loadHistory();
  } catch (error) {
    if (error.status === 503 && error.message === 'Retained research profile unavailable') {
      await loadCapabilities();
      node.admissionStatus.textContent = 'This retained research mode is unavailable.';
      return;
    }
    const uncertain = !error.status || error.status >= 500;
    if (uncertain) retryIntent = intent;
    node.admissionStatus.textContent = uncertain
      ? 'Could not confirm submission. Retry to recover the same run.' : error.message;
  } finally {
    admitting = false;
    setAdmissionControls();
  }
}

function changeUrl(id) {
  const location = new URL(window.location.href);
  if (id) location.searchParams.set('run', id);
  else location.searchParams.delete('run');
  if (location.href !== window.location.href) window.history.pushState(null, '', location);
}

function selectRun(id, {fresh = false, remember = true, focus = false, objective = '', profile} = {}) {
  selection?.controller.abort();
  selection = undefined;
  for (const button of node.history.querySelectorAll('button')) {
    button.setAttribute('aria-current', String(button.dataset.runId === id));
  }
  node.result.hidden = !id;
  node.resultTitle.textContent = objective || 'Research';
  node.resultMetadata.textContent = '';
  node.answer.replaceChildren();
  node.sources.replaceChildren();
  node.manualCopy.value = '';
  node.download.disabled = false;
  node.download.title = 'Download research archive (.zip)';
  node.actionStatus.textContent = '';
  node.progress.textContent = id ? 'Opening research…' : '';
  for (const element of [node.resultActions, node.download, node.again, node.sourceSection, node.manualCopy, node.cancelRun, node.deleteRun]) {
    element.hidden = true;
  }
  if (remember) changeUrl(id);
  if (!id) return;
  if (focus) node.resultTitle.focus();
  const view = {id, profile, controller: new AbortController(), sequence: 0, poll: 0};
  selection = view;
  if (fresh && profile === 'ask' && operations?.runs?.profiles?.ask?.direct_stream === true) {
    view.direct = true;
    node.progress.textContent = 'Finding sources…';
    node.cancelRun.hidden = false;
    node.cancelRun.disabled = false;
    followAsk(view).catch(() => false).then(finished => {
      if (!finished && selection === view) {
        loadHistory();
        follow(view);
      }
    });
  } else {
    follow(view);
  }
}

function stamp(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

function showRun(view, item) {
  if (selection !== view) return;
  view.researchId = item.research_id;
  node.resultTitle.textContent = item.objective || node.resultTitle.textContent;
  node.resultMetadata.textContent = [labels[item.profile], stamp(item.admitted_at)].filter(Boolean).join(' · ');
  node.cancelRun.hidden = !item.actions?.cancel || !['accepted', 'running'].includes(item.state);
  node.cancelRun.disabled = view.cancelling === true;
  node.deleteRun.hidden = !terminal.has(item.state) || !validId(item.research_id);
  if (item.presentation?.schema_version === 'portal-research-result/1'
      && item.presentation.run_id === view.id && item.state === 'completed') {
    view.saving = false;
    showPresentation(view, item.presentation);
    return;
  }
  if (view.saving) {
    node.cancelRun.hidden = true;
    node.progress.textContent = terminal.has(item.state)
      ? 'Answer not saved. Copy it now to keep it.' : 'Saving…';
    if (terminal.has(item.state)) node.download.hidden = true;
    return;
  }
  const phase = phases[item.state] || (item.state === 'completed'
    ? 'A retained answer is unavailable for this run.' : 'Waiting for research status.');
  const failure = typeof item.error?.detail === 'string' ? item.error.detail : item.error?.message;
  node.progress.textContent = item.state === 'failed' && typeof failure === 'string' ? phase + ' ' + failure
    : view.stage && item.state === 'running' ? phase + ' ' + view.stage : phase;
}

async function follow(view) {
  const signal = view.controller.signal;
  try {
    const workspace = '/workspace/' + view.id;
    let item = await request(workspace, {signal});
    while (selection === view) {
      showRun(view, item);
      if (terminal.has(item.state)) return;
      const replayStarted = performance.now();
      let ended = false;
      // Existing events can fill the first replay immediately. Open one more
      // wait with the new cursor, then pace status checks even on older agents.
      for (let attempt = 0; attempt < 2; attempt++) {
        const started = performance.now();
        const replay = await readProgress(view);
        if (selection !== view) return;
        if (replay.stage && item.state !== 'cancel_requested') {
          view.stage = replay.stage;
          node.progress.textContent = 'Research in progress. ' + replay.stage;
        }
        ended = replay.ended;
        if (ended || !replay.advanced || performance.now() - started >= replayWaitMs / 2) break;
      }
      if (ended) {
        item = await request(workspace, {signal});
        if (terminal.has(item.state)) {
          if (selection === view) loadHistory();
          continue;
        }
      }
      const intervals = pollIntervals[view.profile ?? item.profile] ?? pollIntervals.default;
      const interval = intervals[Math.min(view.poll++, intervals.length - 1)];
      const remaining = interval - (performance.now() - replayStarted);
      if (remaining > 0) await pause(remaining);
      if (signal.aborted) return;
      const status = await request('/runs/' + view.id, {signal});
      item = terminal.has(status.state) ? await request(workspace, {signal})
        : {...item, ...status};
      if (terminal.has(item.state) && selection === view) loadHistory();
    }
  } catch (error) {
    if (selection !== view) return;
    node.cancelRun.hidden = true;
    node.progress.textContent = error.message;
    if (!error.status || error.status >= 500) {
      await pause(2500);
      if (selection === view) follow(view);
    }
  }
}

function showPresentation(view, presentation) {
  view.presentation = presentation;
  node.resultTitle.textContent = presentation.objective;
  const verification = {citation_validated: 'Citations validated', source_reviewed: 'Sources reviewed',
    insufficient_evidence: 'Insufficient evidence'};
  node.resultMetadata.textContent = [
    labels[presentation.profile], stamp(presentation.completed_at), verification[presentation.verification],
    stamp(presentation.expires_at) && 'Expires ' + stamp(presentation.expires_at)
  ].filter(Boolean).join(' · ');
  node.progress.textContent = view.saving ? 'Saving…' : 'Saved';
  node.download.disabled = Boolean(view.saving);
  node.download.title = view.saving ? 'Available after saving' : 'Download research archive (.zip)';
  node.answer.replaceChildren(renderAnswer(presentation.answer_markdown, presentation.citations));
  node.resultActions.hidden = false;
  node.download.hidden = operations?.offline_exports?.available !== true
    || operations.offline_exports.scopes?.includes('whole_run') !== true;
  node.again.hidden = !enabled(presentation.profile);
  setAdmissionControls();
  const sources = presentation.sources.map((source, ordinal) => sourceRow(view, source, ordinal));
  node.sources.replaceChildren(...sources);
  node.sourceSection.hidden = !sources.length;
  if (!view.saving) {
    portalTiming('saved_ack', view.id);
    if (!node.download.hidden) portalTiming('zip_eligible', view.id);
  }
  markAnswerPaint(view);
}

function sourceRow(view, source, ordinal) {
  const row = document.createElement('li');
  const label = source.title || source.url || 'Source ' + (ordinal + 1);
  row.append(sourceLink(source.url, label));
  if (view.saving) return row;
  if (source.availability !== 'retained' || !validId(source.snapshot_id)) {
    row.append(' · Evidence unavailable');
    return row;
  }
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'View captured evidence';
  const text = document.createElement('pre');
  details.append(summary, text);
  details.addEventListener('toggle', async () => {
    if (!details.open || details.dataset.loaded) return;
    details.dataset.loaded = 'true';
    text.textContent = 'Loading evidence…';
    const path = '/research/' + view.researchId + '/evidence/' + source.snapshot_id;
    try {
      const evidence = await request(path, {signal: view.controller.signal});
      if (selection === view) text.textContent = evidence.body;
    } catch (error) {
      if (selection === view) text.textContent = error.message;
      delete details.dataset.loaded;
    }
  });
  row.append(details);
  return row;
}

function historyPage(offset = 0, runOffset = 0) {
  return '/workspace?' + new URLSearchParams({offset, run_offset: runOffset, limit: 25});
}

async function loadHistory(more = false) {
  const version = ++historyVersion;
  node.historyStatus.textContent = 'Loading recent research…';
  node.moreHistory.disabled = true;
  try {
    const data = await request(more && nextPage ? historyPage(...nextPage) : historyPage());
    if (version !== historyVersion) return;
    if (!more) historyItems.clear();
    for (const item of data.items) if (validId(item.run_id)) historyItems.set(item.run_id, item);
    const items = [...historyItems.values()].sort((a, b) => (b.completed_at || b.admitted_at || '')
      .localeCompare(a.completed_at || a.admitted_at || ''));
    node.history.replaceChildren(...items.map(historyRow));
    node.historyStatus.textContent = items.length ? '' : 'No recent research.';
    nextPage = data.next_offset == null && data.next_run_offset == null ? undefined
      : [data.next_offset ?? 100000, data.next_run_offset ?? 100000];
    node.moreHistory.hidden = !nextPage;
    node.clearHistory.hidden = !items.some(item => validId(item.research_id));
  } catch (error) {
    if (version === historyVersion) node.historyStatus.textContent = error.message;
  } finally {
    if (version === historyVersion) node.moreHistory.disabled = false;
  }
}

function historyRow(item) {
  const row = document.createElement('li');
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = item.objective;
  button.dataset.runId = item.run_id;
  button.setAttribute('aria-current', String(selection?.id === item.run_id));
  const metadata = document.createElement('span');
  metadata.className = 'metadata';
  metadata.textContent = [labels[item.profile], stamp(item.completed_at || item.admitted_at),
    phases[item.state]?.replace(/\.$/, '')].filter(Boolean).join(' · ');
  if (metadata.textContent) button.append(document.createElement('br'), metadata);
  button.addEventListener('click', () => selectRun(item.run_id, {focus: true, objective: item.objective, profile: item.profile}));
  row.append(button);
  return row;
}

function loadSuggestions() {
  try {
    const saved = JSON.parse(localStorage.getItem('groktocrawl_recent') || '[]');
    if (!Array.isArray(saved)) return;
    for (const objective of saved.filter(value => typeof value === 'string').slice(0, 10)) {
      const row = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = objective;
      button.addEventListener('click', () => {
        node.question.value = objective;
        node.question.focus();
      });
      row.append(button);
      node.suggestions.append(row);
    }
    node.suggestionsSection.hidden = !node.suggestions.children.length;
  } catch {
    // Suggestions are optional when browser storage is unavailable.
  }
}

async function cancel() {
  const view = selection;
  if (!view || view.cancelling) return;
  view.cancelling = true;
  node.cancelRun.disabled = true;
  try {
    const status = await request('/runs/' + view.id + '/cancel', {
      method: 'POST', signal: view.controller.signal
    });
    if (selection === view) node.progress.textContent = phases[status.state] || 'Cancellation status pending.';
  } catch (error) {
    if (selection === view) {
      node.progress.textContent = error.message;
      node.cancelRun.disabled = false;
      view.cancelling = false;
    }
  }
}

function confirmDelete(ids) {
  if (!ids.length) return;
  node.confirmText.textContent = ids.length === 1
    ? 'Delete this research and its saved evidence from your history?'
    : 'Delete the ' + ids.length + ' listed research records and their saved evidence from your history?';
  node.confirm.returnValue = 'cancel';
  node.confirm.addEventListener('close', async () => {
    if (node.confirm.returnValue !== 'delete') return;
    let failed = 0;
    for (const id of ids) {
      try {
        await request('/research/' + id, {method: 'DELETE'});
        if (selection?.researchId === id) selectRun(null);
      } catch (error) {
        if (error.status === 404 || error.status === 410) {
          if (selection?.researchId === id) selectRun(null);
        } else {
          failed++;
        }
      }
    }
    await loadHistory();
    node.historyTitle.focus();
    node.historyStatus.textContent = failed ? 'Some records could not be deleted.' : 'Research deleted.';
  }, {once: true});
  node.confirm.showModal();
}

node.researchForm.addEventListener('submit', event => {
  event.preventDefault();
  const profile = event.submitter?.value ?? 'ask';
  try {
    const objective = node.question.value.trim();
    const scope = sourceScope(profile);
    if (legacyAvailable(profile)) {
      if (scope) throw new Error('Choose Open discovery to use unsaved research.');
      runLegacy(profile, objective);
    } else {
      submit(profile, objective, scope);
    }
  } catch (error) {
    node.admissionStatus.textContent = error.message;
  }
});
for (const control of [node.sourceScope, node.seedUrls, node.allowedHosts]) {
  control.addEventListener('input', updateScope);
}
node.retryAdmission.addEventListener('click', () => retryIntent && admit(retryIntent));
node.cancelRun.addEventListener('click', cancel);
node.deleteRun.addEventListener('click', () => {
  if (validId(selection?.researchId)) confirmDelete([selection.researchId]);
});
node.moreHistory.addEventListener('click', () => loadHistory(true));
node.clearHistory.addEventListener('click', () => confirmDelete([...new Set([...historyItems.values()]
  .map(item => item.research_id).filter(id => validId(id)))]));
node.again.addEventListener('click', () => {
  const result = selection?.presentation;
  if (result) submit(result.profile, result.objective, result.source_scope);
});

function fromLocation() {
  const id = new URL(window.location.href).searchParams.get('run');
  selectRun(id && validId(id) ? id : null, {remember: false});
}
window.addEventListener('popstate', fromLocation);
loadSuggestions();
loadCapabilities().then(fromLocation);
loadHistory();
