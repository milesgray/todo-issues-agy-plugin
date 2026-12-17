import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react';

vi.mock('../src/store/AppContext.jsx', () => ({ useApp: () => ({ api: mockApi, state: {}, actions: {} }) }));
let mockApi = vi.fn();

import TokenBreakdown from '../src/components/tokens/TokenBreakdown.jsx';
import {
  BottleneckSummary, StepStackedBarChart, MultiAgentTimelineChart, PhaseBreakdownChart, ToolCostChart,
  OutputDriversChart, ChartTooltip, AgentBreakdownChart, COLORS, DRIVER_LABELS, PHASE_LABELS,
} from '../src/components/tokens/TokenCharts.jsx';

afterEach(() => cleanup());

const step = (i, o = {}) => ({
  step_index: i, conversation_id: 'c1', role: 'main', phase: 'planning',
  input_tokens: 100, cache_read_tokens: 200, output_tokens: 50, total_tokens: 350,
  cumulative_tokens: 350 * i, tools: [], ...o,
});

describe('BottleneckSummary', () => {
  it('renders defaults with no analytics', () => {
    const { container } = render(<BottleneckSummary analytics={null} />);
    expect(container.querySelectorAll('.ti-bottleneck-kpi').length).toBe(5);
    expect(container.textContent).toContain('0.0%');
    expect(container.textContent).toContain('--');
  });
  it('renders values and labels', () => {
    const { container } = render(<BottleneckSummary analytics={{ bottleneck: {
      cache_hit_rate_pct: 82.345, peak_context_tokens: 12500, top_phase: 'implementing',
      top_phase_tokens: 2_500_000, top_tool: 'run_command', top_tool_tokens: 900,
      top_output_driver: 'thinking', top_output_driver_tokens: 1500 } }} />);
    const t = container.textContent;
    expect(t).toContain('82.3%');
    expect(t).toContain('12.5k');
    expect(t).toContain('Stage 2: /full-flow');
    expect(t).toContain('2.50M');
    expect(t).toContain('run_command');
    expect(t).toContain('Thinking / Reasoning');
  });
  it('falls back to raw keys for unknown phase/driver', () => {
    const { container } = render(<BottleneckSummary analytics={{ bottleneck: { top_phase: 'zzz', top_output_driver: 'qqq' } }} />);
    expect(container.textContent).toContain('zzz');
    expect(container.textContent).toContain('qqq');
  });
  it('has accessible region', () => {
    render(<BottleneckSummary analytics={{}} />);
    expect(screen.getByRole('region').getAttribute('aria-label')).toBe('Token bottleneck summary');
  });
});

