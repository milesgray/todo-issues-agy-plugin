import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, cleanup, waitFor, act, fireEvent } from '@testing-library/react';
import { AppProvider, useApp, getLoadedIssues } from '../src/store/AppContext.jsx';

let ctx;
function Probe() {
  ctx = useApp();
  return <div data-testid="probe">{ctx.state.viewMode}</div>;
}

const B = '/api/plugins/todo-issues';
let calls;
let routes;
const json = (data, ok = true, status = 200) => ({ ok, status, json: async () => data });

const boardResp = (over = {}) => ({
  columns: {
    backlog: { items: [{ id: 'A-1', status: 'backlog' }], total: 1, has_more: false },
    ready: { items: [], total: 0 },
    active: { items: [{ id: 'A-2', status: 'implementing', token_usage: { total_tokens: 1 } }], total: 7, has_more: true },
    done: {}, failed: {},
  },
  counts: { backlog: 1, implementing: 1 },
  projects: ['/p1'],
  active_project: '/p1',
  ...over,
});

function install() {
  calls = [];
  routes = {
    '/api/projects': () => json({ projects: [{ path: '/x' }, { path: '/y' }, {}] }),
    [`${B}/status`]: () => json({ config: { active_project: '/p1', auto_queue_enabled: false }, daemon_running: true }),
    [B]: () => json({ running: false, pid: 42 }),
    [`${B}/issues/board`]: () => json(boardResp()),
    [`${B}/issues`]: () => json({ issues: [{ id: 'L-1' }, { id: 'L-2' }], total: 2, has_more: false, counts: {} }),
    [`${B}/issues/A-1`]: () => json({ issue: { id: 'A-1', status: 'backlog' } }),
    [`${B}/issues/A-1/transcript`]: () => json({ t: 1 }),
    [`${B}/issues/A-2`]: () => json({ issue: { id: 'A-2', status: 'implementing' } }),
    [`${B}/issues/A-2/transcript`]: () => json({ t: 2 }),
    [`${B}/tokens/live`]: () => json({ items: [] }),
  };
  globalThis.fetch = vi.fn(async (url, opts) => {
    const [path] = String(url).split('?');
    calls.push({ url: String(url), path, opts });
    const h = routes[path];
    return h ? h(url, opts) : json({ detail: 'nf' }, false, 404);
  });
}
const callsTo = (p) => calls.filter((c) => c.path === p);

class FakeWS {
  static all = [];
  constructor(u) { this.url = u; this.closed = false; FakeWS.all.push(this); }
  close() { this.closed = true; }
}

async function mount(children = null) {
  const r = render(<AppProvider><Probe />{children}</AppProvider>);
  await waitFor(() => expect(ctx.state.kanban.backlog.items.length).toBe(1));
  return r;
}

beforeEach(() => {
  install();
  FakeWS.all = [];
  globalThis.WebSocket = FakeWS;
  window.localStorage.clear();
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('useApp', () => {
  it('throws outside provider', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<Probe />)).toThrow(/inside <AppProvider>/);
  });
  it('getLoadedIssues respects viewMode', () => {
    const kb = { backlog: { items: [1] }, ready: { items: [2] }, active: { items: [] }, done: { items: [] }, failed: { items: [3] } };
    expect(getLoadedIssues({ viewMode: 'kanban', kanban: kb, list: { items: [9] } })).toEqual([1, 2, 3]);
    expect(getLoadedIssues({ viewMode: 'list', kanban: kb, list: { items: [9] } })).toEqual([9]);
  });
});

