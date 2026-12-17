import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react';

let mockCtx;
vi.mock('../src/store/AppContext.jsx', () => ({ useApp: () => mockCtx }));

import Header from '../src/components/Header.jsx';
import HeaderProjectBar from '../src/components/header/HeaderProjectBar.jsx';
import HeaderToggles from '../src/components/header/HeaderToggles.jsx';
import HeaderToolbar from '../src/components/header/HeaderToolbar.jsx';
import PipelineStrip from '../src/components/header/PipelineStrip.jsx';
import TopBarHost from '../src/components/TopBarHost.jsx';
import { API_BASE } from '../src/lib/constants.js';

const mkActions = () => ({
  setProject: vi.fn(), setAllProjects: vi.fn(), toggleAutoQueue: vi.fn(), showToast: vi.fn(),
  refreshAll: vi.fn().mockResolvedValue(undefined), setSearchQuery: vi.fn(), setPriorityFilter: vi.fn(),
  setPageSize: vi.fn(), setViewMode: vi.fn(), openIssueForm: vi.fn(), toggleDaemon: vi.fn(), openConfig: vi.fn(),
});
const mkState = (o = {}) => ({
  activeProject: '/home/u/repo', knownProjects: ['/home/u/other'], allProjects: false, config: null,
  pluginStatus: null, counts: {}, viewMode: 'kanban', kanban: { active: { items: [] } }, list: { items: [] },
  searchQuery: '', priorityFilter: '', pageSize: 20, daemonRunning: false, daemonPid: null, ...o,
});
const setCtx = (s = {}, api) => {
  mockCtx = { state: mkState(s), actions: mkActions(), api: api || vi.fn().mockResolvedValue({}) };
  return mockCtx;
};

beforeEach(() => setCtx());
afterEach(() => { cleanup(); });

describe('HeaderProjectBar', () => {
  it('lists active + known projects with short names', () => {
    const { container } = render(<HeaderProjectBar />);
    const opts = [...container.querySelectorAll('option')];
    expect(opts.map((o) => o.value)).toEqual(['/home/u/repo', '/home/u/other']);
    expect(opts[0].textContent).toBe('u/repo (/home/u/repo)');
  });
  it('dedupes and filters blank/non-string entries', () => {
    setCtx({ knownProjects: ['/home/u/repo', '  ', '', null, 5, '/x'] });
    const { container } = render(<HeaderProjectBar />);
    expect([...container.querySelectorAll('option')].map((o) => o.value)).toEqual(['/home/u/repo', '/x']);
  });
  it('handles missing active project', () => {
    setCtx({ activeProject: null, knownProjects: [] });
    const { container } = render(<HeaderProjectBar />);
    expect(container.querySelectorAll('option').length).toBe(0);
    expect(container.querySelector('select').value).toBe('');
  });
  it('root path option falls back to full path', () => {
    setCtx({ activeProject: '/', knownProjects: [] });
    const { container } = render(<HeaderProjectBar />);
    expect(container.querySelector('option').textContent).toBe('/ (/)');
  });
  it('selecting calls setProject', () => {
    const { container } = render(<HeaderProjectBar />);
    fireEvent.change(container.querySelector('#projectSelect'), { target: { value: '/home/u/other' } });
    expect(mockCtx.actions.setProject).toHaveBeenCalledWith('/home/u/other');
  });
  it('all-projects checkbox reflects and toggles', () => {
    setCtx({ allProjects: true });
    const { container } = render(<HeaderProjectBar />);
    const chk = container.querySelector('#chkAllProjects');
    expect(chk.checked).toBe(true);
    fireEvent.click(chk);
    expect(mockCtx.actions.setAllProjects).toHaveBeenCalledWith(false);
  });
  it('renders label', () => {
    render(<HeaderProjectBar />);
    expect(screen.getByText('ACTIVE PROJECT')).toBeTruthy();
    expect(screen.getByText('All Projects')).toBeTruthy();
  });
});

