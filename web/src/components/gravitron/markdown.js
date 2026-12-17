/**
 * Gravitron Markdown utilities for React components.
 * Produces sanitized HTML with clickable local file-link chips.
 */

export function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function renderInlineMarkdown(raw, options = {}) {
  const openFileEndpoint = options.openFileEndpoint || '';
  const endpointAttr = openFileEndpoint
    ? ` data-open-file-endpoint="${escapeHtml(openFileEndpoint)}"`
    : '';

  let text = escapeHtml(raw || '');
  // Preserve inline code spans first
  const codeTokens = [];
  text = text.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${code}</code>`);
    return `@@CODE_${idx}@@`;
  });
  // Preserve markdown links [label](url) before bold/italic so underscores/asterisks in paths aren't mangled
  const linkTokens = [];
  text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (full, label, url) => {
    const cleanUrl = url.replace(/&amp;/g, '&');
    if (cleanUrl.startsWith('file://') || cleanUrl.startsWith('/')) {
      const idx = linkTokens.length;
      linkTokens.push(
        `<button type="button" class="gv-file-link" data-file-path="${escapeHtml(cleanUrl)}"${endpointAttr} title="Click to view full path">${label}</button>`
      );
      return `@@LINK_${idx}@@`;
    }
    if (/^https?:\/\//i.test(cleanUrl)) {
      const idx = linkTokens.length;
      linkTokens.push(
        `<a href="${escapeHtml(cleanUrl)}" target="_blank" rel="noopener noreferrer">${label}</a>`
      );
      return `@@LINK_${idx}@@`;
    }
    return full;
  });
  // Bold (**...**) and italic (*...*)
  text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>');
  // Restore markdown links and inline code spans
  text = text.replace(/@@LINK_(\d+)@@/g, (_, idx) => linkTokens[Number(idx)] || '');
  text = text.replace(/@@CODE_(\d+)@@/g, (_, idx) => codeTokens[Number(idx)] || '');
  return text;
}

export function renderMarkdown(raw, options = {}) {
  const src = String(raw || '').replace(/\r\n/g, '\n').trim();
  if (!src) return options.emptyHtml !== undefined ? options.emptyHtml : '';

  // Extract fenced code blocks
  const blocks = [];
  const safeSrc = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = blocks.length;
    blocks.push(`<pre><code>${escapeHtml(code.replace(/\n$/, ''))}</code></pre>`);
    return `\n@@BLOCK_${idx}@@\n`;
  });

  const lines = safeSrc.split('\n');
  const html = [];
  let inUl = false;
  let inOl = false;
  let paraLines = [];

  const flushPara = () => {
    if (paraLines.length > 0) {
      html.push(`<p>${paraLines.map((l) => renderInlineMarkdown(l, options)).join('<br>')}</p>`);
      paraLines = [];
    }
  };
  const closeLists = () => {
    if (inUl) {
      html.push('</ul>');
      inUl = false;
    }
    if (inOl) {
      html.push('</ol>');
      inOl = false;
    }
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      flushPara();
      closeLists();
      continue;
    }

    const blockMatch = trimmed.match(/^@@BLOCK_(\d+)@@$/);
    if (blockMatch) {
      flushPara();
      closeLists();
      html.push(blocks[Number(blockMatch[1])] || '');
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushPara();
      closeLists();
      const tag = headingMatch[1].length <= 2 ? 'h3' : 'h4';
      html.push(`<${tag}>${renderInlineMarkdown(headingMatch[2], options)}</${tag}>`);
      continue;
    }

    const bqMatch = trimmed.match(/^>\s?(.*)$/);
    if (bqMatch) {
      flushPara();
      closeLists();
      html.push(`<blockquote>${renderInlineMarkdown(bqMatch[1], options)}</blockquote>`);
      continue;
    }

    const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
    if (ulMatch) {
      flushPara();
      if (inOl) {
        html.push('</ol>');
        inOl = false;
      }
      if (!inUl) {
        html.push('<ul>');
        inUl = true;
      }
      html.push(`<li>${renderInlineMarkdown(ulMatch[1], options)}</li>`);
      continue;
    }

    const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
    if (olMatch) {
      flushPara();
      if (inUl) {
        html.push('</ul>');
        inUl = false;
      }
      if (!inOl) {
        html.push('<ol>');
        inOl = true;
      }
      html.push(`<li>${renderInlineMarkdown(olMatch[1], options)}</li>`);
      continue;
    }

    // Treat lines starting with **Field:** as separate crisp paragraphs
    if (/^\*\*[^*]+:\*\*/.test(trimmed) && paraLines.length > 0) {
      flushPara();
    }
    closeLists();
    paraLines.push(trimmed);
  }

  flushPara();
  closeLists();
  return html.join('\n');
}

export const Markdown = {
  render: renderMarkdown,
  renderInline: renderInlineMarkdown,
};
