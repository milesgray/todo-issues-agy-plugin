import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, cleanup, fireEvent, waitFor } from '@testing-library/react';

let mockState; let mockActions;
vi.mock('../src/store/AppContext.jsx', () => ({
  useApp: () => ({ state: mockState, actions: mockActions, api: vi.fn() }),
}));
vi.mock('../src/lib/api.js', () => ({ apiFetch: vi.fn() }));
vi.mock('../src/components/board/TokenBadge.jsx', () => ({
  default: () => <span className="tb-stub" />,
  TokenBadge: () => <span className="tb-stub" />,
}));

import { apiFetch } from '../src/lib/api.js';
import Board from '../src/components/Board.jsx';
import IssueCard from '../src/components/board/IssueCard.jsx';
import KanbanView from '../src/components/board/KanbanView.jsx';
import ListView from '../src/components/board/ListView.jsx';

const col = (items = [], extra = {}) => ({ items, total: items.length, hasMore: false, loadingMore: false, ...extra });
const mkState = (over = {}) => ({
  viewMode: 'kanban', selectedIssueId: null, config: { use_swarm: true }, pageSize: 10,
  kanban: { backlog: col(), ready: col(), active: col(), done: col(), failed: col() },
  list: { items: [], total: 0, hasMore: false, loadingMore: false },
  ...over,
});
const iss = (o = {}) => ({ id: 'ISS-1', title: 'T1', status: 'ready', priority: 'high', model_tier: 'pro', stop_phase: 'full', project_path: '/a/b/proj', labels: [], ...o });

beforeEach(() => {
  mockState = mkState();
  mockActions = {
    quickCardAction: vi.fn(), loadIssueDetail: vi.fn(), openDetail: vi.fn(), showToast: vi.fn(),
    refreshAll: vi.fn().mockResolvedValue(), loadMoreColumn: vi.fn(), loadMoreList: vi.fn(),
  };
  apiFetch.mockReset();
});
afterEach(() => cleanup());