describe('HeaderToggles', () => {
  it('defaults when config is null', () => {
    const { container } = render(<HeaderToggles />);
    expect(container.querySelector('#autoQueueStateText').textContent).toBe('OFF');
    expect(container.querySelector('#autonomousStateText').textContent).toBe('OFF');
    expect(container.querySelector('#autoQueueSubtext').textContent).toBe('3 concurrent / project · isolated worktrees');
    expect(container.querySelector('#autonomousPhaseSubtext').textContent).toContain('Features first');
  });
  it('reflects config on states', () => {
    setCtx({ config: { auto_queue_enabled: true, autonomous_mode_enabled: true, max_concurrent_per_project: 5, use_worktrees: false } });
    const { container } = render(<HeaderToggles />);
    const b = container.querySelector('#btnToggleAutoQueue');
    expect(b.className).toContain('active');
    expect(b.getAttribute('aria-pressed')).toBe('true');
    expect(container.querySelector('#autoQueueSubtext').textContent).toBe('5 concurrent / project · shared workspace');
    expect(container.querySelector('#autonomousStateText').textContent).toBe('ON');
  });
  it('auto queue click calls action', () => {
    const { container } = render(<HeaderToggles />);
    fireEvent.click(container.querySelector('#btnToggleAutoQueue'));
    expect(mockCtx.actions.toggleAutoQueue).toHaveBeenCalled();
  });
  it('autonomous subtext shows phase and decision', () => {
    setCtx({ config: { autonomous_mode_enabled: true }, pluginStatus: { state: { autonomous_phase: 'features', last_decision: { selected_issue_id: 'ISS-9' } } } });
    const { container } = render(<HeaderToggles />);
    expect(container.querySelector('#autonomousPhaseSubtext').textContent).toBe('Mode: features · ISS-9');
  });
  it('autonomous subtext defaults to idle', () => {
    setCtx({ config: { autonomous_mode_enabled: true }, pluginStatus: { state: {} } });
    const { container } = render(<HeaderToggles />);
    expect(container.querySelector('#autonomousPhaseSubtext').textContent).toBe('Mode: idle');
  });
  it('phase ignored when autonomous off', () => {
    setCtx({ config: {}, pluginStatus: { state: { autonomous_phase: 'x' } } });
    const { container } = render(<HeaderToggles />);
    expect(container.querySelector('#autonomousPhaseSubtext').textContent).toContain('Features first');
  });
  it('toggle autonomous PATCHes config, toasts, refreshes', async () => {
    const { container } = render(<HeaderToggles />);
    fireEvent.click(container.querySelector('#btnToggleAutonomous'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    expect(mockCtx.api).toHaveBeenCalledWith(`${API_BASE}/config`, { method: 'PATCH', body: JSON.stringify({ autonomous_mode_enabled: true }) });
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Autonomous Spec Loop ENABLED');
  });
  it('toggle autonomous off sends false / DISABLED', async () => {
    setCtx({ config: { autonomous_mode_enabled: true } });
    const { container } = render(<HeaderToggles />);
    fireEvent.click(container.querySelector('#btnToggleAutonomous'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalled());
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Autonomous Spec Loop DISABLED');
    expect(JSON.parse(mockCtx.api.mock.calls[0][1].body)).toEqual({ autonomous_mode_enabled: false });
  });
  it('toggle autonomous error toasts', async () => {
    const api = vi.fn().mockRejectedValue(new Error('boom'));
    setCtx({}, api);
    const { container } = render(<HeaderToggles />);
    fireEvent.click(container.querySelector('#btnToggleAutonomous'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('boom', true));
    expect(mockCtx.actions.refreshAll).not.toHaveBeenCalled();
  });
});

describe('HeaderToolbar', () => {
  it('renders search, filters and view buttons', () => {
    setCtx({ searchQuery: 'abc', priorityFilter: 'high', pageSize: 50, viewMode: 'list' });
    const { container } = render(<HeaderToolbar />);
    expect(container.querySelector('#searchInput').value).toBe('abc');
    expect(container.querySelector('#priorityFilter').value).toBe('high');
    expect(container.querySelector('#pageSizeSelect').value).toBe('50');
    expect(container.querySelector('#btnViewList').className).toContain('active');
    expect(container.querySelector('#btnViewKanban').className).not.toContain('active');
  });
  it('kanban active by default', () => {
    const { container } = render(<HeaderToolbar />);
    expect(container.querySelector('#btnViewKanban').className).toContain('active');
  });
  it('search change', () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.change(container.querySelector('#searchInput'), { target: { value: 'zz' } });
    expect(mockCtx.actions.setSearchQuery).toHaveBeenCalledWith('zz');
  });
  it('priority change', () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.change(container.querySelector('#priorityFilter'), { target: { value: 'low' } });
    expect(mockCtx.actions.setPriorityFilter).toHaveBeenCalledWith('low');
  });
  it('page size parsed as int', () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.change(container.querySelector('#pageSizeSelect'), { target: { value: '100' } });
    expect(mockCtx.actions.setPageSize).toHaveBeenCalledWith(100);
  });
  it('view mode buttons', () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnViewList'));
    fireEvent.click(container.querySelector('#btnViewKanban'));
    expect(mockCtx.actions.setViewMode.mock.calls).toEqual([['list'], ['kanban']]);
  });
  it('new issue opens form', () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnNewIssue'));
    expect(mockCtx.actions.openIssueForm).toHaveBeenCalledWith('create');
  });
  it('Decide Next posts cycle and toasts mode', async () => {
    setCtx({}, vi.fn().mockResolvedValue({ mode: 'features' }));
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnDecideNext'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    const [url, opts] = mockCtx.api.mock.calls[0];
    expect(url).toBe(`${API_BASE}/autonomous/cycle`);
    expect(opts.method).toBe('POST');
    expect(JSON.parse(opts.body)).toEqual({ project_path: '/home/u/repo' });
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Autonomous cycle: features');
  });
  it('response message overrides fallback', async () => {
    setCtx({}, vi.fn().mockResolvedValue({ message: 'custom' }));
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnSyncSpec'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('custom'));
  });
  it('Sync Spec payload and fallback toast', async () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnSyncSpec'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Spec sync triggered'));
    expect(mockCtx.api.mock.calls[0][0]).toBe(`${API_BASE}/hooks/spec-changed`);
    expect(JSON.parse(mockCtx.api.mock.calls[0][1].body)).toEqual({ project_path: '/home/u/repo', force: true });
  });
  it('Post-PR scan', async () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnRunPostPR'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Triggered post-PR analyzers'));
    expect(mockCtx.api.mock.calls[0][0]).toBe(`${API_BASE}/hooks/pr-completed`);
  });
  it('Sync Runs ticks', async () => {
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnTickNow'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Synchronized active runs'));
    expect(JSON.parse(mockCtx.api.mock.calls[0][1].body)).toEqual({ action: 'tick', payload: {} });
  });
  it('omits project_path when no active project', async () => {
    setCtx({ activeProject: '' });
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnSyncSpec'));
    await waitFor(() => expect(mockCtx.api).toHaveBeenCalled());
    expect(JSON.parse(mockCtx.api.mock.calls[0][1].body)).toEqual({ force: true });
  });
  it('api failure toasts error and skips refresh', async () => {
    setCtx({}, vi.fn().mockRejectedValue(new Error('nope')));
    const { container } = render(<HeaderToolbar />);
    fireEvent.click(container.querySelector('#btnTickNow'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('nope', true));
    expect(mockCtx.actions.refreshAll).not.toHaveBeenCalled();
  });
  it('shows running signal on Post-PR Scan button when analyzers are active', () => {
    setCtx({
      pluginStatus: {
        state: {
          active_analyzers: [
            {
              id: 'anl-1',
              kind: 'next-steps-cartographer',
              project_path: '/home/u/repo',
              trigger_source: 'post_pr',
              label: 'PR #42',
              status: 'running',
              last_step_index: 2,
            },
          ],
        },
      },
    });
    const { container } = render(<HeaderToolbar />);
    const btn = container.querySelector('#btnRunPostPR');
    expect(btn.className).toContain('ti-btn-running');
    expect(btn.textContent).toContain('Scanning…');
    expect(btn.querySelector('.ti-live-dot')).toBeTruthy();
    expect(btn.title).toContain('Cartographer (PR #42 · step 3)');
  });
  it('shows immediate spinner while Post-PR Scan request is in flight', async () => {
    let resolveApi;
    const pendingApi = vi.fn(() => new Promise((res) => { resolveApi = res; }));
    setCtx({}, pendingApi);
    const { container } = render(<HeaderToolbar />);
    const btn = container.querySelector('#btnRunPostPR');
    fireEvent.click(btn);
    expect(btn.disabled).toBe(true);
    expect(btn.className).toContain('ti-btn-running');
    expect(btn.querySelector('.ti-btn-spinner')).toBeTruthy();
    resolveApi({ message: 'Triggered' });
    await waitFor(() => expect(btn.disabled).toBe(false));
  });
});

