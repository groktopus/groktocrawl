const byId = id => document.getElementById(id);
const node = Object.fromEntries([
  'researchForm', 'question', 'ask', 'deep', 'advanced', 'sourceScope', 'seedField', 'seedUrls',
  'hostField', 'allowedHosts', 'scopeSummary', 'admissionStatus', 'retryAdmission', 'result',
  'resultTitle', 'resultMetadata', 'progress', 'coverageNotice', 'cancelRun', 'answer', 'resultActions', 'copy',
  'download', 'again', 'actionStatus', 'manualCopy', 'sourceSection', 'sources', 'deleteRun',
  'historyTitle', 'historyStatus', 'history', 'moreHistory', 'clearHistory', 'suggestionsSection', 'suggestions',
  'confirm', 'confirmText', 'availability', 'availabilityReasons', 'refreshAvailability',
  'sessionSettings', 'sessionStatus', 'endSession', 'reportActions'
].map(id => [id, byId(id)]));
const labels = {ask: 'Ask', deep: 'Deep Research'};
const phases = {accepted: 'Research queued.', running: 'Research in progress.',
  cancel_requested: 'Cancellation requested.', failed: 'Research failed.', cancelled: 'Research cancelled.'};
const failureMessages = new Map(Object.entries({
  ask_save_failed: 'The answer could not be saved.',
  citation_invalid: 'The answer did not pass citation checks.',
  evidence_not_verified: 'The evidence could not be verified.',
  historical_validity_unestablished: 'The sources did not establish the answer for the requested date.',
  llm_output_filtered: 'The model provider filtered its response.',
  llm_output_truncated: 'The model response ended before a full answer arrived.',
  llm_provider_output_invalid: 'The model returned an invalid response.',
  llm_refusal: 'The model provider declined the request.',
  model_context_limit: 'The evidence exceeded the model’s input limit.',
  model_output_limit: 'The model reached its output limit.',
  quick_ask_budget: 'Ask reached its research limit before an answer was ready.',
  rate_limited: 'The model provider limited requests.',
  source_scope_unavailable: 'No permitted source could be acquired.',
  research_run_failed: 'The service could not finish this run.',
  fixture_run_failed: 'The service could not finish this run.'
}));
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
let session;
let selection;
let admitting = false;
let retryIntent;
let changingSession = false;
let revokeBeforeRestart = false;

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
    node[profile].disabled = admitting || !enabled(profile);
  }
  node.retryAdmission.hidden = !retryIntent;
  node.retryAdmission.disabled = admitting;
  if (selection?.presentation) {
    node.again.hidden = !enabled(selection.presentation.profile);
    node.again.disabled = admitting;
  }
}

function availability(messages) {
  node.availabilityReasons.replaceChildren(...messages.map(message => {
    const item = document.createElement('li');
    item.textContent = message;
    return item;
  }));
  node.availability.hidden = !messages.length;
}

function profileReason(profile) {
  const runs = operations?.runs;
  const capability = runs?.profiles?.[profile];
  return capability?.detail || runs?.detail || 'Check availability or contact the operator if it stays unavailable.';
}

function archiveAvailable() {
  return operations?.offline_exports?.available === true
    && operations.offline_exports.scopes?.includes('whole_run') === true;
}

async function loadCapabilities() {
  try {
    const data = await request('/capabilities');
    operations = data.operations;
    node.advanced.hidden = (!enabled('deep') || !scopeModes().some(mode => mode !== 'open'))
      && node.sourceScope.value === 'open';
    for (const option of node.sourceScope.options) option.disabled = !scopeModes().includes(option.value);
    const messages = Object.keys(labels).filter(profile => !enabled(profile))
      .map(profile => labels[profile] + ' is unavailable. ' + profileReason(profile));
    if (!archiveAvailable()) messages.push('ZIP downloads are unavailable. ' +
      (operations?.offline_exports?.detail || 'Check availability or contact the operator.'));
    availability(messages);
  } catch (error) {
    operations = undefined;
    if (session) availability([error.message + ' Check availability to retry.']);
  }
  if (selection?.presentation) node.download.hidden = !archiveAvailable() || selection.saveFailed;
  setAdmissionControls();
}

function closeSession(message, revoke = false) {
  session = undefined;
  revokeBeforeRestart = revoke;
  operations = undefined;
  retryIntent = undefined;
  historyVersion++;
  historyItems.clear();
  archiveAttempts.clear();
  nextPage = undefined;
  node.history.replaceChildren();
  node.historyStatus.textContent = '';
  node.moreHistory.hidden = true;
  node.clearHistory.hidden = true;
  node.endSession.hidden = true;
  node.admissionStatus.textContent = '';
  node.sessionStatus.textContent = message;
  node.sessionSettings.open = true;
  node.refreshAvailability.textContent = 'Start new browser session';
  node.availabilityReasons.replaceChildren();
  node.availability.hidden = false;
  selectRun(null, {remember: false});
  setAdmissionControls();
}