describe('StepStackedBarChart', () => {
  it('empty state for none / non-array', () => {
    render(<StepStackedBarChart steps={[]} />);
    expect(screen.getByText('No step telemetry yet')).toBeTruthy();
    cleanup();
    render(<StepStackedBarChart steps={undefined} />);
    expect(screen.getByText('No step telemetry yet')).toBeTruthy();
  });
  it('renders one bar group per step with aria-label', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1), step(2), step(3)]} />);
    expect(container.querySelectorAll('.ti-svg-bar-group').length).toBe(3);
    expect(container.querySelector('[aria-label="Step 1: 350 tokens"]')).not.toBeNull();
    expect(container.querySelector('desc').textContent).toContain('3 steps');
  });
  it('draws cumulative polyline only with >1 step', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1), step(2)]} />);
    expect(container.querySelector('polyline')).not.toBeNull();
    expect(container.textContent).toContain('Cumulative');
    cleanup();
    const r = render(<StepStackedBarChart steps={[step(1)]} />);
    expect(r.container.querySelector('polyline')).toBeNull();
  });
  it('hides cumulative when showCumulative=false', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1), step(2)]} showCumulative={false} />);
    expect(container.querySelector('polyline')).toBeNull();
  });
  it('skips zero-height segments', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1, { input_tokens: 0, cache_read_tokens: 0, output_tokens: 10 })]} />);
    const g = container.querySelector('.ti-svg-bar-group');
    // phase stripe + output only
    expect(g.querySelectorAll('rect').length).toBe(2);
  });
  it('tooltip content includes tools and escapes html', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1, { tools: ['a', 'b'], agent_name: '<b>x</b>' })]} />);
    const tip = container.querySelector('[data-chart-tip]').getAttribute('data-chart-tip');
    expect(tip).toContain('Tools: a, b');
    expect(tip).not.toContain('<b>x</b>');
    expect(tip).toContain('Stage 1: /new');
  });
  it('shows "none" for steps without tools and unknown phase color', () => {
    const { container } = render(<StepStackedBarChart steps={[step(1, { phase: 'weird' })]} />);
    expect(container.querySelector('[data-chart-tip]').getAttribute('data-chart-tip')).toContain('Tools: none');
    expect(container.querySelector('rect').getAttribute('fill')).toBe(COLORS.phases.unknown);
  });
  it('thins x labels for many steps and widens chart', () => {
    const steps = Array.from({ length: 60 }, (_, i) => step(i + 1));
    const { container } = render(<StepStackedBarChart steps={steps} />);
    expect(container.querySelectorAll('text.ti-svg-axis-label').length).toBeLessThan(5 + 20);
    expect(Number(container.querySelector('svg').getAttribute('width'))).toBeGreaterThan(540);
  });
});

describe('MultiAgentTimelineChart', () => {
  const convs = [
    { conversation_id: 'c1', agent_name: 'Main', role: 'main' },
    { conversation_id: 'c2', role: 'subagent' },
  ];
  it('returns null with <=1 conversation or no steps', () => {
    expect(render(<MultiAgentTimelineChart steps={[step(1)]} conversations={[convs[0]]} />).container.innerHTML).toBe('');
    cleanup();
    expect(render(<MultiAgentTimelineChart steps={[]} conversations={convs} />).container.innerHTML).toBe('');
    cleanup();
    expect(render(<MultiAgentTimelineChart />).container.innerHTML).toBe('');
  });
  it('renders lanes and dots', () => {
    const steps = [step(1), step(2, { conversation_id: 'c2', role: 'subagent' })];
    const { container } = render(<MultiAgentTimelineChart steps={steps} conversations={convs} />);
    expect(container.textContent).toContain('Multi-Agent Execution Swimlane');
    expect(container.textContent).toContain('Main');
    expect(container.textContent).toContain('subagent');
    const dots = container.querySelectorAll('circle');
    expect(dots.length).toBe(2);
    expect(dots[1].getAttribute('fill')).toBe(COLORS.roles.subagent);
  });
  it('larger steps get larger radius; unknown conversation falls to row 0', () => {
    const steps = [step(1, { total_tokens: 10 }), step(2, { total_tokens: 1000, conversation_id: 'nope' })];
    const { container } = render(<MultiAgentTimelineChart steps={steps} conversations={convs} />);
    const [a, b] = container.querySelectorAll('circle');
    expect(Number(b.getAttribute('r'))).toBeGreaterThan(Number(a.getAttribute('r')));
    expect(b.getAttribute('cy')).toBe(a.getAttribute('cy'));
  });
  it('truncates long lane labels to 18 chars', () => {
    const cs = [{ conversation_id: 'a', agent_name: 'X'.repeat(30) }, { conversation_id: 'b' }];
    const { container } = render(<MultiAgentTimelineChart steps={[step(1)]} conversations={cs} />);
    expect(container.textContent).toContain('X'.repeat(18));
    expect(container.textContent).not.toContain('X'.repeat(19));
    expect(container.textContent).toContain('agent');
  });
});