describe('initial load', () => {
  it('loads projects, status, board and first issue detail', async () => {
    await mount();
    await waitFor(() => expect(ctx.state.selectedDetail).not.toBeNull());
    const s = ctx.state;
    expect(s.knownProjects).toEqual(expect.arrayContaining(['/x', '/y', '/p1']));
    expect(s.knownProjects.length).toBe(3);
    expect(s.activeProject).toBe('/p1');
    expect(s.config.active_project).toBe('/p1');
    expect(s.daemonRunning).toBe(true);
    expect(s.daemonPid).toBe(42);
    expect(s.kanban.active.total).toBe(7);
    expect(s.kanban.active.hasMore).toBe(true);
    expect(s.kanban.done.items).toEqual([]);
    expect(s.counts.backlog).toBe(1);
    expect(s.selectedIssueId).toBe('A-1');
    expect(s.selectedTranscript).toEqual({ t: 1 });
  });
  it('requests board with page_size and per-column limits', async () => {
    await mount();
    const url = callsTo(`${B}/issues/board`)[0].url;
    expect(url).toContain('page_size=20');
    expect(url).toContain('backlog_limit=20');
    expect(url).toContain('failed_limit=20');
  });
  it('uses stored page size when allowed, else default', async () => {
    window.localStorage.setItem('ti_page_size', '50');
    await mount();
    expect(ctx.state.pageSize).toBe(50);
    cleanup();
    window.localStorage.setItem('ti_page_size', '7');
    install();
    await mount();
    expect(ctx.state.pageSize).toBe(20);
  });
  it('survives /api/projects failure', async () => {
    routes['/api/projects'] = () => json({ detail: 'x' }, false, 500);
    await mount();
    expect(ctx.state.knownProjects).toEqual(['/p1']);
  });
  it('hub failure falls back to runtime daemon_running', async () => {
    routes[B] = () => json({ detail: 'x' }, false, 500);
    await mount();
    await waitFor(() => expect(ctx.state.daemonRunning).toBe(true));
    expect(ctx.state.daemonPid).toBeNull();
  });
  it('clears detail when board is empty', async () => {
    routes[`${B}/issues/board`] = () => json({ columns: {}, counts: {} });
    render(<AppProvider><Probe /></AppProvider>);
    await waitFor(() => expect(callsTo(`${B}/issues/board`).length).toBe(1));
    await waitFor(() => expect(ctx.state.pluginStatus).not.toBeNull());
    expect(ctx.state.selectedDetail).toBeNull();
    expect(ctx.state.selectedIssueId).toBeNull();
  });
  it('opens websockets and closes on unmount', async () => {
    const { unmount } = await mount();
    expect(FakeWS.all.map((w) => w.url)).toEqual([
      'ws://' + window.location.host + '/ws/live-reload',
      'ws://' + window.location.host + '/ws/telemetry/todo-issues',
    ]);
    unmount();
    expect(FakeWS.all.every((w) => w.closed)).toBe(true);
  });
  it('telemetry message triggers refresh', async () => {
    await mount();
    const n = callsTo(`${B}/status`).length;
    await act(async () => { FakeWS.all[1].onmessage({}); });
    await waitFor(() => expect(callsTo(`${B}/status`).length).toBeGreaterThan(n));
  });
});

