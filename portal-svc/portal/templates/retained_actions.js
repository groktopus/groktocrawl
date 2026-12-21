const archiveAttempts = new Map();

node.copy.addEventListener('click', async () => {
  const view = selection;
  const markdown = view?.presentation?.copy_markdown ?? view?.copyMarkdown;
  if (typeof markdown !== 'string') return;
  const attempt = view.copyAttempt = Symbol();
  node.manualCopy.hidden = true;
  try {
    await navigator.clipboard.writeText(markdown);
    if (selection === view && view.copyAttempt === attempt) node.actionStatus.textContent = 'Copied Markdown with sources.';
  } catch {
    if (selection !== view || view.copyAttempt !== attempt) return;
    node.actionStatus.textContent = 'Copy the selected Markdown manually.';
    node.manualCopy.value = markdown;
    node.manualCopy.hidden = false;
    node.manualCopy.focus();
    node.manualCopy.select();
  }
});

node.download.addEventListener('click', async () => {
  const view = selection;
  if (!view?.presentation || view.saving || view.downloading || view.deleting) return;
  const signal = view.controller.signal;
  let attempt = archiveAttempts.get(view.id);
  if (!attempt) {
    attempt = {key: makeKey()};
    archiveAttempts.set(view.id, attempt);
  }
  view.downloading = true;
  node.download.disabled = true;
  node.actionStatus.textContent = 'Preparing research archive…';
  try {
    if (!attempt.id) {
      const admission = await request('/exports', {
        method: 'POST', body: {run_id: view.id, packaging: 'zip', scope: 'whole_run'},
        key: attempt.key, signal
      });
      if (!validId(admission.export_id)) throw new Error('Archive preparation did not return an identifier.');
      attempt.id = admission.export_id;
    }
    const path = '/exports/' + attempt.id;
    if (attempt.retry) {
      attempt.retryKey ||= makeKey();
      await request(path + '/retry', {method: 'POST', body: {}, key: attempt.retryKey, signal});
      attempt.retry = false;
      attempt.retryKey = undefined;
    }
    while (selection === view && !view.deleting) {
      const archive = await request(path, {signal});
      if (selection !== view || view.deleting) return;
      if (archive.delivery === 'available') {
        portalTiming('zip_available', view.id);
        const incomplete = archive.completeness === 'partial' || archive.omissions?.length > 0;
        node.actionStatus.textContent = incomplete
          ? 'Downloading archive. Some captured evidence is unavailable.' : 'Downloading research archive…';
        const {file, completeness} = await request(path + '/download', {signal, format: 'archive'});
        if (selection === view && !view.deleting) {
          saveArchive(file, attempt.id);
          node.actionStatus.textContent = incomplete || completeness === 'partial'
            ? 'Archive downloaded with missing evidence listed inside.' : 'Research archive downloaded.';
        }
        return;
      }
      if (archive.delivery === 'failed' || archive.delivery === 'expired') {
        attempt.retry = archive.delivery === 'failed';
        node.actionStatus.textContent = archive.delivery === 'expired'
          ? 'The archive has expired.' : 'The archive could not be prepared. Select Download to retry.';
        return;
      }
      await pause(1250);
    }
  } catch (error) {
    if (selection === view) node.actionStatus.textContent = error.status === 404
      ? 'An archive is unavailable for this run.' : error.message;
  } finally {
    view.downloading = false;
    if (selection === view) node.download.disabled = Boolean(view.deleting);
  }
});

function saveArchive(file, id) {
  const url = URL.createObjectURL(file);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'research-' + id + '.zip';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
