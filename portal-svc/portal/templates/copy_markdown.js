function isHttpSourceUrl(url) {
  return typeof url === 'string' && /^https?:\/\/[^\s<>\\]+$/i.test(url) && URL.canParse(url);
}

function separateAdjacentCitations(markdown, linkedCitations) {
  // A code span can cross a line break and contain shorter runs of backticks.
  const inline = /\\[^\r\n]|(?<!`)(`+)(?!`)(?:[^\r\n]|\r?\n(?![ \t]*\r?\n))*?(?<!`)\1(?!`)|\[(\d+)\](?=\[(\d+)\])/g;
  const separate = text => text.replace(inline, (marker, code, a, b) =>
    !code && linkedCitations.has(a) && linkedCitations.has(b) ? marker + ' ' : marker);
  let fence = '';
  let paragraph = '';
  let answer = '';
  for (const line of markdown.split(/(?<=\n)/)) {
    // A fence may start on the same line as a list marker or inside a quote.
    const quote = line.match(/^(?: {0,3}>[ \t]?)+/)?.[0] || '';
    const body = line.slice(quote.length);
    if (fence && (quote.length === 0 && fence.quoted ||
        body.trim() && !body.startsWith(fence.indent))) fence = null;
    if (fence) {
      answer += line;
      const close = body.slice(fence.indent.length).trimEnd().replace(/^ {0,3}/, '');
      if (close.startsWith(fence.marker) && /^(`+|~+)$/.test(close)) fence = null;
      continue;
    }
    const delimiter = body.match(/^( {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+)? {0,3}(`{3,}|~{3,})([^\r\n]*)/);
    if (delimiter && (delimiter[2][0] === '~' || !delimiter[3].includes('`'))) {
      fence = { marker: delimiter[2], quoted: !!quote, indent: ' '.repeat((delimiter[1] || '').length) };
      answer += separate(paragraph) + line;
      paragraph = '';
    } else if (!line.trim() || (!paragraph && /^(?:    |\t)/.test(line))) {
      answer += separate(paragraph) + line;
      paragraph = '';
    } else {
      paragraph += line;
    }
  }
  // An unclosed fence extends to EOF. Close it before appending sources.
  const close = fence && !fence.quoted && !fence.indent
    ? (markdown.endsWith('\n') ? '' : '\n') + fence.marker : '';
  return answer + separate(paragraph) + close;
}

function markdownWithSources(fullAnswerText, currentCitations, sourceTitles) {
  const sources = [];
  const definitions = [];
  const linkedCitations = new Set();
  for (const [index, url] of Object.entries(currentCitations)) {
    if (!isHttpSourceUrl(url)) continue;
    const label = (sourceTitles.get(url) ?? url.split('/')[2]).replace(/\s+/g, ' ')
      .replace(/[\\[\]*_`<>&~|]/g, '\\$&');
    // Markdown renumbers ordered lists, so keep sparse citation numbers explicit.
    sources.push(index + '. [' + label + '][' + index + ']');
    const destination = url.replace(/&(?=(?:#\d+|#x[\da-f]+|[a-z][\da-z]+);)/gi, '&amp;');
    definitions.push('[' + index + ']: <' + destination + '>');
    linkedCitations.add(index);
  }
  if (!sources.length) return fullAnswerText;
  const numbered = sources.every((line, i) => line.startsWith((i + 1) + '. '))
    ? sources : sources.map(line => '- ' + line.replace('.', '\\.'));
  // Adjacent [1][2] would otherwise be a single link to source 2.
  const answer = separateAdjacentCitations(fullAnswerText, linkedCitations);
  const parts = [answer, '## Sources', numbered.join('\n')];
  const existingDefinitions = window.marked?.lexer?.(fullAnswerText)?.links ?? {};
  const references = definitions.join('\n');
  // CommonMark uses the first definition when labels collide.
  if ([...linkedCitations].some(index => Object.hasOwn(existingDefinitions, index))) {
    parts.unshift(references);
  } else {
    parts.push(references);
  }
  return parts.join('\n\n');
}
