import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react';

let mockApi = vi.fn();
let mockState = {};
let mockActions = {};

vi.mock('../src/store/AppContext.jsx', () => ({
  useApp: () => ({ api: mockApi, state: mockState, actions: mockActions }),
}));

import useDraft from '../src/components/detail/useDraft.js';
import { EventsList, RunsList } from '../src/components/dock/DockTimeline.jsx';
import Dock from '../src/components/Dock.jsx';
import InlineDiagram from '../src/components/detail/InlineDiagram.jsx';
import DiagramModal from '../src/components/DiagramModal.jsx';
import IssueDetailModal from '../src/components/IssueDetailModal.jsx';
import SteeringCard from '../src/components/detail/SteeringCard.jsx';
import RecentTranscript, { selectRecentTranscriptParts } from '../src/components/detail/RecentTranscript.jsx';

function resetMocks(overrides = {}) {
  mockApi = vi.fn(async () => ({ message: 'ok' }));
  mockActions = {
    closeDetail: vi.fn(),
    closeDiagram: vi.fn(),
    openDiagram: vi.fn(),
    openIssueForm: vi.fn(),
    selectIssue: vi.fn(async () => {}),
    refreshAll: vi.fn(async () => {}),
    refreshIssues: vi.fn(async () => {}),
    loadIssueDetail: vi.fn(async () => {}),
    quickCardAction: vi.fn(),
    showToast: vi.fn(),
    ...(overrides.actions || {}),
  };
  mockState = {
    config: { use_swarm: true },
    ui: { detailOpen: true, diagram: null },
    selectedDetail: null,
    selectedTranscript: null,
    ...(overrides.state || {}),
  };
}

const makeIssue = (overrides = {}) => ({
  id: 'TI-42',
  title: 'Implement detail tests',
  status: 'todo',
  priority: 'high',
  model_tier: 'gemini-3.8-flash-high',
  stop_phase: 'full',
  auto_queue_eligible: false,
  diagram_status: 'none',
  diagram_type: '',
  diagram_error: '',
  description: 'Some **bold** description',
  acceptance_criteria: ['First criterion', 'Second `code` criterion'],
  last_error: '',
  conversation_id: '',
  worktree_path: '',
  ...overrides,
});

beforeEach(() => {
  resetMocks();
});

afterEach(() => {
  cleanup();
});

/* ------------------------------------------------------------------ */
/* useDraft                                                           */
/* ------------------------------------------------------------------ */
describe('useDraft', () => {
  function DraftHarness({ serverValue, issueKey }) {
    const [draft, setDraft] = useDraft(serverValue, issueKey);
    return (
      <div>
        <span data-testid="draft">{String(draft)}</span>
        <button type="button" onClick={() => setDraft('edited')}>
          Edit
        </button>
      </div>
    );
  }

  it('initializes with serverValue and updates locally', () => {
    render(<DraftHarness serverValue="initial" issueKey="TI-1" />);
    expect(screen.getByTestId('draft').textContent).toBe('initial');
    fireEvent.click(screen.getByText('Edit'));
    expect(screen.getByTestId('draft').textContent).toBe('edited');
  });

  it('re-syncs when serverValue or key changes', () => {
    const { rerender } = render(<DraftHarness serverValue="v1" issueKey="TI-1" />);
    fireEvent.click(screen.getByText('Edit'));
    expect(screen.getByTestId('draft').textContent).toBe('edited');

    rerender(<DraftHarness serverValue="v2" issueKey="TI-1" />);
    expect(screen.getByTestId('draft').textContent).toBe('v2');

    fireEvent.click(screen.getByText('Edit'));
    rerender(<DraftHarness serverValue="v2" issueKey="TI-2" />);
    expect(screen.getByTestId('draft').textContent).toBe('v2');
  });
});

