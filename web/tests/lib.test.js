import { describe, it, expect, vi, afterEach } from 'vitest';
import * as F from '../src/lib/format.js';
import { apiFetch } from '../src/lib/api.js';
import * as C from '../src/lib/constants.js';

afterEach(() => { vi.unstubAllGlobals(); });

describe('escapeHtml', () => {
  it('handles null/undefined', () => { expect(F.escapeHtml(null)).toBe(''); expect(F.escapeHtml(undefined)).toBe(''); });
  it('escapes all special chars', () => expect(F.escapeHtml(`<a href="x" b='y'>&</a>`)).toBe('&lt;a href=&quot;x&quot; b=&#39;y&#39;&gt;&amp;&lt;/a&gt;'));
  it('neutralizes script', () => { const o = F.escapeHtml('<script>alert(1)</script>'); expect(o.includes('<')).toBe(false); });
  it('does not double-escape order issue', () => expect(F.escapeHtml('&lt;')).toBe('&amp;lt;'));
  it('stringifies numbers and 0', () => { expect(F.escapeHtml(0)).toBe('0'); expect(F.escapeHtml(12)).toBe('12'); });
  it('false stringified', () => expect(F.escapeHtml(false)).toBe('false'));
});

describe('token formatting', () => {
  it.each([[0,'0 tok'],[-5,'0 tok'],[NaN,'0 tok'],['abc','0 tok'],[null,'0 tok'],[Infinity,'0 tok'],[1,'1 tok'],[999,'999 tok'],[999.6,'1000 tok'],[1000,'1.0k tok'],[1500,'1.5k tok'],[999999,'1000.0k tok'],[1000000,'1.00M tok'],[2345678,'2.35M tok'],['2500','2.5k tok']])('formatTokenCount(%s)=%s', (i,o) => expect(F.formatTokenCount(i)).toBe(o));
  it.each([[0,'0'],[-1,'0'],[undefined,'0'],[1234567,'1,234,567'],[12.6,'13'],['1000','1,000']])('formatExactNumber(%s)=%s', (i,o) => expect(F.formatExactNumber(i)).toBe(o));
  it('tooltip with empty/invalid usage', () => {
    for (const u of [null, undefined, 'str', {}]) {
      const t = F.formatTokenTooltip(u);
      expect(t.split('\n').length).toBe(6);
      expect(t.startsWith('Total: 0')).toBe(true);
    }
  });
  it('tooltip full', () => {
    const t = F.formatTokenTooltip({ total_tokens: 1000, input_tokens: 500, cache_read_tokens: 200, output_tokens: 300, conversation_count: 2, step_count: 10, subagent_count: 3, last_synced_at: 'T' });
    expect(t).toContain('Total: 1,000'); expect(t).toContain('Cache Read: 200');
    expect(t).toContain('Subagents: 3'); expect(t.endsWith('Synced: T')).toBe(true);
  });
  it('tooltip omits subagents when 0', () => expect(F.formatTokenTooltip({ subagent_count: 0 })).not.toContain('Subagents'));
});

describe('live state', () => {
  it('isIssueLive by usage flag', () => expect(F.isIssueLive({ status: 'done' }, { is_live: true })).toBe(true));
  it('by token_usage on issue', () => expect(F.isIssueLive({ status: 'done', token_usage: { is_live: true } })).toBe(true));
  it('explicit usage overrides token_usage', () => expect(F.isIssueLive({ status: 'done', token_usage: { is_live: true } }, { is_live: false })).toBe(false));
  it.each(['planning','implementing'])('status %s live', s => expect(F.isIssueLive({ status: s })).toBe(true));
  it('diagram generating live', () => expect(F.isIssueLive({ status: 'done', diagram_status: 'generating' })).toBe(true));
  it('not live', () => expect(F.isIssueLive({ status: 'ready' })).toBe(false));
  it('null issue', () => { expect(F.isIssueLive(null)).toBe(false); expect(F.isIssueLive(null, { is_live: true })).toBe(true); });
  it('isIssueActiveForTokens', () => {
    expect(F.isIssueActiveForTokens({ status: 'planning' })).toBe(true);
    expect(F.isIssueActiveForTokens({ status: 'implementing' })).toBe(true);
    expect(F.isIssueActiveForTokens({ diagram_status: 'generating' })).toBe(true);
    expect(F.isIssueActiveForTokens({ status: 'done', token_usage: { is_live: true } })).toBe(false);
    expect(F.isIssueActiveForTokens(null)).toBe(false);
  });
});