describe('actions', () => {
  it('setViewMode list fetches list endpoint, clears kanban', async () => {
    await mount();
    await act(async () => { await ctx.actions.setViewMode('list'); });
    expect(ctx.state.viewMode).toBe('list');
    expect(ctx.state.list.items.map((i) => i.id)).toEqual(['L-1', 'L-2']);
    expect(ctx.state.kanban.backlog.items).toEqual([]);
    const u = callsTo(`${B}/issues`).pop().url;
    expect(u).toContain('limit=20');
    expect(u).toContain('offset=0');
  });
  it('setViewMode same mode is a no-op', async () => {
    await mount();
    const n = calls.length;
    await act(async () => { await ctx.actions.setViewMode('kanban'); });
    expect(calls.length).toBe(n);
  });
  it('setPriorityFilter adds priority param', async () => {
    await mount();
    await act(async () => { await ctx.actions.setPriorityFilter('high'); });
    expect(callsTo(`${B}/issues/board`).pop().url).toContain('priority=high');
    expect(ctx.state.priorityFilter).toBe('high');
  });
  it('setAllProjects uses all_projects instead of project_path', async () => {
    await mount();
    await act(async () => { await ctx.actions.setAllProjects(1); });
    const u = callsTo(`${B}/issues/board`).pop().url;
    expect(u).toContain('all_projects=true');
    expect(u).not.toContain('project_path');
    expect(ctx.state.allProjects).toBe(true);
  });
  it('base params include project_path and trimmed search', async () => {
    await mount();
    await act(async () => { ctx.actions.setSearchQuery('  foo '); });
    expect(ctx.state.searchQuery).toBe('  foo ');
    await waitFor(() => expect(callsTo(`${B}/issues/board`).pop().url).toContain('search=foo'), { timeout: 1500 });
    expect(callsTo(`${B}/issues/board`).pop().url).toContain('project_path=%2Fp1');
  });
  it('search is debounced', async () => {
    await mount();
    const n = callsTo(`${B}/issues/board`).length;
    await act(async () => { ctx.actions.setSearchQuery('a'); ctx.actions.setSearchQuery('ab'); ctx.actions.setSearchQuery('abc'); });
    await waitFor(() => expect(callsTo(`${B}/issues/board`).length).toBe(n + 1), { timeout: 1500 });
    await new Promise((r) => setTimeout(r, 400));
    expect(callsTo(`${B}/issues/board`).length).toBe(n + 1);
  });
  it('setPageSize persists and ignores invalid', async () => {
    await mount();
    const n = calls.length;
    await act(async () => { await ctx.actions.setPageSize(33); });
    expect(calls.length).toBe(n);
    await act(async () => { await ctx.actions.setPageSize(50); });
    expect(window.localStorage.getItem('ti_page_size')).toBe('50');
    expect(ctx.state.pageSize).toBe(50);
    expect(ctx.state.kanban.ready.limit).toBe(50);
    expect(callsTo(`${B}/issues/board`).pop().url).toContain('page_size=50');
  });
  it('setProject ignores empty; patches config and toasts', async () => {
    await mount();
    routes[`${B}/config`] = () => json({});
    routes['/api/sidecars/todo-issues/project'] = () => json({ detail: 'x' }, false, 500);
    await act(async () => { await ctx.actions.setProject(''); });
    expect(callsTo(`${B}/config`).length).toBe(0);
    await act(async () => { await ctx.actions.setProject('/p2'); });
    const c = callsTo(`${B}/config`)[0];
    expect(c.opts.method).toBe('PATCH');
    expect(JSON.parse(c.opts.body)).toEqual({ active_project: '/p2' });
    expect(ctx.state.toast.msg).toContain('/p2');
  });
  it('setProject failure shows error toast', async () => {
    await mount();
    routes[`${B}/config`] = () => json({ detail: 'denied' }, false, 403);
    await act(async () => { await ctx.actions.setProject('/p2'); });
    expect(ctx.state.toast.isError).toBe(true);
    expect(ctx.state.toast.msg).toContain('denied');
  });
  it('toast auto-clears after 3.6s', async () => {
    await mount();
    vi.useFakeTimers();
    act(() => ctx.actions.showToast('hi'));
    expect(ctx.state.toast.msg).toBe('hi');
    expect(ctx.state.toast.isError).toBe(false);
    act(() => vi.advanceTimersByTime(3700));
    expect(ctx.state.toast).toBeNull();
  });
  it('quickCardAction start posts and toasts', async () => {
    await mount();
    routes[`${B}/issues/A-1/start`] = () => json({ message: 'Go!' });
    await act(async () => { await ctx.actions.quickCardAction('start', 'A-1'); });
    const c = callsTo(`${B}/issues/A-1/start`)[0];
    expect(c.opts.method).toBe('POST');
    expect(ctx.state.toast.msg).toBe('Go!');
  });
  it('quickCardAction retry default message and body', async () => {
    await mount();
    routes[`${B}/issues/A-1/retry`] = () => json({});
    await act(async () => { await ctx.actions.quickCardAction('retry', 'A-1'); });
    expect(JSON.parse(callsTo(`${B}/issues/A-1/retry`)[0].opts.body)).toEqual({ auto_start: false });
    expect(ctx.state.toast.msg).toBe('Moved A-1 to Ready');
  });
  it('quickCardAction cancel error toasts error', async () => {
    await mount();
    routes[`${B}/issues/A-1/cancel`] = () => json({ detail: 'nope' }, false, 400);
    await act(async () => { await ctx.actions.quickCardAction('cancel', 'A-1'); });
    expect(ctx.state.toast).toMatchObject({ msg: 'nope', isError: true });
  });
  it('quickCardAction details opens detail; no id is no-op', async () => {
    await mount();
    await act(async () => { await ctx.actions.quickCardAction('details', 'A-2'); });
    expect(ctx.state.ui.detailOpen).toBe(true);
    expect(ctx.state.selectedIssueId).toBe('A-2');
    const n = calls.length;
    await act(async () => { await ctx.actions.quickCardAction('start', ''); });
    expect(calls.length).toBe(n);
  });
  it('toggleAutoQueue posts enabled=true when currently off', async () => {
    await mount();
    routes[`${B}/action`] = () => json({});
    await act(async () => { await ctx.actions.toggleAutoQueue(); });
    expect(JSON.parse(callsTo(`${B}/action`)[0].opts.body)).toEqual({ action: 'toggle_auto_queue', payload: { enabled: true } });
    expect(ctx.state.toast.msg).toBe('Sequential Auto-Queue ENABLED');
  });
  it('toggleDaemon start/stop hit proper endpoints and failure toasts', async () => {
    await mount();
    routes[`${B}/start`] = () => json({});
    routes[`${B}/stop`] = () => json({ detail: 'busy' }, false, 409);
    await act(async () => { await ctx.actions.toggleDaemon(true); });
    expect(ctx.state.toast.msg).toBe('Daemon started');
    await act(async () => { await ctx.actions.toggleDaemon(false); });
    expect(ctx.state.toast).toMatchObject({ msg: 'Daemon toggle failed: busy', isError: true });
  });
});