/* ------------------------------------------------------------------ */
/* DockTimeline                                                       */
/* ------------------------------------------------------------------ */
describe('DockTimeline', () => {
  it('renders empty states for EventsList and RunsList', () => {
    const { container } = render(
      <div>
        <EventsList events={[]} />
        <RunsList runs={[]} />
      </div>,
    );
    expect(container.textContent).toContain('No events recorded yet.');
    expect(container.textContent).toContain('No workflow runs executed yet.');
  });

  it('renders events in reverse chronological order', () => {
    const events = [
      { id: 1, event_type: 'CREATED', message: 'First', created_at: '2026-01-01T10:00:00Z' },
      { id: 2, event_type: 'STARTED', message: 'Second', created_at: '2026-01-01T10:05:00Z' },
    ];
    const { container } = render(<EventsList events={events} />);
    const items = container.querySelectorAll('.ti-timeline-item');
    expect(items.length).toBe(2);
    expect(items[0].textContent).toContain('STARTED');
    expect(items[0].textContent).toContain('Second');
    expect(items[1].textContent).toContain('CREATED');
  });

  it('renders runs with metadata, truncated conversation_id, and error_message', () => {
    const runs = [
      {
        id: 'run-1',
        stage: 'new',
        status: 'failed',
        model_tier: 'flash',
        stop_phase: 'full',
        last_step_index: 3,
        conversation_id: 'abcdef1234567890',
        started_at: '2026-01-01T10:00:00Z',
        error_message: 'Boom!',
      },
    ];
    const { container } = render(<RunsList runs={runs} />);
    expect(container.textContent).toContain('run-1 · stage:new · FAILED');
    expect(container.textContent).toContain('model=flash | stop_phase=full | steps=3 | conv=abcdef12');
    expect(container.textContent).toContain('Boom!');
  });
});

/* ------------------------------------------------------------------ */
/* Dock                                                               */
/* ------------------------------------------------------------------ */
describe('Dock', () => {
  it('renders collapsed by default with no issue selected', () => {
    const { container } = render(<Dock />);
    const section = container.querySelector('#telemetryStream');
    expect(section.className).toContain('collapsed');
    expect(container.querySelector('#dockIssueLabel').textContent).toBe('No issue selected');
    expect(container.querySelector('#dockToggleLabel').textContent).toBe('▲ Expand');
    expect(document.documentElement.style.getPropertyValue('--ti-dock-height')).toBe('48px');
  });

  it('displays selected issue, event/run counts, and toggles expand/collapse', () => {
    mockState.selectedDetail = {
      issue: makeIssue({ id: 'TI-7', title: 'Dock test' }),
      events: [{ id: 1, event_type: 'NOTE', message: 'hi' }],
      runs: [{ id: 'r1', stage: '1', status: 'done', model_tier: 'm', stop_phase: 'full', last_step_index: 0 }],
    };
    const { container } = render(<Dock />);
    expect(container.querySelector('#dockIssueLabel').textContent).toBe('TI-7 · Dock test');
    expect(container.querySelector('#eventCountSpan').textContent).toBe('1');
    expect(container.querySelector('#runCountSpan').textContent).toBe('1');

    fireEvent.click(container.querySelector('#btnDockToggle'));
    expect(container.querySelector('#telemetryStream').className).not.toContain('collapsed');
    expect(container.querySelector('#dockToggleLabel').textContent).toBe('▼ Collapse');
    expect(document.documentElement.style.getPropertyValue('--ti-dock-height')).toBe('360px');

    fireEvent.click(container.querySelector('#btnDockToggle'));
    expect(container.querySelector('#telemetryStream').className).toContain('collapsed');
    expect(document.documentElement.style.getPropertyValue('--ti-dock-height')).toBe('48px');
  });

  it('switches tabs and expands dock when collapsed', () => {
    const { container } = render(<Dock />);
    const eventsBtn = container.querySelector('button[data-tab="events"]');
    fireEvent.click(eventsBtn);
    expect(container.querySelector('#telemetryStream').className).not.toContain('collapsed');
    expect(container.querySelector('#tabPanelEvents').className).not.toContain('hidden');
    expect(container.querySelector('#tabPanelTranscript').className).toContain('hidden');
  });

  it('maximizes to tall height on Tall button click', () => {
    const { container } = render(<Dock />);
    fireEvent.click(container.querySelector('#btnDockMaximize'));
    const expected = `${Math.round(window.innerHeight * 0.72)}px`;
    expect(document.documentElement.style.getPropertyValue('--ti-dock-height')).toBe(expected);
  });

  it('renders LiveTranscript with records from selectedTranscript', () => {
    mockState.selectedDetail = { issue: makeIssue(), events: [], runs: [] };
    mockState.selectedTranscript = {
      records: [{ type: 'PLANNER_RESPONSE', step_index: 1, content: 'hello transcript' }],
    };

    const { container } = render(<Dock />);
    expect(container.querySelector('.gv-tr-shell')).toBeTruthy();
    expect(container.querySelector('[data-gv-role="step-count"]').textContent).toBe('1 steps');
    expect(container.querySelector('.gv-tr-viewport').textContent).toContain('hello transcript');
  });
});