describe('IssueCard', () => {
  it('renders basics', () => {
    const { container } = render(<IssueCard issue={iss()} />);
    expect(container.querySelector('.ti-card-id').textContent).toBe('ISS-1');
    expect(container.querySelector('.ti-card-title').textContent).toBe('T1');
    expect(container.querySelector('.prio-high')).toBeTruthy();
    expect(container.textContent).toContain('proj');
    expect(container.querySelector('article').getAttribute('draggable')).toBe('true');
  });
  it('defaults project to "default"', () => {
    const { container } = render(<IssueCard issue={iss({ project_path: '' })} />);
    expect(container.textContent).toContain('default');
  });
  it('selected class', () => {
    mockState.selectedIssueId = 'ISS-1';
    const { container } = render(<IssueCard issue={iss()} />);
    expect(container.querySelector('article').className).toContain('selected');
  });
  it('stop label variants', () => {
    let r = render(<IssueCard issue={iss({ stop_phase: 'full' })} />);
    expect(r.container.textContent).toContain('/full-flow');
    r.unmount();
    r = render(<IssueCard issue={iss({ stop_phase: 'quick' })} />);
    expect(r.container.textContent).toContain('/full-flow_todo:quick');
    r.unmount();
    r = render(<IssueCard issue={iss({ stop_phase: 'plan' })} />);
    expect(r.container.textContent).toContain('/full-flow:plan');
  });
  it('ready shows Start and calls action without selecting', () => {
    const { container } = render(<IssueCard issue={iss()} />);
    const b = container.querySelector('[data-card-action="start"]');
    fireEvent.click(b);
    expect(mockActions.quickCardAction).toHaveBeenCalledWith('start', 'ISS-1');
    expect(mockActions.loadIssueDetail).not.toHaveBeenCalled();
  });
  it('backlog shows Start', () => {
    const { container } = render(<IssueCard issue={iss({ status: 'backlog' })} />);
    expect(container.querySelector('[data-card-action="start"]')).toBeTruthy();
  });
  it('blocked disables start', () => {
    const { container } = render(<IssueCard issue={iss({ blocked_by: ['ISS-9', 'ISS-8'] })} />);
    const b = container.querySelector('[data-card-action="start"]');
    expect(b.disabled).toBe(true);
    expect(b.textContent).toContain('Blocked');
    expect(container.querySelector('.dep-blocked').textContent).toContain('ISS-9, ISS-8');
    fireEvent.click(b);
    expect(mockActions.quickCardAction).not.toHaveBeenCalled();
  });
  it('planning/implementing show Cancel', () => {
    for (const s of ['planning', 'implementing']) {
      const r = render(<IssueCard issue={iss({ status: s })} />);
      const b = r.container.querySelector('[data-card-action="cancel"]');
      fireEvent.click(b);
      expect(mockActions.quickCardAction).toHaveBeenLastCalledWith('cancel', 'ISS-1');
      r.unmount();
    }
  });
  it('failed/cancelled show Retry', () => {
    for (const s of ['failed', 'cancelled']) {
      const r = render(<IssueCard issue={iss({ status: s })} />);
      fireEvent.click(r.container.querySelector('[data-card-action="retry"]'));
      expect(mockActions.quickCardAction).toHaveBeenLastCalledWith('retry', 'ISS-1');
      r.unmount();
    }
  });
  it('done has no action button but has Details', () => {
    const { container } = render(<IssueCard issue={iss({ status: 'done' })} />);
    expect(container.querySelector('[data-card-action="start"]')).toBeNull();
    expect(container.querySelector('[data-card-action="cancel"]')).toBeNull();
    expect(container.querySelector('[data-card-action="retry"]')).toBeNull();
    fireEvent.click(container.querySelector('[data-card-action="details"]'));
    expect(mockActions.quickCardAction).toHaveBeenCalledWith('details', 'ISS-1');
  });
  it('done issue renders clickable PR link and ignores card click', () => {
    const { container } = render(
      <IssueCard issue={iss({ status: 'done', pr_number: 42, pr_url: 'https://github.com/org/repo/pull/42' })} />
    );
    const link = container.querySelector('.ti-pr-link');
    expect(link).toBeTruthy();
    expect(link.getAttribute('href')).toBe('https://github.com/org/repo/pull/42');
    expect(link.textContent).toContain('PR #42');
    fireEvent.click(link);
    expect(mockActions.loadIssueDetail).not.toHaveBeenCalled();
  });
  it('shows STAGE 3: Closeout badge when current_stage is closeout', () => {
    const { container } = render(<IssueCard issue={iss({ status: 'implementing', current_stage: 'closeout' })} />);
    expect(container.querySelector('.ti-status-pill').textContent).toBe('STAGE 3: Closeout');
  });
  it('stage badges', () => {
    let r = render(<IssueCard issue={iss({ status: 'planning', current_stage: 'validating' })} />);
    expect(r.container.querySelector('.ti-status-pill').textContent).toBe('STAGE 0: Validity Check');
    r.unmount();
    r = render(<IssueCard issue={iss({ status: 'planning' })} />);
    expect(r.container.querySelector('.ti-status-pill').textContent).toBe('STAGE 1: /new');
    r.unmount();
    r = render(<IssueCard issue={iss({ status: 'implementing' })} />);
    expect(r.container.querySelector('.ti-status-pill').textContent).toContain('STAGE 2:');
    r.unmount();
    r = render(<IssueCard issue={iss({ status: 'done' })} />);
    expect(r.container.querySelector('.ti-status-pill').textContent).toBe('DONE');
  });
  it('click loads detail; double click opens; button clicks ignored', () => {
    const { container } = render(<IssueCard issue={iss()} />);
    const a = container.querySelector('article');
    fireEvent.click(a);
    expect(mockActions.loadIssueDetail).toHaveBeenCalledWith('ISS-1');
    fireEvent.doubleClick(a);
    expect(mockActions.openDetail).toHaveBeenCalledWith('ISS-1');
    mockActions.openDetail.mockClear();
    fireEvent.doubleClick(container.querySelector('[data-card-action="details"]'));
    expect(mockActions.openDetail).not.toHaveBeenCalled();
  });
  it('dragstart sets id', () => {
    const { container } = render(<IssueCard issue={iss()} />);
    const setData = vi.fn();
    fireEvent.dragStart(container.querySelector('article'), { dataTransfer: { setData } });
    expect(setData).toHaveBeenCalledWith('text/plain', 'ISS-1');
  });
  it('deps met, blocks single, blocks multiple', () => {
    let r = render(<IssueCard issue={iss({ depends_on: ['A', 'B'] })} />);
    expect(r.container.querySelector('.dep-met').textContent).toContain('Deps met (2)');
    r.unmount();
    r = render(<IssueCard issue={iss({ blocks: ['X'] })} />);
    expect(r.container.querySelector('.dep-blocks').textContent).toContain('Blocks X');
    r.unmount();
    r = render(<IssueCard issue={iss({ blocks: ['X', 'Y'] })} />);
    expect(r.container.querySelector('.dep-blocks')).toBeNull();
    expect(r.container.textContent).toContain('X');
  });
  it('source badge, seen count, feature', () => {
    const { container } = render(<IssueCard issue={iss({ source_type: 'next-steps-cartographer', seen_count: 3, feature: 'F' })} />);
    const s = container.querySelector('.ti-source-badge');
    expect(s.textContent.trim()).toBe('cartographer');
    expect(s.className).toContain('src-cartographer');
    expect(container.querySelector('.ti-seen-badge').textContent).toBe('×3');
    expect(container.querySelector('.ti-feature-badge').textContent).toContain('F');
  });
  it('manual source hidden; seen_count 1 hidden', () => {
    const { container } = render(<IssueCard issue={iss({ source_type: 'manual', seen_count: 1 })} />);
    expect(container.querySelector('.ti-source-badge')).toBeNull();
    expect(container.querySelector('.ti-seen-badge')).toBeNull();
  });
  it('diagram badges', () => {
    const cases = { ready: 'diag-ready', generating: 'diag-generating', pending: 'diag-pending', failed: 'diag-failed' };
    for (const [st, cls] of Object.entries(cases)) {
      const r = render(<IssueCard issue={iss({ diagram_status: st, diagram_type: 'erd' })} />);
      expect(r.container.querySelector('.' + cls)).toBeTruthy();
      r.unmount();
    }
    const r = render(<IssueCard issue={iss()} />);
    expect(r.container.querySelector('.ti-diagram-badge')).toBeNull();
  });
  it('worktree tag and max 3 labels', () => {
    const { container } = render(<IssueCard issue={iss({ worktree_path: '/w/tree1', labels: ['a', 'b', 'c', 'd'] })} />);
    expect(container.textContent).toContain('⑂ tree1');
    const txt = container.querySelector('.ti-card-tags').textContent;
    expect(txt).toContain('c');
    expect([...container.querySelectorAll('.ti-tag')].map((e) => e.textContent)).not.toContain('d');
  });
  it('tolerates non-array dependency fields', () => {
    const { container } = render(<IssueCard issue={iss({ blocked_by: 'x', depends_on: null, blocks: {} })} />);
    expect(container.querySelector('[data-card-action="start"]').disabled).toBe(false);
  });
  it('renders description snippet', () => {
    const { container } = render(<IssueCard issue={iss({ description: 'hello world' })} />);
    expect(container.querySelector('.ti-card-desc')).toBeTruthy();
    expect(container.querySelector('.ti-card-desc').textContent).toContain('hello');
  });
});

