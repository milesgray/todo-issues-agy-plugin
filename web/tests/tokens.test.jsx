import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react';

vi.mock('../src/store/AppContext.jsx', () => ({ useApp: () => ({ api: mockApi, state: {}, actions: {} }) }));
let mockApi = vi.fn();

import TokenBadge from '../src/components/board/TokenBadge.jsx';
import TokenBreakdown from '../src/components/tokens/TokenBreakdown.jsx';
import { AgentBreakdownChart, ROLE_LABELS } from '../src/components/tokens/TokenCharts.jsx';

afterEach(() => cleanup());

const analytics = (issueId) => ({
  issue_id: issueId,
  token_usage: { total_tokens: 3620, input_tokens: 1800, cache_read_tokens: 1500, output_tokens: 320 },
  conversations: [],
  steps: [
    { step_index: 1, conversation_id: 'c1', role: 'main', phase: 'planning', input_tokens: 1000, cache_read_tokens: 500, output_tokens: 120, total_tokens: 1620, cumulative_tokens: 1620, tools: [] },
  ],
  phases: [
    { phase: 'implementing', step_count: 1, input_tokens: 800, cache_read_tokens: 1000, output_tokens: 200, total_tokens: 2000, share_pct: 55.2 },
    { phase: 'planning', step_count: 1, input_tokens: 1000, cache_read_tokens: 500, output_tokens: 120, total_tokens: 1620, share_pct: 44.8 },
  ],
  tools: [], output_drivers: [],
});

describe('TokenBadge', () => {
  it('shows zero state', () => {
    const { container } = render(<TokenBadge issue={{ id: 'ISS-1', status: 'todo' }} />);
    expect(container.querySelector('.ti-token-badge.zero')).not.toBeNull();
    expect(screen.getByText('0 tok')).toBeTruthy();
  });
  it('shows live pulse and compact count', () => {
    const { container } = render(
      <TokenBadge issue={{ id: 'ISS-2', status: 'implementing', token_usage: { total_tokens: 15420 } }} />,
    );
    expect(container.querySelector('.ti-token-badge.live')).not.toBeNull();
    expect(container.querySelector('.ti-token-pulse-dot')).not.toBeNull();
    expect(screen.getByText('15.4k tok')).toBeTruthy();
  });
});

describe('AgentBreakdownChart', () => {
  it('renders treemap and per-agent resource breakdown', () => {
    const convs = [
      { conversation_id: 'c1', role: 'main', agent_name: 'Coordinator', model: 'gemini-2.5-pro', input_tokens: 1000, cache_read_tokens: 500, output_tokens: 120, total_tokens: 1620, step_count: 1 },
      { conversation_id: 'c2', role: 'subagent', agent_name: 'Researcher', model: 'gemini-2.5-flash', input_tokens: 800, cache_read_tokens: 1000, output_tokens: 200, total_tokens: 2000, step_count: 2 },
    ];
    const steps = [
      { step_index: 1, conversation_id: 'c1', role: 'main', agent_name: 'Coordinator', input_tokens: 1000, cache_read_tokens: 500, output_tokens: 120, total_tokens: 1620, context_tokens: 1500, tools: ['read_file'] },
      { step_index: 2, conversation_id: 'c2', role: 'subagent', agent_name: 'Researcher', input_tokens: 800, cache_read_tokens: 1000, output_tokens: 200, total_tokens: 2000, context_tokens: 1800, tools: ['rg', 'read_file'] },
    ];
    const { container } = render(<AgentBreakdownChart conversations={convs} steps={steps} />);
    expect(container.querySelector('svg[aria-label="Resource footprint treemap by agent"]')).not.toBeNull();
    expect(container.textContent).toContain('Coordinator');
    expect(container.textContent).toContain('Researcher');
    expect(container.textContent).toContain(ROLE_LABELS.main);
    expect(container.textContent).toContain(ROLE_LABELS.subagent);
    expect(container.textContent).toContain('peak ctx 1.8k');
    expect(container.textContent).toContain('2 tools');
  });
  it('shows empty state', () => {
    render(<AgentBreakdownChart conversations={[]} steps={[]} />);
    expect(screen.getByText('No agent data yet')).toBeTruthy();
  });
});

describe('TokenBreakdown', () => {
  it('fetches analytics and switches to By Agent tab', async () => {
    mockApi = vi.fn(async () => analytics('ISS-9'));
    render(<TokenBreakdown issue={{ id: 'ISS-9', status: 'done', token_usage: { total_tokens: 3620 } }} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalled());
    expect(mockApi.mock.calls[0][0]).toContain('/issues/ISS-9/tokens/analytics');
    fireEvent.click(await screen.findByText('By Agent'));
    expect(await screen.findByLabelText('Per-agent resource breakdown')).toBeTruthy();
  });
  it('falls back to /tokens when analytics fails', async () => {
    mockApi = vi.fn()
      .mockRejectedValueOnce(new Error('404'))
      .mockResolvedValueOnce(analytics('ISS-9'));
    render(<TokenBreakdown issue={{ id: 'ISS-9', status: 'done', token_usage: { total_tokens: 3620 } }} />);
    await waitFor(() => expect(mockApi).toHaveBeenCalledTimes(2));
    expect(mockApi.mock.calls[1][0]).toMatch(/\/issues\/ISS-9\/tokens$/);
  });
});