/* ------------------------------------------------------------------ */
/* InlineDiagram                                                      */
/* ------------------------------------------------------------------ */
describe('InlineDiagram', () => {
  it('hides box and prevents link navigation when diagram is not ready', () => {
    const issue = makeIssue({ diagram_status: 'none' });
    const { container } = render(
      <InlineDiagram issue={issue} collapsed={false} onToggle={vi.fn()} onExpand={vi.fn()} />,
    );
    expect(container.querySelector('#drawerInlineDiagramBox').className).toContain('hidden');
    const link = container.querySelector('#linkInlineDiagramFull');
    expect(link.getAttribute('href')).toBe('#');
    const ev = new MouseEvent('click', { bubbles: true, cancelable: true });
    link.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(true);
  });

  it('shows diagram path, loads iframe src when ready and expanded, and fires callbacks', () => {
    const onToggle = vi.fn();
    const onExpand = vi.fn();
    const issue = makeIssue({
      id: 'TI-99',
      diagram_status: 'ready',
      diagram_type: 'architecture',
      diagram_updated_at: '2026-01-02T00:00:00Z',
    });
    const { container, rerender } = render(
      <InlineDiagram issue={issue} collapsed={false} onToggle={onToggle} onExpand={onExpand} />,
    );
    expect(container.querySelector('#drawerInlineDiagramBox').className).not.toContain('hidden');
    expect(container.querySelector('#drawerInlineDiagramPath').textContent).toBe(
      'sidecar/diagrams/TI-99/diagram.html (architecture)',
    );
    const iframe = container.querySelector('#drawerInlineDiagramIframe');
    expect(iframe.getAttribute('src')).toContain('/issues/TI-99/diagram?v=');
    expect(container.querySelector('#inlineDiagramToggleText').textContent).toBe('▼ Hide Preview');

    fireEvent.click(container.querySelector('#btnToggleInlineDiagram'));
    expect(onToggle).toHaveBeenCalledTimes(1);
    fireEvent.click(container.querySelector('#btnExpandInlineDiagram'));
    expect(onExpand).toHaveBeenCalledTimes(1);

    rerender(<InlineDiagram issue={issue} collapsed={true} onToggle={onToggle} onExpand={onExpand} />);
    expect(container.querySelector('#drawerInlineDiagramFrameWrap').className).toContain('hidden');
    expect(container.querySelector('#inlineDiagramToggleText').textContent).toBe('▶ Show Preview');
  });
});

/* ------------------------------------------------------------------ */
/* DiagramModal                                                       */
/* ------------------------------------------------------------------ */
describe('DiagramModal', () => {
  it('renders closed when state.ui.diagram is null', () => {
    const { container } = render(<DiagramModal />);
    expect(container.querySelector('#diagramModal')).toBeNull();
  });

  it('renders diagram details, sets iframe src, and closes on close button', () => {
    mockState.ui.diagram = {
      issueId: 'TI-55',
      title: 'System Overview',
      url: '/api/issues/TI-55/diagram?t=123',
      type: 'workflow',
    };
    const { container } = render(<DiagramModal />);
    expect(container.querySelector('#diagramModalIssueId').textContent).toBe('TI-55');
    expect(container.querySelector('#diagramModalTitle').textContent).toBe('System Overview');
    expect(container.querySelector('#diagramModalType').textContent).toBe('WORKFLOW');
    expect(container.querySelector('#diagramIframe').getAttribute('src')).toBe('/api/issues/TI-55/diagram?t=123');

    fireEvent.click(container.querySelector('#btnCloseDiagramModal'));
    expect(mockActions.closeDiagram).toHaveBeenCalledTimes(1);
  });

  it('regenerates diagram and refreshes on success', async () => {
    mockState.ui.diagram = { issueId: 'TI-55', title: 'X', url: '/u', type: 'archify' };
    mockState.selectedDetail = {
      issue: makeIssue({ id: 'TI-55', diagram_type: 'sequence', model_tier: 'pro' }),
    };
    mockApi.mockResolvedValueOnce({ message: 'Regenerating!' });

    const { container } = render(<DiagramModal />);
    fireEvent.click(container.querySelector('#btnModalRegenerateDiagram'));

    expect(mockActions.closeDiagram).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-55/diagram/generate');
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({
      force: true,
      diagram_type: 'sequence',
      model_tier: 'pro',
    });
    expect(mockActions.showToast).toHaveBeenCalledWith('Regenerating!');
    expect(mockActions.refreshAll).toHaveBeenCalledTimes(1);
  });

  it('shows error toast when regenerate fails', async () => {
    mockState.ui.diagram = { issueId: 'TI-55', title: 'X', url: '/u' };
    mockApi.mockRejectedValueOnce(new Error('Network down'));

    const { container } = render(<DiagramModal />);
    fireEvent.click(container.querySelector('#btnModalRegenerateDiagram'));

    await waitFor(() => expect(mockActions.showToast).toHaveBeenCalledWith('Network down', true));
  });
});