describe('pagination', () => {
  it('loadMoreColumn requests more and appends', async () => {
    await mount();
    routes[`${B}/issues`] = () => json({ issues: [{ id: 'A-2' }, { id: 'A-9', status: 'planning' }], total: 7, has_more: true });
    await act(async () => { await ctx.actions.loadMoreColumn('active'); });
    const ids = ctx.state.kanban.active.items.map((i) => i.id);
    expect(ids).toEqual(['A-2', 'A-9']);
    expect(ctx.state.kanban.active.loadingMore).toBe(false);
    const u = callsTo(`${B}/issues`).pop().url;
    expect(u).toContain('offset=1');
    expect(u).toContain('statuses=planning%2Cimplementing');
  });
  it('loadMoreColumn is a no-op when no more', async () => {
    await mount();
    const n = calls.length;
    await act(async () => { await ctx.actions.loadMoreColumn('backlog'); });
    expect(calls.length).toBe(n);
  });
  it('loadMoreList dedups and updates hasMore', async () => {
    await mount();
    routes[`${B}/issues`] = () => json({ issues: [{ id: 'L-1' }, { id: 'L-2' }], total: 4, has_more: true, counts: {} });
    await act(async () => { await ctx.actions.setViewMode('list'); });
    expect(ctx.state.list.hasMore).toBe(true);
    routes[`${B}/issues`] = () => json({ issues: [{ id: 'L-2' }, { id: 'L-3' }, { id: 'L-4' }], total: 4, has_more: true });
    await act(async () => { await ctx.actions.loadMoreList(); });
    expect(ctx.state.list.items.map((i) => i.id)).toEqual(['L-1', 'L-2', 'L-3', 'L-4']);
    expect(ctx.state.list.hasMore).toBe(false);
    expect(ctx.state.list.loadingMore).toBe(false);
  });
  it('loadMoreList error toasts', async () => {
    await mount();
    routes[`${B}/issues`] = () => json({ issues: [{ id: 'L-1' }], total: 4, has_more: true, counts: {} });
    await act(async () => { await ctx.actions.setViewMode('list'); });
    routes[`${B}/issues`] = () => json({ detail: 'boom' }, false, 500);
    await act(async () => { await ctx.actions.loadMoreList(); });
    expect(ctx.state.toast.msg).toBe('Failed to load more issues: boom');
    expect(ctx.state.list.loadingMore).toBe(false);
  });
});