describe('AgentBreakdownChart extra', () => {
  it('filters zero-total agents and falls back to steps when conversations missing', () => {
    render(<AgentBreakdownChart conversations={[{ conversation_id: 'c1', role: 'main', total_tokens: 0, step_count: 0 }]} steps={[]} />);
    expect(screen.getByText('No agent data yet')).toBeTruthy();
  });
  it('aggregates from steps when conversations is empty', () => {
    const { container } = render(
      <AgentBreakdownChart
        conversations={[]}
        steps={[
          step(1, { conversation_id: 'c-step', role: 'swarm_worker', agent_name: 'Worker-1', total_tokens: 900, input_tokens: 500, cache_read_tokens: 300, output_tokens: 100, tools: ['edit_file'] }),
        ]}
      />
    );
    expect(container.textContent).toContain('Worker-1');
    expect(container.textContent).toContain('1 tools (edit_file×1)');
  });
});

describe('ToolCostChart', () => {
  const tool = (n, o = {}) => ({ tool_name: n, call_count: 3, marginal_input_tokens: 1000, output_tokens: 500, total_tokens: 1500, result_chars: 2000, est_result_tokens: 500, ...o });
  it('empty state', () => {
    render(<ToolCostChart tools={[]} />);
    expect(screen.getByText('No tool calls recorded')).toBeTruthy();
  });
  it('renders bars and table rows', () => {
    const { container } = render(<ToolCostChart tools={[tool('grep'), tool('view', { total_tokens: 20000 })]} />);
    expect(container.querySelectorAll('.ti-svg-bar-group').length).toBe(2);
    const rows = container.querySelectorAll('tbody tr');
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain('grep');
    expect(rows[0].textContent).toContain('2.0k ch');
    expect(rows[1].textContent).toContain('20.0k');
    expect(container.textContent).toContain('1.5k · 3×');
  });
  it('limits chart to 10 tools and table to 12', () => {
    const tools = Array.from({ length: 15 }, (_, i) => tool('t' + i));
    const { container } = render(<ToolCostChart tools={tools} />);
    expect(container.querySelectorAll('.ti-svg-bar-group').length).toBe(10);
    expect(container.querySelectorAll('tbody tr').length).toBe(12);
  });
  it('truncates long tool names in svg label, tooltip keeps result volume', () => {
    const { container } = render(<ToolCostChart tools={[tool('n'.repeat(40))]} />);
    expect(container.querySelector('svg text').textContent.length).toBe(20);
    expect(container.querySelector('[data-chart-tip]').getAttribute('data-chart-tip')).toContain('Tool Result Volume');
  });
});

describe('OutputDriversChart', () => {
  const drivers = [
    { category: 'thinking', output_tokens: 750 },
    { category: 'tool_calls', output_tokens: 250 },
    { category: 'zero', output_tokens: 0 },
  ];
  it('empty state', () => {
    render(<OutputDriversChart outputDrivers={[{ category: 'thinking', output_tokens: 0 }]} steps={[]} />);
    expect(screen.getByText('No output tokens yet')).toBeTruthy();
    cleanup();
    render(<OutputDriversChart />);
    expect(screen.getByText('No output tokens yet')).toBeTruthy();
  });
  it('renders arcs, legend, percentages and total', () => {
    const { container } = render(<OutputDriversChart outputDrivers={drivers} steps={[]} />);
    expect(container.querySelectorAll('circle').length).toBe(2);
    const rows = container.querySelectorAll('.ti-driver-row');
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain(DRIVER_LABELS.thinking);
    expect(rows[0].textContent).toContain('75.0%');
    expect(container.querySelector('.ti-svg-donut-total').textContent).toBe('1.0k');
    expect(container.querySelector('.ti-top-steps')).toBeNull();
  });
  it('lists top 5 heaviest steps sorted desc', () => {
    const steps = Array.from({ length: 7 }, (_, i) => step(i + 1, { output_tokens: (i + 1) * 100, agent_name: 'ag' + i }));
    steps[6].tools = ['grep'];
    const { container } = render(<OutputDriversChart outputDrivers={drivers} steps={steps} />);
    const rows = container.querySelectorAll('.ti-top-step-row');
    expect(rows.length).toBe(5);
    expect(rows[0].textContent).toContain('S7');
    expect(rows[0].textContent).toContain('grep');
    expect(rows[0].textContent).toContain('700 out');
    expect(rows[1].textContent).toContain('text');
  });
  it('unknown category gets fallback color and raw label', () => {
    const { container } = render(<OutputDriversChart outputDrivers={[{ category: 'mystery', output_tokens: 5 }]} steps={[]} />);
    expect(container.querySelector('circle').getAttribute('stroke')).toBe('#64748b');
    expect(container.textContent).toContain('mystery');
  });
  it('does not mutate passed steps order', () => {
    const steps = [step(1, { output_tokens: 1 }), step(2, { output_tokens: 9 })];
    render(<OutputDriversChart outputDrivers={drivers} steps={steps} />);
    expect(steps[0].step_index).toBe(1);
  });
});