/* ------------------------------------------------------------------ */
/* IssueDetailModal                                                   */
/* ------------------------------------------------------------------ */
describe('IssueDetailModal', () => {
  it('renders empty state when no issue is selected', () => {
    const { container } = render(<IssueDetailModal />);
    expect(container.querySelector('#drawerIssueId').textContent).toBe('No Issue Selected');
    expect(container.querySelector('#drawerStatusPill').textContent).toBe('IDLE');
    expect(container.querySelector('#drawerPriorityPill').textContent).toBe('--');
    expect(container.querySelector('#btnEditSelectedIssue').disabled).toBe(true);
    expect(container.querySelector('#btnDeleteSelectedIssue').disabled).toBe(true);
    expect(container.querySelector('#drawerCriteriaBox').className).toContain('hidden');
  });

  it('renders issue details, error box, markdown, and acceptance criteria', () => {
    const issue = makeIssue({ last_error: 'Something failed' });
    mockState.selectedDetail = { issue, events: [], runs: [] };
    const { container } = render(<IssueDetailModal />);

    expect(container.querySelector('#drawerIssueId').textContent).toBe('TI-42');
    expect(container.querySelector('#drawerStatusPill').textContent).toBe('TODO');
    expect(container.querySelector('#drawerPriorityPill').textContent).toBe('HIGH');
    expect(container.querySelector('#drawerIssueTitle').textContent).toBe('Implement detail tests');
    expect(container.querySelector('#drawerErrorBox').className).not.toContain('hidden');
    expect(container.querySelector('#drawerErrorBox').textContent).toBe('Something failed');
    expect(container.querySelector('#drawerCriteriaBox').className).not.toContain('hidden');
    expect(container.querySelectorAll('#drawerCriteriaList li').length).toBe(2);
  });

  it('opens edit form on Edit click and deletes issue on Delete click', async () => {
    const issue = makeIssue({ id: 'TI-88' });
    mockState.selectedDetail = { issue, events: [], runs: [] };
    const { container } = render(<IssueDetailModal />);

    fireEvent.click(container.querySelector('#btnEditSelectedIssue'));
    expect(mockActions.openIssueForm).toHaveBeenCalledWith('edit', issue);

    fireEvent.click(container.querySelector('#btnDeleteSelectedIssue'));
    await waitFor(() =>
      expect(mockApi).toHaveBeenCalledWith(expect.stringContaining('/issues/TI-88'), { method: 'DELETE' }),
    );
    expect(mockActions.showToast).toHaveBeenCalledWith('Deleted TI-88');
    expect(mockActions.selectIssue).toHaveBeenCalledWith(null);
    expect(mockActions.closeDetail).toHaveBeenCalledTimes(1);
    expect(mockActions.refreshAll).toHaveBeenCalledTimes(1);
  });

  it('opens diagram modal from InlineDiagram expand button when diagram is ready', () => {
    const issue = makeIssue({ id: 'TI-77', title: 'Diag', diagram_status: 'ready', diagram_type: 'sequence' });
    mockState.selectedDetail = { issue, events: [], runs: [] };
    const { container } = render(<IssueDetailModal />);

    fireEvent.click(container.querySelector('#btnExpandInlineDiagram'));
    expect(mockActions.openDiagram).toHaveBeenCalledWith(
      expect.objectContaining({
        issueId: 'TI-77',
        title: 'Diag',
        type: 'SEQUENCE',
      }),
    );
  });
});