async function initializePortal() {
  if (changingSession) return;
  changingSession = true;
  node.refreshAvailability.disabled = true;
  try {
    if (!session) {
      if (revokeBeforeRestart) {
        await request('/session', {method: 'DELETE'});
        revokeBeforeRestart = false;
      }
      session = await request('/session', {method: 'POST'});
      node.endSession.hidden = session.mode !== 'browser';
      const days = Math.ceil(session.expires_in_seconds / 86400);
      node.sessionStatus.textContent = session.mode === 'browser'
        ? `This browser session expires in about ${days} days.` : 'Signed in through your trusted proxy.';
      node.refreshAvailability.textContent = 'Check availability';
    }
    await loadCapabilities();
    if (session) {
      if (!selection) fromLocation();
      loadHistory();
    }
  } catch (error) {
    if (error.status === 401) {
      closeSession(error.message);
    } else {
      availability([error.message + ' Check availability or contact the operator.']);
    }
  } finally {
    changingSession = false;
    node.refreshAvailability.disabled = false;
  }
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
  const ownerSession = session;
  admitting = true;
  retryIntent = undefined;
  setAdmissionControls();
  node.admissionStatus.textContent = 'Submitting research…';
  try {
    const run = await request('/runs', {method: 'POST', ...intent});
    if (session !== ownerSession) return;
    if (!validId(run.run_id)) throw new Error('The response did not identify the new run.');
    portalTiming('submit', run.run_id, submittedAt);
    portalTiming('admitted', run.run_id);
    node.admissionStatus.textContent = '';
    if (previous === selection) selectRun(run.run_id, {fresh: true, focus: true, objective: intent.body.objective, profile: intent.body.profile});
    // Direct Ask refreshes history on publication. Avoid a competing
    // workspace query between admission and the first visible answer.
    if (selection?.id !== run.run_id || !selection.direct) loadHistory();
  } catch (error) {
    if (session !== ownerSession) return;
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
  location.pathname = '/';
  location.hash = '';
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
  node.reportActions.replaceChildren();
  node.reportActions.hidden = true;
  node.manualCopy.value = '';
  node.download.disabled = false;
  node.deleteRun.disabled = false;
  node.download.title = 'Download research archive (.zip)';
  node.actionStatus.textContent = '';
  node.progress.textContent = id ? 'Opening research…' : '';
  node.coverageNotice.textContent = '';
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

function researchFailure(error, runId) {
  if (error?.code === 'outcome_unknown') {
    const kind = {model: 'model request', search: 'search request', scrape: 'capture request'};
    const operation = error.operation;
    const requestKind = typeof operation === 'string' && Object.hasOwn(kind, operation)
      ? kind[operation] : 'request';
    return `Research failed. The ${requestKind} may have reached its provider and was not retried. Run reference ${runId}.`;
  }
  const detail = failureMessages.get(error?.code);
  return detail ? 'Research failed. ' + detail
    : `Research failed. The service could not finish this run. Run reference ${runId}.`;
}

function coverageNotice(presentation) {
  const acquisition = presentation.evidence_coverage?.acquisition;
  if (presentation.profile !== 'ask' || !acquisition) return '';
  const {unconfirmed, skipped} = acquisition;
  const messages = [];
  if (Number.isSafeInteger(unconfirmed) && unconfirmed > 0) {
    messages.push(unconfirmed === 1 ? 'One source could not be confirmed.'
      : `${unconfirmed} sources could not be confirmed.`);
  }
  if (Number.isSafeInteger(skipped) && skipped > 0) {
    messages.push(skipped === 1 ? 'One source was skipped.'
      : `${skipped} sources were skipped.`);
  }
  if (!messages.length) return '';
  messages.push(presentation.verification === 'insufficient_evidence'
    ? 'There was not enough usable evidence to answer.' : 'The answer uses the remaining sources.');
  return messages.join(' ');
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
    if (terminal.has(item.state)) {
      view.saveFailed = true;
      node.download.hidden = true;
    }
    return;
  }
  if (item.state === 'completed' && showHistoricalReports(view, item)) return;
  const phase = phases[item.state] || (item.state === 'completed'
    ? 'A retained answer is unavailable for this run.' : 'Waiting for research status.');
  node.progress.textContent = item.state === 'failed' ? researchFailure(item.error, view.id)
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
  const notice = coverageNotice(presentation);
  if (node.coverageNotice.textContent !== notice) node.coverageNotice.textContent = notice;
  node.download.disabled = Boolean(view.saving);
  node.download.title = view.saving ? 'Available after saving' : 'Download research archive (.zip)';
  node.answer.replaceChildren(renderAnswer(presentation.answer_markdown, presentation.citations));
  node.resultActions.hidden = false;
  node.download.hidden = !archiveAvailable();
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

function showHistoricalReports(view, item) {
  const reports = ['summary', 'analysis', 'dossier'].flatMap(name => {
    const operation = item.actions?.['render_' + name];
    const path = operation?.url?.match(/^\/experimental\/research\/v1(\/artifacts\/[a-zA-Z0-9-]{1,200})$/)?.[1];
    return operation?.method === 'GET' && path ? [{name, path}] : [];
  });
  if (!reports.length) return false;
  const sources = new Map((item.evidence ?? []).filter(evidence => validId(evidence.snapshot_id))
    .map(evidence => [evidence.snapshot_id, {...evidence.source, snapshot_id: evidence.snapshot_id,
      url: evidence.source?.url || evidence.source?.canonical_url, availability: 'retained'}]));
  node.sources.replaceChildren(...[...sources.values()].map((source, ordinal) => sourceRow(view, source, ordinal)));
  node.sourceSection.hidden = !sources.size;
  const controls = reports.map(({name, path}) => {
    const button = document.createElement('button');
    button.textContent = name[0].toUpperCase() + name.slice(1);
    button.addEventListener('click', async () => {
      view.activeReport = button;
      node.progress.textContent = 'Opening saved report…';
      node.answer.replaceChildren();
      node.resultActions.hidden = true;
      node.actionStatus.textContent = '';
      node.manualCopy.hidden = true;
      node.manualCopy.value = '';
      view.copyMarkdown = undefined;
      view.copyAttempt = undefined;
      for (const control of controls) control.setAttribute('aria-pressed', String(control === button));
      try {
        const markdown = await request(path, {
          root: '/workspace/api', signal: view.controller.signal, format: 'markdown'
        });
        if (selection !== view || view.activeReport !== button) return;
        view.copyMarkdown = markdown;
        node.answer.replaceChildren(renderAnswer(markdown, []));
        node.resultActions.hidden = false;
        node.progress.textContent = 'Saved report';
        markAnswerPaint(view);
      } catch (error) {
        if (selection === view && view.activeReport === button) {
          node.progress.textContent = error.message + ' Choose a report to retry.';
        }
      }
    });
    return button;
  });
  node.reportActions.replaceChildren(...controls);
  node.reportActions.hidden = reports.length < 2;
  controls[0].click();
  return true;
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
    if (version === historyVersion) {
      node.historyStatus.textContent = error.message + ' Check availability to reload history.';
      node.availability.hidden = false;
    }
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
      const view = selection?.researchId === id ? selection : null;
      if (view) {
        view.deleting = true;
        node.download.disabled = true;
        node.deleteRun.disabled = true;
      }
      try {
        await request('/research/' + id, {method: 'DELETE'});
        if (selection?.researchId === id) selectRun(null);
      } catch (error) {
        if (error.status === 404 || error.status === 410) {
          if (selection?.researchId === id) selectRun(null);
        } else {
          failed++;
          if (view && selection === view) {
            view.deleting = false;
            node.download.disabled = view.saving || view.downloading;
            node.deleteRun.disabled = false;
          }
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
    submit(profile, objective, scope);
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
  if (!session) return;
  const location = new URL(window.location.href);
  const id = location.searchParams.get('run') ?? location.pathname.match(/^\/run\/([a-zA-Z0-9-]+)$/)?.[1]
    ?? (location.pathname === '/workspace' ? location.hash.slice(1) : null);
  selectRun(id && validId(id) ? id : null, {remember: false});
}
window.addEventListener('popstate', fromLocation);
window.addEventListener('hashchange', fromLocation);
node.refreshAvailability.addEventListener('click', initializePortal);
node.endSession.addEventListener('click', async () => {
  if (changingSession || !window.confirm('End this browser session? You will lose access to its saved research. Saved data remains until its expiry.')) return;
  changingSession = true;
  node.endSession.disabled = true;
  try {
    await request('/session', {method: 'DELETE'});
    closeSession('Browser session ended. Start a new session to ask again.');
  } catch (error) {
    node.sessionStatus.textContent = error.message;
  } finally {
    changingSession = false;
    node.endSession.disabled = false;
  }
});
const queryParams = new URLSearchParams(window.location.search);
node.question.value = queryParams.get('q') ?? queryParams.get('query') ?? queryParams.get('prompt') ?? '';
loadSuggestions();
initializePortal();