describe('ChartTooltip', () => {
  const setup = () => render(
    <div>
      <ChartTooltip />
      <span id="t" tabIndex={0} data-chart-tip="<strong>Hi</strong>"><i id="inner" /></span>
      <span id="n" tabIndex={0} />
      <span id="e" data-chart-tip="" />
    </div>,
  );
  const tipEl = () => document.getElementById('tiTokenChartTooltip');
  it('mounts hidden tooltip in body with role', () => {
    setup();
    expect(tipEl().parentNode).toBe(document.body);
    expect(tipEl().classList.contains('hidden')).toBe(true);
    expect(tipEl().getAttribute('role')).toBe('tooltip');
  });
  it('shows on focus and hides on blur', () => {
    setup();
    document.getElementById('t').focus();
    expect(tipEl().classList.contains('hidden')).toBe(false);
    expect(tipEl().innerHTML).toContain('<strong>Hi</strong>');
    expect(tipEl().style.left).toMatch(/px$/);
    document.getElementById('t').blur();
    expect(tipEl().classList.contains('hidden')).toBe(true);
  });
  it('ignores elements without tip or with empty tip', () => {
    setup();
    document.getElementById('n').focus();
    expect(tipEl().classList.contains('hidden')).toBe(true);
    fireEvent.focus(document.getElementById('e'));
    expect(tipEl().classList.contains('hidden')).toBe(true);
  });
  it('shows via pointerenter on nested child', () => {
    setup();
    const ev = new Event('pointerenter', { bubbles: false });
    document.getElementById('inner').dispatchEvent(ev);
    expect(tipEl().classList.contains('hidden')).toBe(false);
  });
  it('removes listeners and portal on unmount', () => {
    const { unmount } = setup();
    unmount();
    expect(tipEl()).toBeNull();
  });
});