describe('selection and modals', () => {
  it('selectIssue(null) clears selection', async () => {
    await mount();
    await waitFor(() => expect(ctx.state.selectedDetail).not.toBeNull());
    await act(async () => { await ctx.actions.selectIssue(null); });
    expect(ctx.state.selectedIssueId).toBeNull();
    expect(ctx.state.selectedDetail).toBeNull();
    expect(ctx.state.selectedTranscript).toBeNull();
  });
  it('selectIssue(id) loads detail and transcript with encoded id', async () => {
    await mount();
    routes[`${B}/issues/a%2Fb`] = () => json({ issue: { id: 'a/b' } });
    routes[`${B}/issues/a%2Fb/transcript`] = () => json({ t: 'z' });
    await act(async () => { await ctx.actions.selectIssue('a/b'); });
    expect(ctx.state.selectedDetail.issue.id).toBe('a/b');
    expect(ctx.state.selectedTranscript).toEqual({ t: 'z' });
  });
  it('detail load failure keeps selectedIssueId and warns', async () => {
    await mount();
    delete routes[`${B}/issues/A-2`];
    await act(async () => { await ctx.actions.selectIssue('A-2'); });
    expect(ctx.state.selectedIssueId).toBe('A-2');
    expect(ctx.state.selectedDetail.issue.id).not.toBe('A-2');
    expect(console.warn).toHaveBeenCalled();
  });
  it('stale detail response is discarded', async () => {
    await mount();
    let release;
    const gate = new Promise((r) => { release = r; });
    routes[`${B}/issues/A-1`] = async () => { await gate; return json({ issue: { id: 'A-1', stale: true } }); };
    let p1;
    act(() => { p1 = ctx.actions.selectIssue('A-1'); });
    await act(async () => { await ctx.actions.selectIssue('A-2'); });
    await act(async () => { release(); await p1; });
    expect(ctx.state.selectedDetail.issue.id).toBe('A-2');
  });
  it('open/close detail, form, config, diagram', async () => {
    await mount();
    await act(async () => { await ctx.actions.openDetail('A-1'); });
    expect(ctx.state.ui.detailOpen).toBe(true);
    act(() => ctx.actions.closeDetail());
    expect(ctx.state.ui.detailOpen).toBe(false);
    act(() => ctx.actions.openIssueForm('edit', { id: 'A-1' }));
    expect(ctx.state.ui.issueForm).toEqual({ mode: 'edit', issue: { id: 'A-1' } });
    act(() => ctx.actions.closeIssueForm());
    act(() => ctx.actions.openIssueForm('create'));
    expect(ctx.state.ui.issueForm).toEqual({ mode: 'create', issue: null });
    act(() => ctx.actions.openConfig());
    expect(ctx.state.ui.configOpen).toBe(true);
    act(() => ctx.actions.openDiagram());
    expect(ctx.state.ui.diagram).toBe(true);
    act(() => ctx.actions.openDiagram({ a: 1 }));
    expect(ctx.state.ui.diagram).toEqual({ a: 1 });
  });
  it('openDetail without id is a no-op', async () => {
    await mount();
    await act(async () => { await ctx.actions.openDetail(null); });
    expect(ctx.state.ui.detailOpen).toBe(false);
  });
  it('Escape closes modals top-most first', async () => {
    await mount();
    await act(async () => { await ctx.actions.openDetail('A-1'); });
    act(() => { ctx.actions.openConfig(); ctx.actions.openIssueForm('create'); ctx.actions.openDiagram(); });
    const esc = () => act(() => { fireEvent.keyDown(document, { key: 'Escape' }); });
    esc(); expect(ctx.state.ui.diagram).toBeNull(); expect(ctx.state.ui.issueForm).not.toBeNull();
    esc(); expect(ctx.state.ui.issueForm).toBeNull(); expect(ctx.state.ui.configOpen).toBe(true);
    esc(); expect(ctx.state.ui.configOpen).toBe(false); expect(ctx.state.ui.detailOpen).toBe(true);
    esc(); expect(ctx.state.ui.detailOpen).toBe(false);
  });
  it('non-Escape key does nothing', async () => {
    await mount();
    act(() => ctx.actions.openConfig());
    act(() => { fireEvent.keyDown(document, { key: 'a' }); });
    expect(ctx.state.ui.configOpen).toBe(true);
  });
  it('actions object is referentially stable across state changes', async () => {
    await mount();
    const a = ctx.actions;
    act(() => ctx.actions.openConfig());
    expect(ctx.actions).toBe(a);
  });
  it('api in context is a function', async () => {
    await mount();
    expect(typeof ctx.api).toBe('function');
  });
});