/* ------------------------------------------------------------------ */
/* SteeringCard                                                       */
/* ------------------------------------------------------------------ */
describe('SteeringCard', () => {
  it('disables all controls when issue is null', () => {
    const { container } = render(<SteeringCard issue={null} onExpandDiagram={vi.fn()} />);
    expect(container.querySelector('#drawerAutoQueueCheck').disabled).toBe(true);
    expect(container.querySelector('#drawerModelSelect').disabled).toBe(true);
    expect(container.querySelector('#btnDrawerStart').disabled).toBe(true);
    expect(container.querySelector('#btnDrawerCancel').disabled).toBe(true);
    expect(container.querySelector('#steerMessageInput').disabled).toBe(true);
    expect(container.querySelector('#drawerCidBadge').textContent).toBe('No conversation');
  });

  it('patches model_tier on blur and reverts on API error', async () => {
    const issue = makeIssue({ model_tier: 'flash' });
    const { container } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);
    const input = container.querySelector('#drawerModelSelect');

    fireEvent.change(input, { target: { value: 'pro' } });
    fireEvent.blur(input);

    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({ model_tier: 'pro' });
    expect(mockActions.refreshIssues).toHaveBeenCalledTimes(1);

    // Now test revert on error
    mockApi.mockRejectedValueOnce(new Error('Invalid model'));
    fireEvent.change(input, { target: { value: 'bad-model' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(mockActions.showToast).toHaveBeenCalledWith('Invalid model', true));
    expect(input.value).toBe('flash');
  });

  it('patches stop_phase, status, priority, and auto_queue_eligible', async () => {
    const issue = makeIssue();
    const { container } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);

    fireEvent.change(container.querySelector('#drawerStopPhaseSelect'), { target: { value: 'quick' } });
    fireEvent.change(container.querySelector('#drawerStatusSelect'), { target: { value: 'ready' } });
    fireEvent.change(container.querySelector('#drawerPrioritySelect'), { target: { value: 'critical' } });
    fireEvent.click(container.querySelector('#drawerAutoQueueCheck'));

    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(4));
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({ stop_phase: 'quick' });
    expect(JSON.parse(mockApi.mock.calls[1][1].body)).toEqual({ status: 'ready' });
    expect(JSON.parse(mockApi.mock.calls[2][1].body)).toEqual({ priority: 'critical' });
    expect(JSON.parse(mockApi.mock.calls[3][1].body)).toEqual({ auto_queue_eligible: true });
  });

  it('handles Start, Ready, Retry, and Cancel actions', async () => {
    const issue = makeIssue({ status: 'todo' });
    const { container, rerender } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);

    expect(container.querySelector('#btnDrawerStart').textContent).toContain('/swarm + /full-flow_todo');
    expect(container.querySelector('#btnDrawerCancel').disabled).toBe(true);

    fireEvent.click(container.querySelector('#btnDrawerStart'));
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-42/start');

    fireEvent.click(container.querySelector('#btnDrawerReady'));
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2));
    expect(JSON.parse(mockApi.mock.calls[1][1].body)).toEqual({ status: 'ready' });

    fireEvent.click(container.querySelector('#btnDrawerRetry'));
    expect(mockActions.quickCardAction).toHaveBeenCalledWith('retry', 'TI-42');

    // Running state enables Cancel and disables Start/Ready/Retry
    const runningIssue = makeIssue({ status: 'implementing' });
    rerender(<SteeringCard issue={runningIssue} onExpandDiagram={vi.fn()} />);
    expect(container.querySelector('#btnDrawerStart').disabled).toBe(true);
    expect(container.querySelector('#btnDrawerCancel').disabled).toBe(false);
    fireEvent.click(container.querySelector('#btnDrawerCancel'));
    expect(mockActions.quickCardAction).toHaveBeenCalledWith('cancel', 'TI-42');
  });

  it('renders diagram status badge, error, and triggers diagram generation', async () => {
    const issue = makeIssue({ diagram_status: 'failed', diagram_error: 'Archify crashed' });
    const { container } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);

    expect(container.querySelector('#drawerDiagramBadge').textContent).toBe('FAILED');
    expect(container.querySelector('#drawerDiagramError').className).not.toContain('hidden');
    expect(container.querySelector('#drawerDiagramError').textContent).toBe('Archify crashed');

    fireEvent.change(container.querySelector('#drawerDiagramTypeSelect'), { target: { value: 'workflow' } });
    fireEvent.click(container.querySelector('#btnRegenerateDiagram'));

    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-42/diagram/generate');
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({
      force: true,
      diagram_type: 'workflow',
      model_tier: 'gemini-3.8-flash-high',
    });
  });

  it('sends live steering message when conversation_id is present', async () => {
    const issue = makeIssue({
      conversation_id: '1234567890abcdef',
      worktree_path: '/tmp/wt/ti-42',
    });
    const { container } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);
    expect(container.querySelector('#drawerCidBadge').textContent).toBe('conv: 1234567890ab… · wt:ti-42');

    const input = container.querySelector('#steerMessageInput');
    fireEvent.change(input, { target: { value: 'Focus on tests' } });
    fireEvent.click(container.querySelector('#btnSendSteer'));

    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-42/steer');
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({ message: 'Focus on tests' });
    expect(input.value).toBe('');
    expect(mockActions.loadIssueDetail).toHaveBeenCalledWith('TI-42');
  });

  it('renders token budget dropdown with 1M..64M and Unlimited options and patches updates', async () => {
    const issue = makeIssue({ token_budget: 4_000_000 });
    const { container } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);

    const select = container.querySelector('#drawerTokenBudgetSelect');
    expect(select).not.toBeNull();
    expect(select.value).toBe('4000000');

    const optionValues = Array.from(select.options).map((o) => o.value);
    expect(optionValues).toEqual([
      '1000000',
      '2000000',
      '4000000',
      '8000000',
      '16000000',
      '32000000',
      '64000000',
      '',
    ]);

    fireEvent.change(select, { target: { value: '16000000' } });
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-42');
    expect(mockApi.mock.calls[0][1].method).toBe('PATCH');
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({ token_budget: 16_000_000 });

    fireEvent.change(select, { target: { value: '' } });
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2));
    expect(JSON.parse(mockApi.mock.calls[1][1].body)).toEqual({ token_budget: null });
  });

  it('shows Resume button for stopped issues with a conversation_id and calls /resume', async () => {
    const issue = makeIssue({ status: 'cancelled', conversation_id: 'abcdef12-3456-7890-abcd-ef1234567890' });
    const { container, rerender } = render(<SteeringCard issue={issue} onExpandDiagram={vi.fn()} />);

    const resumeBtn = container.querySelector('#btnDrawerResume');
    expect(resumeBtn).not.toBeNull();

    fireEvent.click(resumeBtn);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    expect(mockApi.mock.calls[0][0]).toContain('/issues/TI-42/resume');
    expect(mockApi.mock.calls[0][1].method).toBe('POST');

    // Hidden when issue is already running or has no conversation_id
    rerender(<SteeringCard issue={makeIssue({ status: 'implementing', conversation_id: 'abc' })} onExpandDiagram={vi.fn()} />);
    expect(container.querySelector('#btnDrawerResume')).toBeNull();
    rerender(<SteeringCard issue={makeIssue({ status: 'ready', conversation_id: '' })} onExpandDiagram={vi.fn()} />);
    expect(container.querySelector('#btnDrawerResume')).toBeNull();
  });
});

