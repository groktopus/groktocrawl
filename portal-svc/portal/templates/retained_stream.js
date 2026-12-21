// A disconnected reader reopens the same run. It never repeats admission.
async function followAsk(view) {
  const signal = view.controller.signal;
  const response = await fetch(apiRoot + '/runs/' + view.id + '/ask-stream', {
    signal, cache: 'no-store', redirect: 'error', headers: {Accept: 'text/event-stream'}
  });
  if (!response.ok || response.headers.get('Content-Type')?.split(';')[0] !== 'text/event-stream') return false;
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    while (selection === view) {
      const {done, value} = await reader.read();
      if (done || selection !== view) return false;
      pending += value;
      const frames = pending.split(/\r?\n\r?\n/);
      pending = frames.pop();
      for (const frame of frames) {
        const kind = frame.match(/^event: *(\S+)/m)?.[1];
        const payload = frame.match(/^data: *(.*)$/m)?.[1];
        if (!payload) continue;
        const data = JSON.parse(payload);
        if (data.run_id !== view.id) return false;
        if (kind === 'terminal') {
          if (data.state === 'failed' && !view.saving) {
            node.progress.textContent = researchFailure(data.error, view.id);
          }
          return false;
        }
        if (kind === 'answer' || kind === 'saved') {
          const result = data.presentation;
          // Pending drafts have no committed schema, expiry or root identity.
          // The stream envelope binds the draft to this particular admission.
          if (result?.profile !== 'ask' || typeof result.copy_markdown !== 'string'
              || typeof result.answer_markdown !== 'string' || !Array.isArray(result.sources)
              || !Array.isArray(result.citations) || !['saving', 'saved', 'unsaved'].includes(data.state)
              || (result.run_id !== undefined && result.run_id !== view.id)) return false;
          if (data.state === 'saved' && (result.schema_version !== 'portal-research-result/1'
              || result.run_id !== view.id)) return false;
          view.saving = data.state !== 'saved';
          view.saveFailed = data.state === 'unsaved';
          view.researchId = data.research_id;
          node.cancelRun.hidden = true;
          node.deleteRun.hidden = view.saving || !validId(view.researchId);
          showPresentation(view, result);
          if (data.state === 'unsaved') {
            node.progress.textContent = 'Answer not saved. Copy it now to keep it.';
            node.download.hidden = true;
            loadHistory();
            return true;
          }
          if (!view.saving) {
            loadHistory();
            return true;
          }
        } else if (!view.presentation && kind === 'progress' && typeof data.stage === 'string') {
          node.progress.textContent = data.stage;
        } else if (!view.presentation && kind === 'sources' && Array.isArray(data.sources)) {
          node.sources.replaceChildren(...data.sources.map(source => {
            const row = document.createElement('li');
            row.append(sourceLink(source.url, source.title || source.url));
            return row;
          }));
          node.sourceSection.hidden = !data.sources.length;
          markAnswerPaint(view);
        }
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
  return false;
}