describe('PipelineStrip', () => {
  const txt = (c) => c.querySelector('#activeRunText').textContent;
  it('idle state, no auto queue', () => {
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toBe('Slots idle (0/3 active · worktrees enabled)');
    expect(container.querySelector('#activeRunBanner').className).not.toContain('running');
  });
  it('idle shared workspace', () => {
    setCtx({ config: { use_worktrees: false } });
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toBe('Slots idle (0/3 active · shared)');
  });
  it('armed when auto queue on', () => {
    setCtx({ config: { auto_queue_enabled: true, max_concurrent_per_project: 2 } });
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toBe('Auto-Queue armed · waiting for Ready issues (0/2 active)');
  });
  it('shows counts', () => {
    setCtx({ counts: { ready: 4, done: 9 } });
    const { container } = render(<PipelineStrip />);
    expect(container.querySelector('#countReadyBadge').textContent).toBe('4');
    expect(container.querySelector('#countDoneBadge').textContent).toBe('9');
  });
  it('counts default to 0 when missing', () => {
    setCtx({ counts: undefined });
    const { container } = render(<PipelineStrip />);
    expect(container.querySelector('#countReadyBadge').textContent).toBe('0');
  });
  it('swarm title and legacy title', () => {
    const a = render(<PipelineStrip />);
    expect(a.container.querySelector('#pipeChipFlow').title).toContain('/swarm');
    expect(a.container.querySelector('#pipeChipFlow').textContent).toContain('/swarm');
    cleanup();
    setCtx({ config: { use_swarm: false } });
    const b = render(<PipelineStrip />);
    expect(b.container.querySelector('#pipeChipFlow').title).toContain('legacy /full-flow');
  });
  it('kanban running issues with worktree & stage', () => {
    setCtx({
      counts: { planning: 2, implementing: 1 },
      kanban: { active: { items: [
        { id: 'A', status: 'planning', current_stage: 'validating' },
        { id: 'B', status: 'planning', worktree_path: '/tmp/wt/b-tree' },
        { id: 'C', status: 'implementing' },
        { id: 'D', status: 'todo' },
      ] } },
    });
    const { container } = render(<PipelineStrip />);
    const t = txt(container);
    expect(t.startsWith('Running 3/3:')).toBe(true);
    expect(t).toContain('A (validity-check)');
    expect(t).toContain('B (/new @b-tree)');
    expect(t).toContain('C (');
    expect(container.querySelector('#activeRunBanner').className).toContain('running');
    expect(container.querySelector('#pipeChipValidate').className).toContain('active-stage');
    expect(container.querySelector('#pipeChipNew').className).toContain('active-stage');
    expect(container.querySelector('#pipeChipFlow').className).toContain('active-stage');
  });
  it('new stage count never negative; chips inactive', () => {
    setCtx({ counts: { planning: 0 }, kanban: { active: { items: [{ id: 'A', status: 'planning', current_stage: 'validating' }] } } });
    const { container } = render(<PipelineStrip />);
    expect(container.querySelector('#pipeChipNew').className).not.toContain('active-stage');
    expect(container.querySelector('#pipeChipValidate').className).toContain('active-stage');
  });
  it('list view uses list items', () => {
    setCtx({ viewMode: 'list', list: { items: [{ id: 'L1', status: 'planning' }, { id: 'L2', status: 'done' }] },
      kanban: { active: { items: [{ id: 'K', status: 'planning' }] } } });
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toContain('Running 1/3: L1');
    expect(txt(container)).not.toContain('K (');
  });
  it('falls back to plugin active_runs', () => {
    setCtx({ pluginStatus: { state: { active_runs: { r1: { issue_id: 'X1', stage: 'impl' }, r2: { issue_id: 'X2' } } } } });
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toBe('Running 2/3: X1 (impl) · X2 (active)');
    expect(container.querySelector('#activeRunBanner').className).toContain('running');
  });
  it('empty active_runs stays idle', () => {
    setCtx({ pluginStatus: { state: { active_runs: {} } } });
    const { container } = render(<PipelineStrip />);
    expect(txt(container)).toContain('Slots idle');
    expect(container.querySelector('#activeAnalyzerBanner')).toBeNull();
  });
  it('shows active analyzer banner for running cartographer and code-improve', () => {
    setCtx({
      pluginStatus: {
        state: {
          active_analyzers: [
            {
              id: 'anl-1',
              kind: 'next-steps-cartographer',
              project_path: '/home/u/repo',
              conversation_id: '11111111-1111-4111-8111-111111111111',
              trigger_source: 'post_pr',
              label: 'PR #42',
              status: 'running',
              last_step_index: 1,
            },
            {
              id: 'anl-2',
              kind: 'code-improve',
              project_path: '/home/u/repo',
              conversation_id: '22222222-2222-4222-8222-222222222222',
              trigger_source: 'manual_pr_scan',
              label: 'PR #42',
              status: 'running',
              last_step_index: -1,
            },
            {
              id: 'anl-other',
              kind: 'code-improve',
              project_path: '/home/u/other',
              conversation_id: '33333333-3333-4333-8333-333333333333',
              trigger_source: 'post_pr',
              label: 'PR #99',
              status: 'running',
            },
          ],
        },
      },
    });
    const { container } = render(<PipelineStrip />);
    const banner = container.querySelector('#activeAnalyzerBanner');
    expect(banner).toBeTruthy();
    expect(banner.className).toContain('running');
    expect(container.querySelector('#activeAnalyzerText').textContent).toBe(
      'Analyzing: Cartographer (PR #42 · step 2) · Code Improve (PR #42)'
    );
  });
});