describe('KanbanView', () => {
  it('renders five columns with empty text and counts', () => {
    const { container } = render(<KanbanView />);
    expect(container.querySelectorAll('.ti-kanban-col').length).toBe(5);
    expect(container.querySelectorAll('.ti-empty-col').length).toBe(5);
    expect(container.querySelector('#colCountBacklog').textContent).toBe('0');
    expect(container.querySelector('.ti-col-active h3').textContent).toContain('/swarm');
  });
  it('active header without swarm', () => {
    mockState.config = { use_swarm: false };
    const { container } = render(<KanbanView />);
    expect(container.querySelector('.ti-col-active h3').textContent).not.toContain('/swarm');
    expect(container.querySelector('.ti-col-active h3').textContent).toContain('/full-flow');
  });
  it('hidden class', () => {
    const { container } = render(<KanbanView hidden />);
    expect(container.querySelector('#kanbanView').className).toContain('hidden');
  });
  it('renders cards and count pagination', () => {
    mockState.kanban.ready = col([iss({ id: 'A' }), iss({ id: 'B' })], { total: 5, hasMore: true });
    const { container } = render(<KanbanView />);
    expect(container.querySelectorAll('#colBodyReady article').length).toBe(2);
    expect(container.querySelector('#colCountReady').textContent).toBe('2/5');
    const btn = container.querySelector('[data-show-more-col="ready"]');
    expect(btn.textContent).toContain('+3');
    expect(btn.textContent).toContain('3 left');
    fireEvent.click(btn);
    expect(mockActions.loadMoreColumn).toHaveBeenCalledWith('ready');
  });
  it('batch capped by pageSize; loading label disables', () => {
    mockState.pageSize = 2;
    mockState.kanban.done = col([iss({ id: 'A', status: 'done' })], { total: 10, hasMore: true, loadingMore: true });
    const { container } = render(<KanbanView />);
    const btn = container.querySelector('[data-show-more-col="done"]');
    expect(btn.disabled).toBe(true);
    expect(btn.textContent).toContain('Loading');
  });
  it('no show more when hasMore false; singular title', () => {
    mockState.kanban.backlog = col([iss({ id: 'A', status: 'backlog' })], { total: 1 });
    const { container } = render(<KanbanView />);
    expect(container.querySelector('[data-show-more-col]')).toBeNull();
    expect(container.querySelector('#colCountBacklog').getAttribute('title')).toBe('1 issue');
  });
  it('drag over toggles class; drop PATCHes and refreshes', async () => {
    apiFetch.mockResolvedValue({});
    const { container } = render(<KanbanView />);
    const body = container.querySelector('[data-drop-status]');
    expect(body).toBeTruthy();
    fireEvent.dragOver(body);
    expect(body.className).toContain('drag-over');
    fireEvent.dragLeave(body);
    expect(body.className).not.toContain('drag-over');
    const status = body.getAttribute('data-drop-status');
    fireEvent.drop(body, { dataTransfer: { getData: () => 'ISS 7' } });
    await waitFor(() => expect(mockActions.refreshAll).toHaveBeenCalled());
    const [url, opts] = apiFetch.mock.calls[0];
    expect(url).toContain('ISS%207');
    expect(opts.method).toBe('PATCH');
    expect(JSON.parse(opts.body)).toEqual({ status });
    expect(mockActions.showToast).toHaveBeenCalledWith(`Moved ISS 7 to ${status}`);
  });
  it('drop with no id does nothing', async () => {
    const { container } = render(<KanbanView />);
    fireEvent.drop(container.querySelector('[data-drop-status]'), { dataTransfer: { getData: () => '' } });
    await Promise.resolve();
    expect(apiFetch).not.toHaveBeenCalled();
  });
  it('drop failure toasts error', async () => {
    apiFetch.mockRejectedValue(new Error('boom'));
    const { container } = render(<KanbanView />);
    fireEvent.drop(container.querySelector('[data-drop-status]'), { dataTransfer: { getData: () => 'X' } });
    await waitFor(() => expect(mockActions.showToast).toHaveBeenCalledWith('boom', true));
    expect(mockActions.refreshAll).not.toHaveBeenCalled();
  });
});

