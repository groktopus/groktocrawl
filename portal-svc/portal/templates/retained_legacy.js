const legacyFallbackEnabled = document.body.dataset.legacyFallback === 'true';

function legacyAvailable(profile) {
  return legacyFallbackEnabled && operations?.runs?.profiles?.[profile]?.available === false;
}

async function runLegacy(profile, objective) {
  if (!objective || admitting || !legacyAvailable(profile)) return;
  retryIntent = undefined;
  admitting = true;
  setAdmissionControls();
  selectRun(null);
  const view = {controller: new AbortController()};
  selection = view;
  node.result.hidden = false;
  node.resultTitle.textContent = objective;
  node.resultTitle.focus();
  node.resultMetadata.textContent = labels[profile] + ' · Unsaved answer';
  node.admissionStatus.textContent = '';
  node.progress.textContent = 'Research in progress.';

  const body = new FormData();
  body.set('query', objective);
  if (profile === 'ask') body.set('num_sources', '5');
  const path = profile === 'ask' ? '/ask' : '/ask/deep';
  try {
    const response = await fetch(path, {
      method: 'POST', body, signal: view.controller.signal, redirect: 'error'
    });
    if (!response.ok || !response.body || !response.headers.get('Content-Type')?.startsWith('text/event-stream')) {
      throw new Error('Unsaved research is unavailable.');
    }
    const result = await readLegacyAnswer(response.body, text => {
      if (selection === view) node.answer.textContent = text;
    });
    if (selection !== view) return;
    node.answer.replaceChildren(renderAnswer(result.answer, result.citations));
    const citationMap = Object.fromEntries(result.citations.map(({index, url}) => [index, url]));
    view.copyMarkdown = markdownWithSources(result.answer, citationMap, result.titles);
    node.resultActions.hidden = false;
    node.progress.textContent = '';
    const items = result.citations.map(({index, url}) => {
      const row = document.createElement('li');
      row.value = index;
      row.append(sourceLink(url, result.titles.get(url) || url));
      return row;
    });
    node.sources.replaceChildren(...items);
    node.sourceSection.hidden = !items.length;
  } catch (error) {
    if (selection === view) {
      node.answer.replaceChildren();
      node.progress.textContent = error.message;
    }
  } finally {
    admitting = false;
    setAdmissionControls();
  }
}

async function readLegacyAnswer(body, progress) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  const titles = new Map();
  let answer = '';
  let buffer = '';
  let citations = [];
  function consume(frame) {
    const lines = frame.split(/\r?\n/);
    const error = lines.includes('event: error');
    const raw = lines.filter(line => line.startsWith('data:'))
      .map(line => line.slice(5).replace(/^ /, '')).join('\n');
    if (!raw) return false;
    if (raw === '[DONE]') return Boolean(answer.trim());
    let event;
    try {
      event = JSON.parse(raw);
    } catch {
      if (error) throw new Error('Unsaved research failed.');
      return false;
    }
    if (!event || typeof event !== 'object') return false;
    if (error || event.type === 'error') {
      const detail = event.content ?? event.error ?? event.detail;
      throw new Error(typeof detail === 'string' ? detail : 'Unsaved research failed.');
    }
    if (event.type === 'sources_pending' || event.type === 'sources') {
      for (const source of event.sources ?? []) {
        if (source?.title && source.url) titles.set(source.url, source.title);
      }
    }
    if (event.type === 'token' && typeof event.content === 'string') {
      answer += event.content;
      progress(answer);
    }
    if (event.type !== 'done') return false;
    answer = event.answer ?? event.result ?? answer;
    citations = event.citations ?? (event.sources ?? []).map((url, i) => ({index: i + 1, url}));
    return typeof answer === 'string' && Boolean(answer.trim());
  }
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) {
        if (consume(buffer)) return {answer, citations, titles};
        throw new Error('Unsaved research ended before a result arrived.');
      }
      buffer += value;
      for (let separator; (separator = /\r?\n\r?\n/.exec(buffer));) {
        const frame = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        if (consume(frame)) return {answer, citations, titles};
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
