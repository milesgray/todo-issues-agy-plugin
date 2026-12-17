import { useEffect, useRef, useState } from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { API_BASE } from '../../lib/constants.js';
import { apiFetch } from '../../lib/api.js';
import {
  formatExactNumber,
  formatTokenCount,
  formatTokenTooltip,
  isIssueLive,
  isIssueActiveForTokens,
} from '../../lib/format.js';
import {
  AgentBreakdownChart,
  BottleneckSummary,
  ChartTooltip,
  MultiAgentTimelineChart,
  OutputDriversChart,
  PhaseBreakdownChart,
  StepStackedBarChart,
  ToolCostChart,
} from './TokenCharts.jsx';

const TABS = [
  ['timeline', 'Over Time'],
  ['phases', 'By Phase'],
  ['agents', 'By Agent'],
  ['tools', 'By Tool'],
  ['drivers', 'Output Drivers'],
];

export default function TokenBreakdown({ issue }) {
  const { api } = useApp();
  const [breakdown, setBreakdown] = useState(null);
  const [expanded, setExpanded] = useState(false);
  const [tab, setTab] = useState('timeline');
  const [convId, setConvId] = useState('');
  const seq = useRef(0);
  const prevIssueId = useRef(issue ? issue.id : null);
  const issueId = issue ? issue.id : null;
  const totalTokens = issue && issue.token_usage ? issue.token_usage.total_tokens : undefined;
  const active = isIssueActiveForTokens(issue);
  const doFetch = (typeof api === 'function' ? api : null) || apiFetch;

  // Reset filter/breakdown when switching issues.
  useEffect(() => {
    if (prevIssueId.current !== issueId) {
      prevIssueId.current = issueId;
      setBreakdown(null);
      setConvId('');
    }
  }, [issueId]);

  // Fetch on mount, on issue/filter change, and when live total_tokens changes.
  useEffect(() => {
    if (!issueId) return undefined;
    const mySeq = ++seq.current;
    let cancelled = false;
    (async () => {
      try {
        let data;
        const base = `${API_BASE}/issues/${encodeURIComponent(issueId)}/tokens`;
        const qs = convId ? `?conversation_id=${encodeURIComponent(convId)}` : '';
        try {
          data = await doFetch(`${base}/analytics${qs}`);
        } catch (_) {
          data = await doFetch(base);
        }
        if (cancelled || mySeq !== seq.current) return;
        setBreakdown(data);
      } catch (_) {
        // keep summary rendered from issue.token_usage
      }
    })();
    return () => {
      cancelled = true;
    };
    // total_tokens only retriggers while the issue is live.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [issueId, convId, active ? totalTokens : null]);

  if (!issue) return null;

  const matches = breakdown && breakdown.issue_id === issue.id;
  const usage = (matches && breakdown.token_usage) || issue.token_usage || {};
  const conversations = matches && Array.isArray(breakdown.conversations) ? breakdown.conversations : [];
  const live = isIssueLive(issue, usage);
  const total = Number(usage.total_tokens) || 0;
  const input = Number(usage.input_tokens) || 0;
  const cacheRead = Number(usage.cache_read_tokens) || 0;
  const output = Number(usage.output_tokens) || 0;
  const convCount = Number(usage.conversation_count) || conversations.length || 0;
  const subCount = Number(usage.subagent_count) || 0;
  const stepCount = Number(usage.step_count) || 0;
  const budget = issue.token_budget != null && Number(issue.token_budget) > 0 ? Number(issue.token_budget) : null;
  const remaining = budget != null ? budget - total : null;
  const showCharts = matches && Array.isArray(breakdown.steps);

  let chartBody = null;
  if (showCharts) {
    if (tab === 'phases')
      chartBody = (
        <PhaseBreakdownChart
          phases={breakdown.phases || []}
          steps={breakdown.steps || []}
        />
      );
    else if (tab === 'agents')
      chartBody = (
        <AgentBreakdownChart
          conversations={conversations}
          steps={breakdown.steps || []}
          filterConvId={convId}
        />
      );
    else if (tab === 'tools') chartBody = <ToolCostChart tools={breakdown.tools || []} />;
    else if (tab === 'drivers')
      chartBody = (
        <OutputDriversChart
          outputDrivers={breakdown.output_drivers || []}
          steps={breakdown.steps || []}
        />
      );
    else
      chartBody = (
        <>
          <StepStackedBarChart steps={breakdown.steps || []} />
          {!convId && conversations.length > 1 && (
            <MultiAgentTimelineChart steps={breakdown.steps || []} conversations={conversations} />
          )}
        </>
      );
  }

  return (
    <div className="ti-drawer-tokens-card" id="drawerTokenBreakdown" aria-live="polite">
      <ChartTooltip />
      <div className="ti-drawer-tokens-head">
        <div className="ti-drawer-tokens-title-group">
          <span className="ti-meta-label">TOKEN USAGE</span>
          {live && (
            <span className="ti-token-badge mono live">
              <span className="ti-token-pulse-dot" aria-hidden="true"></span>
              <span>LIVE</span>
            </span>
          )}
          {usage.last_synced_at && (
            <span className="ti-token-synced mono" title={usage.last_synced_at}>
              {`synced ${new Date(usage.last_synced_at).toLocaleTimeString([], {
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit',
              })}`}
            </span>
          )}
        </div>
        <div className="ti-drawer-tokens-total mono" title={formatTokenTooltip(usage)}>
          <span>{formatTokenCount(total)}</span>
          <span className="ti-drawer-tokens-exact">{`(${formatExactNumber(total)} exact)`}</span>
        </div>
      </div>
      <div className="ti-drawer-tokens-metrics">
        <div className="ti-token-metric" title={`${formatExactNumber(total)} total tokens`}>
          <span className="ti-token-metric-label">Total</span>
          <span className="ti-token-metric-val mono">{formatTokenCount(total)}</span>
        </div>
        <div className="ti-token-metric" title={`${formatExactNumber(input)} input tokens`}>
          <span className="ti-token-metric-label">Input</span>
          <span className="ti-token-metric-val mono">{formatTokenCount(input)}</span>
        </div>
        <div className="ti-token-metric" title={`${formatExactNumber(cacheRead)} cache read tokens`}>
          <span className="ti-token-metric-label">Cache Read</span>
          <span className="ti-token-metric-val mono">{formatTokenCount(cacheRead)}</span>
        </div>
        <div className="ti-token-metric" title={`${formatExactNumber(output)} output tokens`}>
          <span className="ti-token-metric-label">Output</span>
          <span className="ti-token-metric-val mono">{formatTokenCount(output)}</span>
        </div>
        <div
          className="ti-token-metric"
          title={`${formatExactNumber(convCount)} conversations · ${formatExactNumber(subCount)} subagents · ${formatExactNumber(stepCount)} steps`}
        >
          <span className="ti-token-metric-label">Subagents / Conversations</span>
          <span className="ti-token-metric-val mono">
            {`${formatExactNumber(convCount)} conv · ${formatExactNumber(subCount)} sub`}
          </span>
        </div>
        {budget != null && (
          <div
            className="ti-token-metric"
            id="drawerTokenBudgetMetric"
            title={
              remaining >= 0
                ? `${formatExactNumber(remaining)} remaining of ${formatExactNumber(budget)} budget`
                : `Exceeded ${formatExactNumber(budget)} budget by ${formatExactNumber(Math.abs(remaining))}`
            }
          >
            <span className="ti-token-metric-label">Budget Remaining</span>
            <span className="ti-token-metric-val mono">
              {remaining >= 0
                ? `${formatTokenCount(remaining)} / ${formatTokenCount(budget)}`
                : `Exceeded (+${formatTokenCount(Math.abs(remaining))})`}
            </span>
          </div>
        )}
      </div>
      {showCharts && (
        <div className="ti-token-viz-section">
          <BottleneckSummary analytics={breakdown} />
          <div className="ti-token-viz-toolbar">
            <div className="ti-token-viz-tabs" role="tablist" aria-label="Token visualization views">
              {TABS.map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  className={`ti-viz-tab${tab === key ? ' active' : ''}`}
                  data-token-tab={key}
                  aria-selected={tab === key ? 'true' : 'false'}
                  onClick={() => setTab(key)}
                >
                  {label}
                </button>
              ))}
            </div>
            {conversations.length > 1 && (
              <select
                className="ti-select ti-select-xs ti-viz-conv-select"
                id="tokenChartConvFilter"
                aria-label="Filter token charts by conversation"
                value={convId}
                onChange={(ev) => setConvId(ev.target.value || '')}
              >
                <option value="">{`All Conversations (${conversations.length})`}</option>
                {conversations.map((rec, i) => {
                  const cid = rec.conversation_id || '';
                  return (
                    <option key={cid || i} value={cid}>
                      {`${rec.agent_name || rec.role || 'agent'} (${cid.slice(0, 8)})`}
                    </option>
                  );
                })}
              </select>
            )}
          </div>
          <div className="ti-token-viz-stage">{chartBody}</div>
        </div>
      )}
      {conversations.length > 0 && (
        <details
          className="ti-drawer-conv-details"
          id="drawerConvDetails"
          open={expanded}
          onToggle={(ev) => setExpanded(ev.currentTarget.open)}
        >
          <summary className="ti-drawer-conv-summary">
            <span>{`Conversations & Subagents (${conversations.length})`}</span>
            <span className="ti-drawer-conv-hint mono">{`${formatExactNumber(stepCount)} steps`}</span>
          </summary>
          <div className="ti-drawer-conv-list">
            {conversations.map((rec, i) => {
              const role = rec.role || 'main';
              const label = rec.agent_name || role;
              const cidShort = rec.conversation_id ? String(rec.conversation_id).slice(0, 8) : '--';
              return (
                <div
                  className="ti-drawer-conv-row"
                  data-conv-id={rec.conversation_id || ''}
                  key={rec.conversation_id || i}
                >
                  <div className="ti-drawer-conv-main">
                    <span className={`ti-conv-role-pill role-${role}`}>{role}</span>
                    <span className="ti-drawer-conv-name">{label}</span>
                    <span className="ti-drawer-conv-cid mono" title={rec.conversation_id || ''}>
                      {cidShort}
                    </span>
                  </div>
                  <div className="ti-drawer-conv-stats mono">
                    <span title="Model">{rec.model || '--'}</span>
                    <span title="Steps">{`${formatExactNumber(rec.step_count)} steps`}</span>
                    <span
                      title={`Input: ${formatExactNumber(rec.input_tokens)} · Cache: ${formatExactNumber(rec.cache_read_tokens)} · Output: ${formatExactNumber(rec.output_tokens)}`}
                    >
                      {`in ${formatTokenCount(rec.input_tokens)} · cache ${formatTokenCount(rec.cache_read_tokens)} · out ${formatTokenCount(rec.output_tokens)}`}
                    </span>
                    <strong className="ti-drawer-conv-total">{formatTokenCount(rec.total_tokens)}</strong>
                  </div>
                </div>
              );
            })}
          </div>
        </details>
      )}
    </div>
  );
}