/* ------------------------------------------------------------------ */
/* RecentTranscript                                                   */
/* ------------------------------------------------------------------ */
describe('RecentTranscript', () => {
  it('selects the latest user message and most recent 3 model outputs separately', () => {
    expect(selectRecentTranscriptParts([])).toEqual({ userRecord: null, outputRecords: [] });
    expect(selectRecentTranscriptParts(null)).toEqual({ userRecord: null, outputRecords: [] });

    const records = [
      { step_index: 0, source: 'USER', type: 'USER_INPUT', content: 'Old prompt' },
      { step_index: 1, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 1' },
      { step_index: 2, source: 'USER', type: 'USER_INPUT', content: 'Latest prompt' },
      { step_index: 3, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 2' },
      { step_index: 4, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 3', tool_calls: [{ name: 'read_file', arguments: { Path: '/a.js' } }] },
      { step_index: 5, source: 'MODEL', type: 'GENERIC', content: 'Showing lines 1-5 of 5' },
      { step_index: 6, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 4', thinking: 'Deep thought' },
      { step_index: 7, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', content: '<SYSTEM_MESSAGE>Task finished</SYSTEM_MESSAGE>' },
      { step_index: 8, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 5' },
    ];

    const { userRecord, outputRecords } = selectRecentTranscriptParts(records);
    expect(userRecord.step_index).toBe(2);
    expect(outputRecords.map((r) => r.step_index)).toEqual([4, 5, 6, 7, 8]);
  });

  it('excludes pinned user message from outputRecords when it falls within the last 3 model outputs', () => {
    const records = [
      { step_index: 0, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 1' },
      { step_index: 1, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 2' },
      { step_index: 2, source: 'USER', type: 'USER_INPUT', content: 'Steer now' },
      { step_index: 3, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Model 3' },
    ];
    const { userRecord, outputRecords } = selectRecentTranscriptParts(records);
    expect(userRecord.step_index).toBe(2);
    expect(outputRecords.map((r) => r.step_index)).toEqual([0, 1, 3]);
  });

  it('renders pinned collapsible user prompt above outputs with all filters enabled', () => {
    const issue = makeIssue({ conversation_id: 'conv-1234567890abcdef' });
    const records = [
      { step_index: 0, source: 'USER', type: 'USER_INPUT', content: 'Initial user prompt' },
      { step_index: 1, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'First output' },
      { step_index: 2, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Second output', thinking: 'Reasoning trace here' },
      { step_index: 3, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Third output', tool_calls: [{ name: 'run_command', arguments: { CommandLine: 'ls' } }] },
      { step_index: 4, source: 'SYSTEM', type: 'SYSTEM_MESSAGE', content: '<SYSTEM_MESSAGE>System notice</SYSTEM_MESSAGE>' },
      { step_index: 5, source: 'MODEL', type: 'PLANNER_RESPONSE', content: 'Fourth output' },
    ];
    mockState.selectedDetail = { issue, events: [], runs: [] };
    mockState.selectedTranscript = { issue_id: issue.id, conversation_id: issue.conversation_id, records };

    const { container } = render(<IssueDetailModal />);
    const box = container.querySelector('#drawerRecentTranscriptBox');
    expect(box).not.toBeNull();
    expect(container.querySelector('#drawerRecentTranscriptCid').textContent).toContain('main · conv-1234567');

    // Pinned user prompt is rendered outside LiveTranscript viewport and is collapsible
    const pinned = box.querySelector('#drawerRecentTranscriptPinnedUser');
    expect(pinned).not.toBeNull();
    expect(box.querySelector('#drawerRecentTranscriptPinnedBody').textContent).toContain('Initial user prompt');

    const toggleBtn = box.querySelector('#btnTogglePinnedUserPrompt');
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(toggleBtn);
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('false');
    expect(box.querySelector('#drawerRecentTranscriptPinnedBody')).toBeNull();
    expect(pinned.textContent).toContain('Initial user prompt'); // preview shown in collapsed header

    // All 4 transcript filter checkboxes are turned on
    expect(box.querySelector('[data-gv-role="chk-messages"]').checked).toBe(true);
    expect(box.querySelector('[data-gv-role="chk-tools"]').checked).toBe(true);
    expect(box.querySelector('[data-gv-role="chk-thinking"]').checked).toBe(true);
    expect(box.querySelector('[data-gv-role="chk-system"]').checked).toBe(true);

    // 3 most recent model outputs + system message are rendered in viewport; First output and pinned user prompt are not
    const viewportText = box.querySelector('[data-gv-role="viewport"]').textContent;
    expect(viewportText).not.toContain('Initial user prompt');
    expect(viewportText).not.toContain('First output');
    expect(viewportText).toContain('Second output');
    expect(viewportText).toContain('Reasoning trace here');
    expect(viewportText).toContain('Third output');
    expect(viewportText).toContain('run_command');
    expect(viewportText).toContain('System notice');
    expect(viewportText).toContain('Fourth output');
  });

  it('hides RecentTranscript when issue has no conversation_id and no records', () => {
    const issue = makeIssue({ conversation_id: '' });
    mockState.selectedDetail = { issue, events: [], runs: [] };
    mockState.selectedTranscript = { issue_id: issue.id, records: [] };

    const { container } = render(<IssueDetailModal />);
    expect(container.querySelector('#drawerRecentTranscriptBox')).toBeNull();
  });
});