describe('formatStage2Command', () => {
  it('no swarm', () => {
    expect(F.formatStage2Command('quick', false)).toBe('/full-flow_todo quick');
    expect(F.formatStage2Command('plan', false)).toBe('/full-flow plan');
    expect(F.formatStage2Command('full', false)).toBe('/full-flow');
    expect(F.formatStage2Command(undefined, false)).toBe('/full-flow');
    expect(F.formatStage2Command('', undefined)).toBe('/full-flow');
  });
  it('swarm', () => {
    expect(F.formatStage2Command('quick', true)).toBe('/swarm + /full-flow_todo quick');
    expect(F.formatStage2Command('plan', true)).toBe('/swarm + /full-flow plan');
    expect(F.formatStage2Command('full', true)).toBe('/swarm + /full-flow_todo');
    expect(F.formatStage2Command(null, true)).toBe('/swarm + /full-flow_todo');
  });
});

describe('markdown rendering', () => {
  const empty = '<p>No additional description provided.</p>';
  it('renderMarkdown fallback empty', () => { for (const v of [null, '', '   ', undefined]) expect(F.renderMarkdown(v)).toBe(empty); });
  it('escapes XSS', () => {
    const o = F.renderMarkdown('<img src=x onerror=alert(1)>');
    expect(o).toBe('<p>&lt;img src=x onerror=alert(1)&gt;</p>');
  });
  it('trims and formats paragraphs', () => expect(F.renderMarkdown('  hi  ')).toBe('<p>hi</p>'));
  it('renders headings, lists, and file links', () => {
    const o = F.renderMarkdown('# Heading\n- [file.js](/tmp/file.js)');
    expect(o).toContain('<h3>Heading</h3>');
    expect(o).toContain('class="gv-file-link"');
    expect(o).toContain('data-file-path="/tmp/file.js"');
  });
  it('renderInlineMarkdown escapes HTML and renders inline formatting', () => {
    expect(F.renderInlineMarkdown('<b>')).toBe('&lt;b&gt;');
    expect(F.renderInlineMarkdown(null)).toBe('');
    expect(F.renderInlineMarkdown('**bold** and `code`')).toBe('<strong>bold</strong> and <code>code</code>');
  });
});

describe('renderCardSnippet', () => {
  it('empty', () => { expect(F.renderCardSnippet('')).toBe(''); expect(F.renderCardSnippet(null)).toBe(''); expect(F.renderCardSnippet('  \n ')).toBe(''); });
  it('strips headings, quotes, bullets', () => {
    expect(F.renderCardSnippet('# Title\n> quote\n- one\n* two\n1. three')).toBe('Title quote • one • two • three');
  });
  it('replaces code fences', () => expect(F.renderCardSnippet('before\n```js\nx<1\n```\nafter')).toBe('before [code] after'));
  it('links reduced to text', () => expect(F.renderCardSnippet('see [docs](http://x.y) now')).toBe('see docs now'));
  it('handles CRLF', () => expect(F.renderCardSnippet('a\r\nb')).toBe('a b'));
  it('escapes html', () => expect(F.renderCardSnippet('<script>')).toBe('&lt;script&gt;'));
  it('collapses whitespace', () => expect(F.renderCardSnippet('a    b\n\n\nc')).toBe('a b c'));
  it('renders inline formatting via markdown', () => {
    expect(F.renderCardSnippet('# **hi**')).toBe('<strong>hi</strong>');
  });
});