describe('Header', () => {
  it('composes sub-components', () => {
    const { container } = render(<Header />);
    expect(container.querySelector('#pluginHeader')).toBeTruthy();
    expect(container.querySelector('#projectSelect')).toBeTruthy();
    expect(container.querySelector('#btnToggleAutoQueue')).toBeTruthy();
    expect(container.querySelector('#searchInput')).toBeTruthy();
    expect(container.querySelector('.ti-pipeline-strip')).toBeTruthy();
  });
});

describe('TopBarHost', () => {
  it('renders TopBar with plugin title and wires callbacks', () => {
    const { container } = render(<TopBarHost />);
    expect(container.querySelector('#topbarContainer')).toBeTruthy();
    expect(container.querySelector('.gravitron-brand-title').textContent).toBe('Todo Issues');
    fireEvent.click(container.querySelector('#gvDaemonToggle'));
    fireEvent.click(container.querySelector('#gvBtnConfig'));
    expect(mockCtx.actions.toggleDaemon).toHaveBeenCalledWith(true);
    expect(mockCtx.actions.openConfig).toHaveBeenCalled();
  });
  it('syncs daemon status and truncated last event', () => {
    setCtx({ daemonRunning: true, daemonPid: 42, pluginStatus: { state: { last_event: 'e'.repeat(60) } } });
    const { container } = render(<TopBarHost />);
    expect(container.querySelector('#gvDaemonToggle').className).toContain('running');
    expect(container.querySelector('#gvDaemonText').textContent).toBe('Daemon Running (42)');
    expect(container.querySelector('#gvStateText').textContent).toBe('e'.repeat(48));
    fireEvent.click(container.querySelector('#gvDaemonToggle'));
    expect(mockCtx.actions.toggleDaemon).toHaveBeenCalledWith(false);
  });
  it('defaults event to Ready when pluginStatus has empty state', () => {
    setCtx({ pluginStatus: { state: {} } });
    const { container } = render(<TopBarHost />);
    expect(container.querySelector('#gvStateText').textContent).toBe('Ready');
  });
  it('shows Initializing when pluginStatus is null', () => {
    const { container } = render(<TopBarHost />);
    expect(container.querySelector('#gvStateText').textContent).toBe('Initializing');
  });
});