describe('TokenBreakdown extras', () => {
  const analytics = (id, extra = {}) => ({
    issue_id: id,
    token_usage: { total_tokens: 1000, input_tokens: 400, cache_read_tokens: 400, output_tokens: 200, conversation_count: 2, subagent_count: 1, step_count: 2 },
    conversations: [
      { conversation_id: 'conv-aaaaaaaa-1', role: 'main', agent_name: 'Main', model: 'gem', step_count: 1, total_tokens: 500 },
      { conversation_id: 'conv-bbbbbbbb-2', role: 'subagent', step_count: 1, total_tokens: 500 },
    ],
    steps: [step(1), step(2, { conversation_id: 'conv-bbbbbbbb-2', role: 'subagent' })],
    phases: [{ phase: 'planning', step_count: 2, total_tokens: 700, share_pct: 100 }],
    tools: [{ tool_name: 'grep', call_count: 2, total_tokens: 100 }],
    output_drivers: [{ category: 'thinking', output_tokens: 100 }],
    bottleneck: { cache_hit_rate_pct: 50 },
    ...extra,
  });
  const issue = (o = {}) => ({ id: 'I1', status: 'done', token_usage: { total_tokens: 1000 }, ...o });

  it('renders null without issue', () => {
    mockApi = vi.fn();
    expect(render(<TokenBreakdown issue={null} />).container.innerHTML).toBe('');
  });
  it('shows live badge for implementing issue, not for done', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { container } = render(<TokenBreakdown issue={issue({ status: 'implementing' })} />);
    expect(container.querySelector('.ti-token-badge.live')).not.toBeNull();
    expect(container.textContent).toContain('LIVE');
    cleanup();
    const r = render(<TokenBreakdown issue={issue()} />);
    expect(r.container.querySelector('.ti-token-badge.live')).toBeNull();
  });
  it('renders summary from issue before analytics arrive and no charts', () => {
    mockApi = vi.fn(() => new Promise(() => {}));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    expect(container.textContent).toContain('1,000 exact');
    expect(container.querySelector('.ti-token-viz-section')).toBeNull();
  });
  it('shows metrics, bottleneck and conversation list after load', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    expect(await screen.findByText('Cache Hit Rate')).toBeTruthy();
    expect(container.textContent).toContain('2 conv · 1 sub');
    expect(container.querySelectorAll('.ti-drawer-conv-row').length).toBe(2);
    expect(container.textContent).toContain('Conversations & Subagents (2)');
    expect(container.querySelector('[data-conv-id="conv-bbbbbbbb-2"]').textContent).toContain('conv-bbb');
  });
  it('default tab is timeline with swimlane for multi-conv', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    await screen.findByText('Per-Step Token Usage', {}, { timeout: 2000 }).catch(() => {});
    await waitFor(() => expect(container.querySelector('.ti-svg-bar-group')).not.toBeNull());
    expect(container.textContent).toContain('Multi-Agent Execution Swimlane');
    const active = container.querySelector('.ti-viz-tab.active');
    expect(active.getAttribute('data-token-tab')).toBe('timeline');
    expect(active.getAttribute('aria-selected')).toBe('true');
  });
  it('switches through all tabs', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    fireEvent.click(await screen.findByText('By Tool'));
    expect(container.querySelector('.ti-tool-table')).not.toBeNull();
    expect(container.querySelector('[data-token-tab="tools"]').getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('[data-token-tab="timeline"]').getAttribute('aria-selected')).toBe('false');
    fireEvent.click(screen.getByText('Output Drivers'));
    expect(container.querySelector('.ti-drivers-layout')).not.toBeNull();
    fireEvent.click(screen.getByText('By Agent'));
    expect(container.querySelector('.ti-agent-resource-list')).not.toBeNull();
    fireEvent.click(screen.getByText('Over Time'));
    expect(container.querySelector('.ti-svg-bar-group')).not.toBeNull();
  });
  it('shows empty chart states when analytics lacks data', async () => {
    mockApi = vi.fn(async () => analytics('I1', { steps: [], phases: [], tools: [], output_drivers: [], conversations: [] }));
    render(<TokenBreakdown issue={issue()} />);
    expect(await screen.findByText('No step telemetry yet')).toBeTruthy();
    fireEvent.click(screen.getByText('By Tool'));
    expect(screen.getByText('No tool calls recorded')).toBeTruthy();
    fireEvent.click(screen.getByText('Output Drivers'));
    expect(screen.getByText('No output tokens yet')).toBeTruthy();
  });
  it('conversation filter refetches with conversation_id and hides swimlane', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    const sel = await screen.findByLabelText('Filter token charts by conversation');
    expect(sel.querySelectorAll('option').length).toBe(3);
    expect(sel.querySelector('option').textContent).toBe('All Conversations (2)');
    fireEvent.change(sel, { target: { value: 'conv-bbbbbbbb-2' } });
    await waitFor(() => expect(mockApi.mock.calls.length).toBe(2));
    expect(mockApi.mock.calls[1][0]).toContain('/analytics?conversation_id=conv-bbbbbbbb-2');
    await waitFor(() => expect(container.textContent).not.toContain('Multi-Agent Execution Swimlane'));
  });
  it('no conversation filter when only one conversation', async () => {
    mockApi = vi.fn(async () => analytics('I1', { conversations: [{ conversation_id: 'x', role: 'main' }] }));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    await screen.findByText('Cache Hit Rate');
    expect(container.querySelector('#tokenChartConvFilter')).toBeNull();
  });
  it('ignores analytics for a different issue id', async () => {
    mockApi = vi.fn(async () => analytics('OTHER'));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(container.querySelector('.ti-token-viz-section')).toBeNull();
  });
  it('keeps summary when both fetches fail', async () => {
    mockApi = vi.fn(async () => { throw new Error('x'); });
    const { container } = render(<TokenBreakdown issue={issue()} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2));
    expect(container.textContent).toContain('1,000 exact');
  });
  it('shows synced time when last_synced_at provided', async () => {
    mockApi = vi.fn(async () => analytics('I1', { token_usage: { total_tokens: 1000, last_synced_at: '2026-01-01T10:00:00Z' } }));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    await waitFor(() => expect(container.querySelector('.ti-token-synced')).not.toBeNull());
    expect(container.querySelector('.ti-token-synced').textContent).toMatch(/^synced /);
  });
  it('refetches when live total_tokens changes', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const live = (n) => issue({ status: 'implementing', token_usage: { total_tokens: n } });
    const { rerender } = render(<TokenBreakdown issue={live(1000)} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    rerender(<TokenBreakdown issue={live(2000)} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2));
  });
  it('does not refetch on total change when not live', async () => {
    mockApi = vi.fn(async () => analytics('I1'));
    const { rerender } = render(<TokenBreakdown issue={issue()} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(1));
    rerender(<TokenBreakdown issue={issue({ token_usage: { total_tokens: 5000 } })} />);
    await new Promise((r) => setTimeout(r, 20));
    expect(mockApi).toHaveBeenCalledTimes(1);
  });
  it('encodes issue id in url', async () => {
    mockApi = vi.fn(async () => analytics('a b'));
    render(<TokenBreakdown issue={issue({ id: 'a b' })} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalled());
    expect(mockApi.mock.calls[0][0]).toContain('/issues/a%20b/tokens/analytics');
  });
  it('renders By Phase tab and PhaseBreakdownChart with closeout phase', async () => {
    mockApi = vi.fn(async () => analytics('I1', {
      phases: [
        { phase: 'planning', step_count: 1, input_tokens: 200, cache_read_tokens: 100, output_tokens: 50, total_tokens: 350, share_pct: 35 },
        { phase: 'closeout', step_count: 1, input_tokens: 300, cache_read_tokens: 250, output_tokens: 100, total_tokens: 650, share_pct: 65 },
      ],
    }));
    const { container } = render(<TokenBreakdown issue={issue()} />);
    fireEvent.click(await screen.findByText('By Phase'));
    expect(container.querySelector('[data-token-tab="phases"]').getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('[data-phase-row="planning"]')).not.toBeNull();
    expect(container.querySelector('[data-phase-row="closeout"]')).not.toBeNull();
    expect(container.textContent).toContain(PHASE_LABELS.closeout);
  });
});

describe('PhaseBreakdownChart', () => {
  it('renders empty state when no phases or steps', () => {
    render(<PhaseBreakdownChart phases={[]} steps={[]} />);
    expect(screen.getByText('No phase telemetry yet')).toBeTruthy();
  });
  it('aggregates phases from steps in pipeline order including closeout', () => {
    const steps = [
      step(1, { phase: 'closeout', total_tokens: 400 }),
      step(2, { phase: 'planning', total_tokens: 300 }),
      step(3, { phase: 'implementing', total_tokens: 500 }),
    ];
    const { container } = render(<PhaseBreakdownChart phases={[]} steps={steps} />);
    const rows = Array.from(container.querySelectorAll('[data-phase-row]')).map((el) => el.getAttribute('data-phase-row'));
    expect(rows).toEqual(['planning', 'implementing', 'closeout']);
    expect(container.textContent).toContain('Stage 3: Closeout');
  });
});
