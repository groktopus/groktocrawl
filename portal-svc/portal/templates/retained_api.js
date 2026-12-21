const apiRoot = '/research/api';
const itemId = /^[a-zA-Z0-9-]{1,200}$/;
const validId = value => typeof value === 'string' && itemId.test(value);
const terminal = new Set(['completed', 'failed', 'cancelled']);

function makeKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

class RequestError extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}

async function request(path, {method = 'GET', body, key, cursor, signal, format = 'json',
  root = apiRoot} = {}) {
  const sessionAtDispatch = session;
  const headers = new Headers();
  if (body !== undefined) headers.set('Content-Type', 'application/json');
  if (key) headers.set('Idempotency-Key', key);
  if (cursor) headers.set('Last-Event-ID', cursor);
  const response = await fetch(root + path, {
    method, headers, signal, body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store', redirect: 'error'
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const detail = typeof data?.detail === 'string' ? data.detail : null;
    if (response.status === 401 && sessionAtDispatch && sessionAtDispatch === session && path !== '/session') {
      closeSession('Your private research session is unavailable. Start a new session to ask again.', true);
    }
    const forbidden = detail === 'Portal owner authentication required'
      ? 'The agent rejected the portal credential. Ask the operator to check the owner token and any configured API key.'
      : detail;
    const message = {401: detail ?? 'Your private research session is unavailable.',
      403: forbidden ?? 'Access to this research is unavailable.',
      404: 'This item is unavailable.', 410: 'This item has expired or was deleted.',
      422: 'The research request or source settings are unsupported.'}[response.status];
    throw new RequestError(response.status, message || detail || 'The research service is unavailable.');
  }
  if (response.status === 204) return;
  if (format === 'events' || format === 'markdown') return response.text();
  if (format === 'archive') {
    if (response.headers.get('Content-Type')?.split(';')[0] !== 'application/zip') {
      throw new Error('The archive is unavailable.');
    }
    return {file: await response.blob(), completeness: response.headers.get('X-GroktoCrawl-Archive-Completeness')};
  }
  return response.json();
}

function httpUrl(value) {
  if (typeof value !== 'string' || !/^https?:\/\//i.test(value) || !URL.canParse(value)) return null;
  return new URL(value).href;
}

const replayWaitMs = 800;

async function readProgress(view) {
  const previousSequence = view.sequence;
  try {
    const body = await request('/runs/' + view.id + '/events?wait_ms=' + replayWaitMs, {
      signal: view.controller.signal, cursor: view.cursor, format: 'events'
    });
    let stage;
    let ended = false;
    for (const frame of body.split(/\r?\n\r?\n/)) {
      const match = frame.match(/^data: (.*)$/m);
      if (!match) continue;
      const event = JSON.parse(match[1]);
      if (event.run_id !== view.id || !Number.isSafeInteger(event.sequence)
          || event.sequence <= view.sequence) continue;
      view.sequence = event.sequence;
      view.cursor = view.id + ':' + event.sequence;
      if (event.event === 'progress' && typeof event.stage === 'string') stage = event.stage;
      if (['done', 'error', 'cancelled'].includes(event.event) && terminal.has(event.state)) ended = true;
    }
    return {stage, ended, advanced: view.sequence > previousSequence};
  } catch (error) {
    if (error.status === 400) view.cursor = undefined;
    if (view.controller.signal.aborted) throw error;
    return {};
  }
}

const safeTags = new Set(['a', 'b', 'blockquote', 'br', 'code', 'del', 'em', 'h1', 'h2', 'h3',
  'h4', 'h5', 'h6', 'hr', 'i', 'li', 'ol', 'p', 'pre', 's', 'strong', 'table', 'tbody', 'td',
  'th', 'thead', 'tr', 'ul']);

function sourceLink(url, label) {
  const address = httpUrl(url);
  if (!address) return document.createTextNode(label);
  const link = document.createElement('a');
  link.href = address;
  link.rel = 'noopener noreferrer';
  link.target = '_blank';
  link.textContent = label;
  return link;
}

function renderAnswer(markdown, citations) {
  const references = new Map(citations.map(({index, url}) => [String(index), url]));
  const content = document.createElement('template');
  // Build fresh nodes with explicit attributes from the inert rendering.
  if (window.marked) content.innerHTML = window.marked.parse(markdown);
  else content.content.append(document.createTextNode(markdown));
  function safeNode(node, linkCitations = true) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (!linkCitations) return document.createTextNode(node.data);
      const text = document.createDocumentFragment();
      for (const part of node.data.split(/(\[\d+\])/)) {
        const citation = part.match(/^\[(\d+)\]$/);
        const address = citation && references.get(citation[1]);
        text.append(address ? sourceLink(address, part) : part);
      }
      return text;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return document.createDocumentFragment();
    const tag = node.localName;
    if (tag === 'img') return document.createTextNode(node.getAttribute('alt') || '');
    if (!safeTags.has(tag)) return document.createTextNode(node.textContent);
    const citation = tag === 'a' ? node.textContent.trim().match(/^\[?(\d+)\]?$/) : null;
    const href = citation ? references.get(citation[1]) ?? node.getAttribute('href') : node.getAttribute('href');
    const clean = tag === 'a' ? sourceLink(href, '') : document.createElement(tag);
    if (clean.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent);
    if (tag === 'ol' && /^\d{1,9}$/.test(node.getAttribute('start') || '')) {
      clean.setAttribute('start', node.getAttribute('start'));
    }
    for (const child of node.childNodes) {
      clean.append(safeNode(child, linkCitations && !['a', 'pre', 'code'].includes(tag)));
    }
    return clean;
  }
  const output = document.createDocumentFragment();
  for (const child of content.content.childNodes) output.append(safeNode(child));
  return output;
}