describe('apiFetch', () => {
  const mk = (ok, status, body, jsonFail) => vi.fn(async () => ({ ok, status, json: async () => { if (jsonFail) throw new Error('bad'); return body; } }));
  it('returns data and sets JSON header', async () => {
    const f = mk(true, 200, { a: 1 }); vi.stubGlobal('fetch', f);
    expect(await apiFetch('/x')).toEqual({ a: 1 });
    expect(f).toHaveBeenCalledWith('/x', { headers: { 'Content-Type': 'application/json' } });
  });
  it('passes options', async () => {
    const f = mk(true, 200, {}); vi.stubGlobal('fetch', f);
    await apiFetch('/x', { method: 'POST', body: '{}' });
    expect(f.mock.calls[0][1].method).toBe('POST');
    expect(f.mock.calls[0][1].headers['Content-Type']).toBe('application/json');
  });
  it('custom headers replace defaults (shallow merge)', async () => {
    const f = mk(true, 200, {}); vi.stubGlobal('fetch', f);
    await apiFetch('/x', { headers: { A: 'b' } });
    expect(f.mock.calls[0][1].headers).toEqual({ A: 'b' });
  });
  it('throws detail', async () => { vi.stubGlobal('fetch', mk(false, 400, { detail: 'nope' })); await expect(apiFetch('/x')).rejects.toThrow('nope'); });
  it('throws message', async () => { vi.stubGlobal('fetch', mk(false, 400, { message: 'msg' })); await expect(apiFetch('/x')).rejects.toThrow('msg'); });
  it('throws HTTP status on unparsable body', async () => { vi.stubGlobal('fetch', mk(false, 500, null, true)); await expect(apiFetch('/x')).rejects.toThrow('HTTP 500'); });
  it('HTTP status when body lacks detail', async () => { vi.stubGlobal('fetch', mk(false, 404, {})); await expect(apiFetch('/x')).rejects.toThrow('HTTP 404'); });
  it('null on empty ok body', async () => { vi.stubGlobal('fetch', mk(true, 204, null, true)); expect(await apiFetch('/x')).toBeNull(); });
  it('propagates network errors', async () => { vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('net'); })); await expect(apiFetch('/x')).rejects.toThrow('net'); });
});

describe('constants', () => {
  it('basics', () => {
    expect(C.PLUGIN_SLUG).toBe('todo-issues');
    expect(C.API_BASE).toBe('/api/plugins/todo-issues');
    expect(C.PAGE_SIZE_STORAGE_KEY).toBe('ti_page_size');
    expect(C.ALLOWED_PAGE_SIZES).toEqual([10, 20, 50, 100]);
    expect(C.ALLOWED_PAGE_SIZES).toContain(C.DEFAULT_PAGE_SIZE);
  });
  it('kanban columns', () => {
    expect(C.KANBAN_KEYS).toEqual(['backlog', 'ready', 'active', 'done', 'failed']);
    for (const k of C.KANBAN_KEYS) { expect(C.KANBAN_COLUMNS[k].statuses).toBeTruthy(); expect(C.KANBAN_COLUMNS[k].emptyText).toBeTruthy(); }
    expect(C.KANBAN_COLUMNS.active.statuses).toBe('planning,implementing');
    expect(C.KANBAN_COLUMNS.failed.statuses).toBe('failed,cancelled');
  });
  it('dropStatus only on droppable columns', () => {
    expect(C.KANBAN_COLUMNS.active.dropStatus).toBeUndefined();
    expect(C.KANBAN_COLUMNS.failed.dropStatus).toBeUndefined();
    for (const k of ['backlog', 'ready', 'done']) expect(C.KANBAN_COLUMNS[k].dropStatus).toBe(k);
  });
});