describe('live token polling', () => {
  const tick = async (ms) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

  async function mountFake() {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    render(<AppProvider><Probe /></AppProvider>);
    await tick(0);
    await tick(0);
    expect(ctx.state.kanban.backlog.items.length).toBe(1);
  }

  it('polls /tokens/live every 2s with params when issues active', async () => {
    await mountFake();
    routes[`${B}/tokens/live`] = () => json({ items: [{ issue_id: 'A-2', token_usage: { total_tokens: 999 }, status: 'planning' }] });
    await tick(2000);
    const c = callsTo(`${B}/tokens/live`);
    expect(c.length).toBeGreaterThanOrEqual(1);
    expect(c[0].url).toContain('include_recent_seconds=15');
    expect(c[0].url).toContain('project_path=%2Fp1');
    const a2 = ctx.state.kanban.active.items.find((i) => i.id === 'A-2');
    expect(a2.token_usage.total_tokens).toBe(999);
    expect(a2.status).toBe('planning');
  });
  it('live update patches selectedDetail and ignores malformed items', async () => {
    await mountFake();
    await act(async () => { await ctx.actions.selectIssue('A-2'); });
    routes[`${B}/tokens/live`] = () => json({ items: [null, { issue_id: 'A-2' }, { token_usage: {} }, { issue_id: 'A-2', token_usage: { total_tokens: 5 }, diagram_status: 'generating' }] });
    await tick(2000);
    expect(ctx.state.selectedDetail.issue.token_usage.total_tokens).toBe(5);
    expect(ctx.state.selectedDetail.issue.diagram_status).toBe('generating');
  });
  it('does not poll when nothing is active', async () => {
    routes[`${B}/issues/board`] = () => json({ columns: { backlog: { items: [{ id: 'A-1', status: 'backlog' }], total: 1 } }, counts: {} });
    await mountFake();
    await tick(1900);
    expect(callsTo(`${B}/tokens/live`).length).toBe(0);
  });
  it('polls when counts report implementing even without loaded active issues', async () => {
    routes[`${B}/issues/board`] = () => json({ columns: { backlog: { items: [{ id: 'A-1', status: 'backlog' }], total: 1 } }, counts: { implementing: 2 } });
    await mountFake();
    await tick(2000);
    expect(callsTo(`${B}/tokens/live`).length).toBeGreaterThanOrEqual(1);
  });
  it('uses all_projects param when set', async () => {
    await mountFake();
    await act(async () => { await ctx.actions.setAllProjects(true); });
    await tick(2000);
    const u = callsTo(`${B}/tokens/live`).pop().url;
    expect(u).toContain('all_projects=true');
    expect(u).not.toContain('project_path');
  });
  it('does not overlap in-flight polls', async () => {
    await mountFake();
    let release;
    const gate = new Promise((r) => { release = r; });
    routes[`${B}/tokens/live`] = async () => { await gate; return json({ items: [] }); };
    await tick(2000);
    await tick(2000);
    await tick(2000);
    expect(callsTo(`${B}/tokens/live`).length).toBe(1);
    release();
    await tick(0);
    await tick(2000);
    expect(callsTo(`${B}/tokens/live`).length).toBe(2);
  });
  it('poll failure is swallowed and polling continues', async () => {
    await mountFake();
    routes[`${B}/tokens/live`] = () => json({ detail: 'x' }, false, 500);
    await tick(2000);
    await tick(2000);
    expect(callsTo(`${B}/tokens/live`).length).toBe(2);
  });
  it('full refresh runs every 5s', async () => {
    await mountFake();
    const n = callsTo(`${B}/status`).length;
    await tick(5000);
    expect(callsTo(`${B}/status`).length).toBeGreaterThan(n);
  });
  it('stops polling after unmount', async () => {
    vi.useFakeTimers();
    const { unmount } = render(<AppProvider><Probe /></AppProvider>);
    await tick(0); await tick(0);
    unmount();
    const n = calls.length;
    await tick(10000);
    expect(calls.length).toBe(n);
  });
});

describe('App wiring', () => {
  it('renders all children inside provider', async () => {
    vi.resetModules();
    const names = ['TopBarHost', 'QuotaBanner', 'Header', 'Board', 'IssueDetailModal', 'Dock', 'IssueFormModal', 'ConfigModal', 'DiagramModal', 'Toast'];
    for (const n of names) {
      vi.doMock(`../src/components/${n}.jsx`, () => ({ default: () => <div data-stub={n} /> }));
    }
    const { default: App } = await import('../src/App.jsx');
    const { container } = render(<App />);
    for (const n of names) expect(container.querySelector(`[data-stub="${n}"]`)).not.toBeNull();
    const shell = container.querySelector('.ti-shell');
    expect(['QuotaBanner', 'Header', 'Board'].every((n) => shell.querySelector(`[data-stub="${n}"]`))).toBe(true);
    expect(shell.querySelector('[data-stub="Dock"]')).toBeNull();
    await waitFor(() => expect(callsTo(`${B}/issues/board`).length).toBeGreaterThan(0));
    for (const n of names) vi.doUnmock(`../src/components/${n}.jsx`);
  });
});