describe('ListView', () => {
  it('empty state, footer hidden', () => {
    const { container } = render(<ListView />);
    expect(container.querySelector('#listTableBody').textContent).toContain('No issues match current filter.');
    expect(container.querySelector('#listPaginationFooter').className).toContain('hidden');
    expect(container.querySelector('#btnListShowMore')).toBeNull();
  });
  it('hidden class', () => {
    const { container } = render(<ListView hidden />);
    expect(container.querySelector('#listView').className).toContain('hidden');
  });
  it('renders rows with data', () => {
    mockState.list = { items: [iss({ labels: ['x'], feature: 'F', updated_at: '2024-01-01T10:00:00Z' }), iss({ id: 'ISS-2', status: 'done', project_path: '' })], total: 2, hasMore: false };
    const { container } = render(<ListView />);
    const rows = container.querySelectorAll('tr[data-row-issue-id]');
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain('T1');
    expect(rows[0].textContent).toContain('pro');
    expect(rows[0].querySelector('.ti-tag').textContent).toBe('x');
    expect(rows[1].textContent).toContain('--');
    expect(rows[1].textContent).toContain('Locked (Done)');
  });
  it('row selected class and click/dblclick', () => {
    mockState.selectedIssueId = 'ISS-1';
    mockState.list = { items: [iss()], total: 1, hasMore: false };
    const { container } = render(<ListView />);
    const row = container.querySelector('tr[data-row-issue-id]');
    expect(row.className).toBe('selected');
    fireEvent.click(row);
    expect(mockActions.loadIssueDetail).toHaveBeenCalledWith('ISS-1');
    fireEvent.doubleClick(row);
    expect(mockActions.openDetail).toHaveBeenCalledWith('ISS-1');
  });
  it('action buttons by status', () => {
    const statuses = { ready: 'start', backlog: 'start', planning: 'cancel', implementing: 'cancel', failed: 'retry', cancelled: 'retry' };
    for (const [s, a] of Object.entries(statuses)) {
      mockState.list = { items: [iss({ status: s })], total: 1, hasMore: false };
      const r = render(<ListView />);
      const b = r.container.querySelector(`[data-card-action="${a}"]`);
      expect(b).toBeTruthy();
      fireEvent.click(b);
      expect(mockActions.quickCardAction).toHaveBeenLastCalledWith(a, 'ISS-1');
      r.unmount();
    }
    expect(mockActions.loadIssueDetail).not.toHaveBeenCalled();
  });
  it('details button', () => {
    mockState.list = { items: [iss()], total: 1, hasMore: false };
    const { container } = render(<ListView />);
    fireEvent.click(container.querySelector('[data-card-action="details"]'));
    expect(mockActions.quickCardAction).toHaveBeenCalledWith('details', 'ISS-1');
  });
  it('blocked and overlap badges', () => {
    mockState.list = { items: [iss({ blocked_by: ['Z'], blocks: ['A', 'B'] })], total: 1, hasMore: false };
    const { container } = render(<ListView />);
    expect(container.querySelector('.dep-blocked').textContent).toContain('Z');
    expect(container.querySelector('.dep-overlap').textContent).toContain('2 depend on this');
  });
  it('blocked ready issue still has enabled Start (no blocked gating in list)', () => {
    mockState.list = { items: [iss({ blocked_by: ['Z'] })], total: 1, hasMore: false };
    const { container } = render(<ListView />);
    expect(container.querySelector('[data-card-action="start"]').disabled).toBe(false);
  });
  it('pagination footer and show more', () => {
    mockState.list = { items: [iss()], total: 6, hasMore: true, loadingMore: false };
    const { container } = render(<ListView />);
    expect(container.querySelector('#listPaginationFooter').className).not.toContain('hidden');
    expect(container.querySelector('.ti-pagination-meta').textContent).toBe('Showing 1 of 6 issues');
    const b = container.querySelector('#btnListShowMore');
    expect(b.textContent).toContain('+5');
    expect(b.textContent).toContain('5 remaining');
    fireEvent.click(b);
    expect(mockActions.loadMoreList).toHaveBeenCalled();
  });
  it('loading more disables button', () => {
    mockState.list = { items: [iss()], total: 6, hasMore: true, loadingMore: true };
    const { container } = render(<ListView />);
    const b = container.querySelector('#btnListShowMore');
    expect(b.disabled).toBe(true);
    expect(b.textContent).toContain('Loading');
  });
});

describe('Board', () => {
  it('kanban mode hides list', () => {
    const { container } = render(<Board />);
    expect(container.querySelector('#kanbanView').className).not.toContain('hidden');
    expect(container.querySelector('#listView').className).toContain('hidden');
    expect(container.querySelector('#issueBoardSection')).toBeTruthy();
  });
  it('list mode hides kanban', () => {
    mockState.viewMode = 'list';
    const { container } = render(<Board />);
    expect(container.querySelector('#kanbanView').className).toContain('hidden');
    expect(container.querySelector('#listView').className).not.toContain('hidden');
  });
});
