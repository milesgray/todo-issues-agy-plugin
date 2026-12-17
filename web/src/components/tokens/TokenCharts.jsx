import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { escapeHtml } from '../../lib/format.js';

export const COLORS = {
  input: '#06b6d4',
  cache: '#6366f1',
  output: '#f59e0b',
  cumulative: '#10b981',
  thinking: '#8b5cf6',
  tool_calls: '#06b6d4',
  text_response: '#10b981',
  phases: {
    validating: '#38bdf8',
    planning: '#8b5cf6',
    implementing: '#10b981',
    closeout: '#ec4899',
    diagram: '#f59e0b',
    steering: '#f43f5e',
    unknown: '#64748b',
  },
  roles: {
    main: '#06b6d4',
    subagent: '#8b5cf6',
    swarm_worker: '#10b981',
    diagram: '#f59e0b',
  },
};

export const PHASE_LABELS = {
  validating: 'Stage 0: Validity',
  planning: 'Stage 1: /new',
  implementing: 'Stage 2: /full-flow',
  closeout: 'Stage 3: Closeout',
  diagram: 'Diagram',
  steering: 'Steering',
  unknown: 'Other',
};

const PHASE_ORDER = [
  'validating',
  'planning',
  'implementing',
  'closeout',
  'diagram',
  'steering',
  'unknown',
];

export const DRIVER_LABELS = {
  thinking: 'Thinking / Reasoning',
  tool_calls: 'Tool Call Args',
  text_response: 'Text Responses',
};

export const ROLE_LABELS = {
  main: 'Main',
  subagent: 'Subagent',
  swarm_worker: 'Swarm Worker',
  diagram: 'Diagram',
};

function formatCompact(n) {
  const num = Math.max(0, Number(n) || 0);
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
  if (num >= 1_000) return `${(num / 1_000).toFixed(1)}k`;
  return String(Math.round(num));
}

function formatExact(n) {
  return Math.max(0, Math.round(Number(n) || 0)).toLocaleString();
}

const e = escapeHtml;
const num = (v) => Number(v) || 0;

/**
 * Shared tooltip (id tiTokenChartTooltip). Chart elements carry
 * data-chart-tip (escaped HTML). Mount once alongside the charts.
 */
export function ChartTooltip() {
  const ref = useRef(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const find = (ev) =>
      ev.target && ev.target.closest ? ev.target.closest('[data-chart-tip]') : null;
    const show = (ev) => {
      const target = find(ev);
      if (!target) return;
      const tip = target.getAttribute('data-chart-tip');
      if (!tip) return;
      el.innerHTML = tip;
      el.classList.remove('hidden');
      const box = target.getBoundingClientRect();
      const tipW = el.offsetWidth || 180;
      const tipH = el.offsetHeight || 48;
      let left = box.left + box.width / 2 - tipW / 2;
      left = Math.max(8, Math.min(window.innerWidth - tipW - 8, left));
      let top = box.top - tipH - 8;
      if (top < 8) top = box.bottom + 8;
      el.style.left = `${Math.round(left)}px`;
      el.style.top = `${Math.round(top)}px`;
    };
    const hide = (ev) => {
      if (find(ev)) el.classList.add('hidden');
    };
    document.addEventListener('pointerenter', show, true);
    document.addEventListener('pointerleave', hide, true);
    document.addEventListener('focus', show, true);
    document.addEventListener('blur', hide, true);
    return () => {
      document.removeEventListener('pointerenter', show, true);
      document.removeEventListener('pointerleave', hide, true);
      document.removeEventListener('focus', show, true);
      document.removeEventListener('blur', hide, true);
    };
  }, []);
  return createPortal(
    <div id="tiTokenChartTooltip" className="ti-chart-tooltip hidden" role="tooltip" ref={ref} />,
    document.body
  );
}

function EmptyState({ title, message }) {
  return (
    <div className="ti-chart-empty">
      <div className="ti-chart-empty-title">{title}</div>
      <div className="ti-chart-empty-sub">{message}</div>
    </div>
  );
}

export function BottleneckSummary({ analytics }) {
  const b = (analytics && analytics.bottleneck) || {};
  const cacheRate = Number(b.cache_hit_rate_pct || 0).toFixed(1);
  const peakCtx = formatCompact(b.peak_context_tokens || 0);
  const topPhase = b.top_phase ? PHASE_LABELS[b.top_phase] || b.top_phase : '--';
  const topPhaseTok = formatCompact(b.top_phase_tokens || 0);
  const topTool = b.top_tool || '--';
  const topToolTok = formatCompact(b.top_tool_tokens || 0);
  const topDriver = b.top_output_driver
    ? DRIVER_LABELS[b.top_output_driver] || b.top_output_driver
    : '--';
  const topDriverTok = formatCompact(b.top_output_driver_tokens || 0);
  return (
    <div className="ti-bottleneck-strip" role="region" aria-label="Token bottleneck summary">
      <div className="ti-bottleneck-kpi" title="Percentage of prompt tokens served from cache">
        <span className="ti-bottleneck-label">Cache Hit Rate</span>
        <span className="ti-bottleneck-val mono">{cacheRate}%</span>
      </div>
      <div
        className="ti-bottleneck-kpi"
        title="Maximum single-step context window (input + cache read)"
      >
        <span className="ti-bottleneck-label">Peak Context</span>
        <span className="ti-bottleneck-val mono">{peakCtx}</span>
      </div>
      <div className="ti-bottleneck-kpi" title="Workflow phase consuming the most tokens">
        <span className="ti-bottleneck-label">Top Phase</span>
        <span className="ti-bottleneck-val">
          {topPhase} <small className="mono">({topPhaseTok})</small>
        </span>
      </div>
      <div
        className="ti-bottleneck-kpi"
        title="Tool with highest attributed output + next-step fresh input tokens"
      >
        <span className="ti-bottleneck-label">Top Tool Cost</span>
        <span className="ti-bottleneck-val mono">
          {topTool} <small>({topToolTok})</small>
        </span>
      </div>
      <div className="ti-bottleneck-kpi" title="Primary driver of output tokens">
        <span className="ti-bottleneck-label">Top Output Driver</span>
        <span className="ti-bottleneck-val">
          {topDriver} <small className="mono">({topDriverTok})</small>
        </span>
      </div>
    </div>
  );
}

export function StepStackedBarChart({ steps, showCumulative = true }) {
  const list = Array.isArray(steps) ? steps : [];
  if (list.length === 0) {
    return (
      <EmptyState
        title="No step telemetry yet"
        message="Step-level stacked bars appear once transcript PLANNER_RESPONSE records are synced."
      />
    );
  }
  const pad = { top: 18, right: 16, bottom: 28, left: 48 };
  const height = 210;
  const plotH = height - pad.top - pad.bottom;
  const minStepW = list.length > 40 ? 14 : 22;
  const width = Math.max(540, pad.left + pad.right + list.length * minStepW);
  const plotW = width - pad.left - pad.right;
  const slotW = plotW / list.length;
  const barW = Math.max(4, Math.min(24, slotW - 4));
  const maxStepTotal = Math.max(
    1,
    ...list.map((s) => num(s.input_tokens) + num(s.cache_read_tokens) + num(s.output_tokens))
  );
  const maxCum = Math.max(1, ...list.map((s) => num(s.cumulative_tokens)));

  const grid = [];
  for (let i = 0; i <= 4; i++) {
    const frac = i / 4;
    const y = pad.top + plotH * (1 - frac);
    const val = Math.round(maxStepTotal * frac);
    grid.push(
      <g key={`g${i}`}>
        <line
          x1={pad.left}
          y1={y.toFixed(1)}
          x2={width - pad.right}
          y2={y.toFixed(1)}
          className="ti-svg-grid"
        />
        <text
          x={pad.left - 6}
          y={(y + 3).toFixed(1)}
          textAnchor="end"
          className="ti-svg-axis-label"
        >
          {formatCompact(val)}
        </text>
      </g>
    );
  }

  const cumPoints = [];
  const labelEvery = Math.max(1, Math.ceil(list.length / 12));
  const bars = [];
  const phaseDividers = [];
  const phasesSeen = new Set();
  list.forEach((s, idx) => {
    const phaseKey = s.phase || 'unknown';
    phasesSeen.add(phaseKey);
    const inp = num(s.input_tokens);
    const cache = num(s.cache_read_tokens);
    const out = num(s.output_tokens);
    const tot = inp + cache + out;
    const cum = num(s.cumulative_tokens);
    const cx = pad.left + idx * slotW + slotW / 2;
    const x = cx - barW / 2;
    const hCache = (cache / maxStepTotal) * plotH;
    const hInp = (inp / maxStepTotal) * plotH;
    const hOut = (out / maxStepTotal) * plotH;
    const yCache = pad.top + plotH - hCache;
    const yInp = yCache - hInp;
    const yOut = yInp - hOut;
    const cumY = pad.top + plotH - (cum / maxCum) * plotH;
    cumPoints.push(`${cx.toFixed(1)},${cumY.toFixed(1)}`);
    const toolsList = Array.isArray(s.tools) && s.tools.length > 0 ? s.tools.join(', ') : 'none';
    const phaseColor = COLORS.phases[phaseKey] || COLORS.phases.unknown;
    const phaseLabel = PHASE_LABELS[phaseKey] || phaseKey;
    if (idx > 0 && phaseKey !== (list[idx - 1].phase || 'unknown')) {
      const divX = pad.left + idx * slotW;
      phaseDividers.push(
        <line
          key={`pd${idx}`}
          x1={divX.toFixed(1)}
          y1={pad.top}
          x2={divX.toFixed(1)}
          y2={(pad.top + plotH + 6).toFixed(1)}
          stroke={phaseColor}
          strokeOpacity="0.45"
          strokeWidth={1}
          strokeDasharray="2 2"
          className="ti-svg-phase-divider"
        />
      );
    }
    const tip = [
      `<strong>Turn ${idx + 1} · Step ${e(s.step_index)}</strong> (${e(phaseLabel)})`,
      `Agent: ${e(s.agent_name || s.role || 'main')}`,
      `In: ${e(formatExact(inp))} · Cache: ${e(formatExact(cache))} · Out: ${e(formatExact(out))}`,
      `Step Total: ${e(formatExact(tot))} · Cumulative: ${e(formatExact(cum))}`,
      `Tools: ${e(toolsList)}`,
    ].join('<br>');
    bars.push(
      <g
        key={`b${idx}`}
        className="ti-svg-bar-group"
        data-phase={phaseKey}
        tabIndex={0}
        role="graphics-symbol"
        aria-label={`Step ${s.step_index ?? ''}: ${formatCompact(tot)} tokens`}
        data-chart-tip={tip}
      >
        <rect
          x={x.toFixed(1)}
          y={(pad.top + plotH + 2).toFixed(1)}
          width={barW.toFixed(1)}
          height={4}
          fill={phaseColor}
          rx={1}
        />
        {hCache > 0 && (
          <rect
            x={x.toFixed(1)}
            y={yCache.toFixed(1)}
            width={barW.toFixed(1)}
            height={Math.max(1, hCache).toFixed(1)}
            fill={COLORS.cache}
          />
        )}
        {hInp > 0 && (
          <rect
            x={x.toFixed(1)}
            y={yInp.toFixed(1)}
            width={barW.toFixed(1)}
            height={Math.max(1, hInp).toFixed(1)}
            fill={COLORS.input}
          />
        )}
        {hOut > 0 && (
          <rect
            x={x.toFixed(1)}
            y={yOut.toFixed(1)}
            width={barW.toFixed(1)}
            height={Math.max(1, hOut).toFixed(1)}
            fill={COLORS.output}
          />
        )}
      </g>
    );
    if (idx % labelEvery === 0) {
      bars.push(
        <text
          key={`l${idx}`}
          x={cx.toFixed(1)}
          y={height - 6}
          textAnchor="middle"
          className="ti-svg-axis-label"
        >
          {`S${s.step_index ?? ''}`}
        </text>
      );
    }
  });

  const showCum = showCumulative !== false && cumPoints.length > 1;
  const orderedPhases = [
    ...PHASE_ORDER.filter((p) => phasesSeen.has(p)),
    ...Array.from(phasesSeen).filter((p) => !PHASE_ORDER.includes(p)),
  ];
  return (
    <figure className="ti-chart-figure">
      <div className="ti-chart-legend">
        <span><i style={{ background: COLORS.input }}></i>Input</span>
        <span><i style={{ background: COLORS.cache }}></i>Cache Read</span>
        <span><i style={{ background: COLORS.output }}></i>Output</span>
        {showCum && (
          <span>
            <i className="ti-legend-line" style={{ background: COLORS.cumulative }}></i>Cumulative
          </span>
        )}
      </div>
      {orderedPhases.length > 0 && (
        <div className="ti-chart-legend ti-phase-legend" aria-label="Workflow phases">
          <span className="ti-legend-prefix">Phases:</span>
          {orderedPhases.map((p) => (
            <span key={p}>
              <i style={{ background: COLORS.phases[p] || COLORS.phases.unknown }}></i>
              {PHASE_LABELS[p] || p}
            </span>
          ))}
        </div>
      )}
      <div className="ti-chart-scroll">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          width={width}
          height={height}
          role="img"
          aria-labelledby="ti-step-chart-title ti-step-chart-desc"
          className="ti-svg-chart"
        >
          <title id="ti-step-chart-title">Per-Step Token Usage</title>
          <desc id="ti-step-chart-desc">
            {`Stacked bar chart showing input, cache read, and output tokens across ${list.length} steps.`}
          </desc>
          {grid}
          {phaseDividers}
          {bars}
          {showCum && (
            <polyline
              fill="none"
              stroke={COLORS.cumulative}
              strokeWidth={1.75}
              strokeDasharray="3 2"
              points={cumPoints.join(' ')}
            />
          )}
        </svg>
      </div>
    </figure>
  );
}

export function MultiAgentTimelineChart({ steps, conversations }) {
  const list = Array.isArray(steps) ? steps : [];
  const convs = Array.isArray(conversations) ? conversations : [];
  if (list.length === 0 || convs.length <= 1) return null;

  const rowH = 30;
  const pad = { top: 18, right: 18, bottom: 24, left: 132 };
  const height = pad.top + pad.bottom + convs.length * rowH;
  const width = Math.max(560, pad.left + pad.right + list.length * 14);
  const plotW = width - pad.left - pad.right;
  const slotW = plotW / list.length;
  const maxStep = Math.max(1, ...list.map((s) => num(s.total_tokens)));
  const rowIndexByCid = new Map();
  convs.forEach((c, idx) => rowIndexByCid.set(c.conversation_id, idx));

  return (
    <figure className="ti-chart-figure">
      <div className="ti-chart-subtitle">Multi-Agent Execution Swimlane</div>
      <div className="ti-chart-scroll">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          width={width}
          height={height}
          role="img"
          aria-label="Multi-agent token timeline"
          className="ti-svg-chart"
        >
          {convs.map((c, idx) => {
            const y = pad.top + idx * rowH;
            const label = (c.agent_name || c.role || 'agent').slice(0, 18);
            return (
              <g key={`r${idx}`}>
                <line
                  x1={pad.left}
                  y1={y + rowH / 2}
                  x2={width - pad.right}
                  y2={y + rowH / 2}
                  className="ti-svg-grid"
                />
                <text
                  x={pad.left - 8}
                  y={y + rowH / 2 + 4}
                  textAnchor="end"
                  className="ti-svg-axis-label"
                >
                  {label}
                </text>
              </g>
            );
          })}
          {list.map((s, idx) => {
            const rIdx = rowIndexByCid.get(s.conversation_id) ?? 0;
            const cx = pad.left + idx * slotW + slotW / 2;
            const cy = pad.top + rIdx * rowH + rowH / 2;
            const ratio = num(s.total_tokens) / maxStep;
            const radius = 3.5 + ratio * 7.5;
            const fill = COLORS.roles[s.role] || COLORS.roles.main;
            const phaseKey = s.phase || 'unknown';
            const phaseStroke = COLORS.phases[phaseKey] || COLORS.phases.unknown;
            const tip = [
              `<strong>${e(s.agent_name || s.role)}</strong> · Step ${e(s.step_index)}`,
              `Phase: ${e(PHASE_LABELS[phaseKey] || phaseKey)}`,
              `Total: ${e(formatExact(s.total_tokens))} (out: ${e(formatExact(s.output_tokens))})`,
            ].join('<br>');
            return (
              <circle
                key={`d${idx}`}
                cx={cx.toFixed(1)}
                cy={cy.toFixed(1)}
                r={radius.toFixed(1)}
                fill={fill}
                fillOpacity="0.85"
                stroke={phaseStroke}
                strokeWidth="1.5"
                data-phase={phaseKey}
                tabIndex={0}
                role="graphics-symbol"
                aria-label={`${s.agent_name || s.role} step ${s.step_index}: ${formatCompact(s.total_tokens)}`}
                data-chart-tip={tip}
              />
            );
          })}
        </svg>
      </div>
    </figure>
  );
}

function layoutTreemap(items, rect) {
  if (!items.length) return [];
  if (items.length === 1) {
    return [{ item: items[0], ...rect }];
  }
  const total = items.reduce((acc, it) => acc + it.total_tokens, 0) || 1;
  let running = 0;
  let splitIdx = 1;
  let bestDiff = Infinity;
  for (let i = 0; i < items.length - 1; i += 1) {
    running += items[i].total_tokens;
    const diff = Math.abs(running - total / 2);
    if (diff < bestDiff) {
      bestDiff = diff;
      splitIdx = i + 1;
    }
  }
  const leftItems = items.slice(0, splitIdx);
  const rightItems = items.slice(splitIdx);
  const leftSum = leftItems.reduce((acc, it) => acc + it.total_tokens, 0);
  const ratio = Math.max(0.05, Math.min(0.95, leftSum / total));

  if (rect.w >= rect.h) {
    const leftW = rect.w * ratio;
    return [
      ...layoutTreemap(leftItems, { x: rect.x, y: rect.y, w: leftW, h: rect.h }),
      ...layoutTreemap(rightItems, { x: rect.x + leftW, y: rect.y, w: rect.w - leftW, h: rect.h }),
    ];
  }
  const topH = rect.h * ratio;
  return [
    ...layoutTreemap(leftItems, { x: rect.x, y: rect.y, w: rect.w, h: topH }),
    ...layoutTreemap(rightItems, { x: rect.x, y: rect.y + topH, w: rect.w, h: rect.h - topH }),
  ];
}

function aggregateAgentResources(conversations, steps, filterConvId) {
  const byId = new Map();
  const convList = Array.isArray(conversations) ? conversations : [];
  const stepList = Array.isArray(steps) ? steps : [];

  const ensure = (cid, seed = {}) => {
    const key = cid || 'main';
    if (!byId.has(key)) {
      byId.set(key, {
        conversation_id: key,
        role: seed.role || 'main',
        agent_name: seed.agent_name || null,
        model: seed.model || null,
        input_tokens: num(seed.input_tokens),
        cache_read_tokens: num(seed.cache_read_tokens),
        output_tokens: num(seed.output_tokens),
        total_tokens: num(seed.total_tokens),
        step_count: num(seed.step_count),
        peak_context: 0,
        tool_calls: 0,
        tool_counts: new Map(),
        fromConv: Boolean(seed.fromConv),
      });
    }
    return byId.get(key);
  };

  convList.forEach((c) => {
    if (filterConvId && c.conversation_id !== filterConvId) return;
    ensure(c.conversation_id, { ...c, fromConv: true });
  });

  stepList.forEach((s) => {
    if (filterConvId && s.conversation_id !== filterConvId) return;
    const entry = ensure(s.conversation_id, {
      role: s.role,
      agent_name: s.agent_name,
      model: s.model,
      fromConv: false,
    });
    if (!entry.agent_name && s.agent_name) entry.agent_name = s.agent_name;
    if (!entry.model && s.model) entry.model = s.model;
    if (!entry.fromConv) {
      entry.input_tokens += num(s.input_tokens);
      entry.cache_read_tokens += num(s.cache_read_tokens);
      entry.output_tokens += num(s.output_tokens);
      entry.total_tokens += num(s.total_tokens);
      entry.step_count += 1;
    }
    const ctx = num(s.context_tokens) || num(s.input_tokens) + num(s.cache_read_tokens);
    if (ctx > entry.peak_context) entry.peak_context = ctx;
    if (Array.isArray(s.tools)) {
      s.tools.forEach((toolName) => {
        if (!toolName) return;
        entry.tool_calls += 1;
        entry.tool_counts.set(toolName, (entry.tool_counts.get(toolName) || 0) + 1);
      });
    }
  });

  const list = Array.from(byId.values())
    .filter((a) => a.total_tokens > 0 || a.step_count > 0)
    .sort((a, b) => b.total_tokens - a.total_tokens || b.step_count - a.step_count);

  const grandTotal = list.reduce((acc, a) => acc + a.total_tokens, 0) || 1;
  return list.map((a) => {
    const topTools = Array.from(a.tool_counts.entries())
      .sort((x, y) => y[1] - x[1])
      .slice(0, 3);
    return {
      ...a,
      label: a.agent_name || ROLE_LABELS[a.role] || a.role || 'Agent',
      share_pct: (a.total_tokens / grandTotal) * 100,
      top_tools: topTools,
    };
  });
}

export function AgentBreakdownChart({ conversations, steps, filterConvId = '' }) {
  const agents = aggregateAgentResources(conversations, steps, filterConvId);
  if (agents.length === 0) {
    return (
      <EmptyState
        title="No agent data yet"
        message="Per-agent resource usage appears once conversations and steps are recorded."
      />
    );
  }

  const width = 560;
  const height = 132;
  const tiles = layoutTreemap(agents, { x: 0, y: 0, w: width, h: height });
  const rolesPresent = Array.from(new Set(agents.map((a) => a.role)));

  return (
    <figure className="ti-chart-figure">
      <div className="ti-chart-legend">
        {rolesPresent.map((role) => (
          <span key={role}>
            <i style={{ background: COLORS.roles[role] || COLORS.roles.main }}></i>
            {ROLE_LABELS[role] || role}
          </span>
        ))}
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="ti-svg-chart ti-svg-responsive"
        role="img"
        aria-label="Resource footprint treemap by agent"
      >
        {tiles.map(({ item: a, x, y, w, h }, idx) => {
          const pad = 1.5;
          const rx = Math.max(0, x + pad);
          const ry = Math.max(0, y + pad);
          const rw = Math.max(2, w - pad * 2);
          const rh = Math.max(2, h - pad * 2);
          const fill = COLORS.roles[a.role] || COLORS.roles.main;
          const toolsSummary =
            a.top_tools.length > 0
              ? a.top_tools.map(([name, cnt]) => `${name} ×${cnt}`).join(', ')
              : 'none';
          const tip = [
            `<strong>${e(a.label)}</strong> (${e(ROLE_LABELS[a.role] || a.role)})`,
            a.model ? `Model: ${e(a.model)}` : null,
            `Tokens: ${e(formatExact(a.total_tokens))} (${e(a.share_pct.toFixed(1))}%)`,
            `In: ${e(formatExact(a.input_tokens))} · Cache: ${e(formatExact(a.cache_read_tokens))} · Out: ${e(formatExact(a.output_tokens))}`,
            `Steps: ${e(a.step_count)} · Peak Ctx: ${e(formatCompact(a.peak_context))} · Tools: ${e(a.tool_calls)} (${e(toolsSummary)})`,
          ]
            .filter(Boolean)
            .join('<br>');

          const showTitle = rw >= 68 && rh >= 32;
          const showMeta = rw >= 96 && rh >= 46;
          return (
            <g
              key={a.conversation_id || idx}
              className="ti-svg-bar-group"
              tabIndex={0}
              role="graphics-symbol"
              aria-label={`${a.label}: ${formatCompact(a.total_tokens)} tokens (${a.share_pct.toFixed(1)}%)`}
              data-chart-tip={tip}
            >
              <rect
                x={rx.toFixed(1)}
                y={ry.toFixed(1)}
                width={rw.toFixed(1)}
                height={rh.toFixed(1)}
                rx={4}
                fill={fill}
                fillOpacity="0.84"
                stroke="rgba(6, 10, 20, 0.75)"
                strokeWidth="1"
              />
              {showTitle && (
                <text
                  x={(rx + 8).toFixed(1)}
                  y={(ry + 18).toFixed(1)}
                  className="ti-svg-treemap-label"
                >
                  {a.label.slice(0, Math.max(6, Math.floor((rw - 14) / 7)))}
                </text>
              )}
              {showMeta && (
                <text
                  x={(rx + 8).toFixed(1)}
                  y={(ry + 33).toFixed(1)}
                  className="ti-svg-treemap-meta"
                >
                  {`${formatCompact(a.total_tokens)} · ${a.share_pct.toFixed(0)}%`}
                </text>
              )}
            </g>
          );
        })}
      </svg>

      <div className="ti-agent-resource-list" aria-label="Per-agent resource breakdown">
        {agents.map((a, idx) => {
          const tokSum = a.cache_read_tokens + a.input_tokens + a.output_tokens || 1;
          const pctCache = (a.cache_read_tokens / tokSum) * 100;
          const pctIn = (a.input_tokens / tokSum) * 100;
          const pctOut = (a.output_tokens / tokSum) * 100;
          return (
            <div className="ti-agent-resource-row" key={a.conversation_id || idx}>
              <div className="ti-agent-resource-head">
                <div className="ti-agent-resource-id">
                  <span className={`ti-conv-role-pill role-${a.role}`}>{a.role}</span>
                  <span className="ti-agent-resource-name">{a.label}</span>
                  {a.model && <span className="ti-agent-resource-model mono">{a.model}</span>}
                </div>
                <div className="ti-agent-resource-total mono">
                  <strong>{formatCompact(a.total_tokens)}</strong>
                  <span>{`${a.share_pct.toFixed(1)}%`}</span>
                </div>
              </div>
              <div
                className="ti-agent-mix-bar"
                title={`Cache: ${formatExact(a.cache_read_tokens)} · Input: ${formatExact(a.input_tokens)} · Output: ${formatExact(a.output_tokens)}`}
              >
                {pctCache > 0 && (
                  <span style={{ width: `${pctCache.toFixed(2)}%`, background: COLORS.cache }} />
                )}
                {pctIn > 0 && (
                  <span style={{ width: `${pctIn.toFixed(2)}%`, background: COLORS.input }} />
                )}
                {pctOut > 0 && (
                  <span style={{ width: `${pctOut.toFixed(2)}%`, background: COLORS.output }} />
                )}
              </div>
              <div className="ti-agent-resource-stats mono">
                <span>{`${a.step_count} steps`}</span>
                {a.peak_context > 0 && <span>{`peak ctx ${formatCompact(a.peak_context)}`}</span>}
                <span>{`in ${formatCompact(a.input_tokens)} · cache ${formatCompact(a.cache_read_tokens)} · out ${formatCompact(a.output_tokens)}`}</span>
                {a.tool_calls > 0 && (
                  <span className="ti-agent-tools-chip">
                    {`${a.tool_calls} tools (${a.top_tools.map(([n, c]) => `${n}×${c}`).join(', ')})`}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </figure>
  );
}

export function PhaseBreakdownChart({ phases, steps }) {
  let list = Array.isArray(phases) ? phases.filter((p) => num(p.total_tokens) > 0 || num(p.step_count) > 0) : [];
  if (list.length === 0 && Array.isArray(steps) && steps.length > 0) {
    const byPhase = new Map();
    steps.forEach((s) => {
      const k = s.phase || 'unknown';
      const cur = byPhase.get(k) || {
        phase: k,
        step_count: 0,
        input_tokens: 0,
        cache_read_tokens: 0,
        output_tokens: 0,
        total_tokens: 0,
      };
      cur.step_count += 1;
      cur.input_tokens += num(s.input_tokens);
      cur.cache_read_tokens += num(s.cache_read_tokens);
      cur.output_tokens += num(s.output_tokens);
      cur.total_tokens += num(s.total_tokens);
      byPhase.set(k, cur);
    });
    const sumTot = Array.from(byPhase.values()).reduce((a, b) => a + b.total_tokens, 0) || 1;
    list = Array.from(byPhase.values()).map((p) => ({
      ...p,
      share_pct: (p.total_tokens / sumTot) * 100,
    }));
  }

  if (list.length === 0) {
    return (
      <EmptyState
        title="No phase telemetry yet"
        message="Per-phase token breakdown appears once workflow turns are recorded."
      />
    );
  }

  const ordered = [...list].sort((a, b) => {
    const ia = PHASE_ORDER.indexOf(a.phase);
    const ib = PHASE_ORDER.indexOf(b.phase);
    const ra = ia === -1 ? 999 : ia;
    const rb = ib === -1 ? 999 : ib;
    if (ra !== rb) return ra - rb;
    return num(b.total_tokens) - num(a.total_tokens);
  });

  const grandTotal = ordered.reduce((acc, p) => acc + num(p.total_tokens), 0) || 1;
  const maxTok = Math.max(1, ...ordered.map((p) => num(p.total_tokens)));
  const rowH = 30;
  const pad = { top: 8, right: 86, bottom: 8, left: 148 };
  const width = 560;
  const height = pad.top + pad.bottom + ordered.length * rowH;
  const plotW = width - pad.left - pad.right;

  return (
    <figure className="ti-chart-figure">
      <div className="ti-chart-legend">
        <span><i style={{ background: COLORS.cache }}></i>Cache Read</span>
        <span><i style={{ background: COLORS.input }}></i>Input</span>
        <span><i style={{ background: COLORS.output }}></i>Output</span>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="ti-svg-chart ti-svg-responsive"
        role="img"
        aria-label="Token usage breakdown by workflow phase"
      >
        {ordered.map((p, idx) => {
          const y = pad.top + idx * rowH + 6;
          const barH = 16;
          const cache = num(p.cache_read_tokens);
          const inp = num(p.input_tokens);
          const out = num(p.output_tokens);
          const tot = num(p.total_tokens);
          const share = p.share_pct != null ? num(p.share_pct) : (tot / grandTotal) * 100;
          const phaseKey = p.phase || 'unknown';
          const phaseColor = COLORS.phases[phaseKey] || COLORS.phases.unknown;
          const phaseLabel = PHASE_LABELS[phaseKey] || phaseKey;
          const wCache = (cache / maxTok) * plotW;
          const wIn = (inp / maxTok) * plotW;
          const wOut = (out / maxTok) * plotW;
          const tip = [
            `<strong>${e(phaseLabel)}</strong> (${e(p.step_count)} turns)`,
            `Total: ${e(formatExact(tot))} (${e(share.toFixed(1))}%)`,
            `In: ${e(formatExact(inp))} · Cache: ${e(formatExact(cache))} · Out: ${e(formatExact(out))}`,
          ].join('<br>');
          return (
            <g
              key={phaseKey}
              className="ti-svg-bar-group"
              data-phase={phaseKey}
              tabIndex={0}
              role="graphics-symbol"
              aria-label={`${phaseLabel}: ${formatCompact(tot)} tokens (${share.toFixed(1)}%)`}
              data-chart-tip={tip}
            >
              <circle cx={12} cy={y + barH / 2} r={4} fill={phaseColor} />
              <text x={pad.left - 8} y={y + 12} textAnchor="end" className="ti-svg-axis-label">
                {phaseLabel.slice(0, 20)}
              </text>
              {wCache > 0 && (
                <rect
                  x={pad.left}
                  y={y}
                  width={Math.max(1, wCache).toFixed(1)}
                  height={barH}
                  fill={COLORS.cache}
                  rx={2}
                />
              )}
              {wIn > 0 && (
                <rect
                  x={(pad.left + wCache).toFixed(1)}
                  y={y}
                  width={Math.max(1, wIn).toFixed(1)}
                  height={barH}
                  fill={COLORS.input}
                />
              )}
              {wOut > 0 && (
                <rect
                  x={(pad.left + wCache + wIn).toFixed(1)}
                  y={y}
                  width={Math.max(1, wOut).toFixed(1)}
                  height={barH}
                  fill={COLORS.output}
                />
              )}
              <text
                x={(pad.left + wCache + wIn + wOut + 6).toFixed(1)}
                y={y + 12}
                className="ti-svg-axis-label"
              >
                {`${formatCompact(tot)} · ${share.toFixed(0)}%`}
              </text>
            </g>
          );
        })}
      </svg>
      <div className="ti-agent-resource-list ti-phase-breakdown-list" aria-label="Per-phase token breakdown">
        {ordered.map((p) => {
          const phaseKey = p.phase || 'unknown';
          const phaseColor = COLORS.phases[phaseKey] || COLORS.phases.unknown;
          const phaseLabel = PHASE_LABELS[phaseKey] || phaseKey;
          const tot = num(p.total_tokens);
          const share = p.share_pct != null ? num(p.share_pct) : (tot / grandTotal) * 100;
          return (
            <div className="ti-agent-resource-row" key={phaseKey} data-phase-row={phaseKey}>
              <div className="ti-agent-resource-head">
                <div className="ti-agent-resource-id">
                  <span className="ti-driver-dot" style={{ background: phaseColor }} />
                  <span className="ti-agent-resource-name">{phaseLabel}</span>
                </div>
                <div className="ti-agent-resource-total mono">
                  <strong>{formatCompact(tot)}</strong>
                  <span>{`${share.toFixed(1)}%`}</span>
                </div>
              </div>
              <div className="ti-agent-resource-stats mono">
                <span>{`${num(p.step_count)} turns`}</span>
                <span>{`in ${formatCompact(p.input_tokens)} · cache ${formatCompact(p.cache_read_tokens)} · out ${formatCompact(p.output_tokens)}`}</span>
              </div>
            </div>
          );
        })}
      </div>
    </figure>
  );
}

export function ToolCostChart({ tools }) {
  const list = Array.isArray(tools) ? tools : [];
  if (list.length === 0) {
    return (
      <EmptyState
        title="No tool calls recorded"
        message="Tool-level cost attribution appears when steps invoke tools."
      />
    );
  }
  const topTools = list.slice(0, 10);
  const rowH = 28;
  const pad = { top: 8, right: 76, bottom: 8, left: 136 };
  const width = 560;
  const height = pad.top + pad.bottom + topTools.length * rowH;
  const plotW = width - pad.left - pad.right;
  const maxTok = Math.max(1, ...topTools.map((t) => num(t.total_tokens)));

  return (
    <figure className="ti-chart-figure">
      <div className="ti-chart-legend">
        <span><i style={{ background: COLORS.input }}></i>Next-Step Fresh Input</span>
        <span><i style={{ background: COLORS.output }}></i>Call Output</span>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="ti-svg-chart ti-svg-responsive"
        role="img"
        aria-label="Tool token cost breakdown"
      >
        {topTools.map((t, idx) => {
          const y = pad.top + idx * rowH + 5;
          const barH = 16;
          const outTok = num(t.output_tokens);
          const margIn = num(t.marginal_input_tokens);
          const tot = num(t.total_tokens);
          const wIn = (margIn / maxTok) * plotW;
          const wOut = (outTok / maxTok) * plotW;
          const tip = [
            `<strong>${e(t.tool_name)}</strong> (${e(t.call_count)} calls)`,
            `Next-step Fresh Input: ${e(formatExact(margIn))}`,
            `Call Output Tokens: ${e(formatExact(outTok))}`,
            `Tool Result Volume: ${e(formatExact(t.result_chars))} chars (~${e(formatExact(t.est_result_tokens))} tok)`,
          ].join('<br>');
          return (
            <g
              key={idx}
              className="ti-svg-bar-group"
              tabIndex={0}
              role="graphics-symbol"
              aria-label={`${t.tool_name}: ${formatCompact(tot)} attributed tokens`}
              data-chart-tip={tip}
            >
              <text x={pad.left - 8} y={y + 12} textAnchor="end" className="ti-svg-axis-label">
                {String(t.tool_name).slice(0, 20)}
              </text>
              {margIn > 0 && (
                <rect
                  x={pad.left}
                  y={y}
                  width={Math.max(1, wIn).toFixed(1)}
                  height={barH}
                  fill={COLORS.input}
                  rx={2}
                />
              )}
              {outTok > 0 && (
                <rect
                  x={(pad.left + wIn).toFixed(1)}
                  y={y}
                  width={Math.max(1, wOut).toFixed(1)}
                  height={barH}
                  fill={COLORS.output}
                />
              )}
              <text
                x={(pad.left + wIn + wOut + 6).toFixed(1)}
                y={y + 12}
                className="ti-svg-axis-label"
              >
                {`${formatCompact(tot)} · ${t.call_count}×`}
              </text>
            </g>
          );
        })}
      </svg>
      <div className="ti-tool-table-wrap">
        <table className="ti-tool-table">
          <thead>
            <tr>
              <th>Tool</th>
              <th className="ti-num">Calls</th>
              <th className="ti-num">Fresh In</th>
              <th className="ti-num">Call Out</th>
              <th className="ti-num">Result Size</th>
              <th className="ti-num">Total</th>
            </tr>
          </thead>
          <tbody>
            {list.slice(0, 12).map((t, i) => (
              <tr key={i}>
                <td className="mono">{t.tool_name}</td>
                <td className="mono ti-num">{formatExact(t.call_count)}</td>
                <td className="mono ti-num">{formatCompact(t.marginal_input_tokens)}</td>
                <td className="mono ti-num">{formatCompact(t.output_tokens)}</td>
                <td className="mono ti-num">{formatCompact(t.result_chars)} ch</td>
                <td className="mono ti-num">
                  <strong>{formatCompact(t.total_tokens)}</strong>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}

export function OutputDriversChart({ outputDrivers, steps }) {
  const list = Array.isArray(outputDrivers)
    ? outputDrivers.filter((d) => num(d.output_tokens) > 0)
    : [];
  if (list.length === 0) {
    return (
      <EmptyState
        title="No output tokens yet"
        message="Output driver attribution appears once the model generates responses."
      />
    );
  }
  const totalOut = list.reduce((acc, d) => acc + num(d.output_tokens), 0) || 1;
  const cx = 75;
  const cy = 75;
  const r = 52;
  const circ = 2 * Math.PI * r;
  let offset = 0;

  const arcs = [];
  const legend = [];
  list.forEach((d, i) => {
    const val = num(d.output_tokens);
    const frac = val / totalOut;
    const dash = frac * circ;
    const color = COLORS[d.category] || '#64748b';
    const label = DRIVER_LABELS[d.category] || d.category;
    const tip = `<strong>${e(label)}</strong><br>${e(formatExact(val))} output tokens (${e((frac * 100).toFixed(1))}%)`;
    arcs.push(
      <circle
        key={`a${i}`}
        cx={cx}
        cy={cy}
        r={r}
        fill="none"
        stroke={color}
        strokeWidth={20}
        strokeDasharray={`${dash.toFixed(2)} ${(circ - dash).toFixed(2)}`}
        strokeDashoffset={(-offset).toFixed(2)}
        transform={`rotate(-90 ${cx} ${cy})`}
        tabIndex={0}
        role="graphics-symbol"
        aria-label={`${label}: ${formatCompact(val)} output tokens`}
        data-chart-tip={tip}
      />
    );
    offset += dash;
    legend.push(
      <div className="ti-driver-row" key={`l${i}`}>
        <span className="ti-driver-dot" style={{ background: color }}></span>
        <span className="ti-driver-name">{label}</span>
        <span className="ti-driver-val mono">
          {`${formatCompact(val)} (${(frac * 100).toFixed(1)}%)`}
        </span>
      </div>
    );
  });

  const topSteps = (Array.isArray(steps) ? [...steps] : [])
    .sort((a, b) => num(b.output_tokens) - num(a.output_tokens))
    .slice(0, 5);

  return (
    <div className="ti-drivers-layout">
      <div className="ti-drivers-donut-wrap">
        <svg
          viewBox="0 0 150 150"
          width="150"
          height="150"
          role="img"
          aria-label="Output token drivers donut chart"
        >
          {arcs}
          <text x={cx} y={cy - 2} textAnchor="middle" className="ti-svg-donut-total">
            {formatCompact(totalOut)}
          </text>
          <text x={cx} y={cy + 14} textAnchor="middle" className="ti-svg-donut-sub">
            output tok
          </text>
        </svg>
      </div>
      <div className="ti-drivers-details">
        <div className="ti-drivers-legend">{legend}</div>
        {topSteps.length > 0 && (
          <div className="ti-top-steps">
            <div className="ti-meta-label">HEAVIEST OUTPUT STEPS</div>
            {topSteps.map((s, i) => (
              <div className="ti-top-step-row mono" key={i}>
                <span>{`S${s.step_index} · ${s.agent_name || s.role} · ${PHASE_LABELS[s.phase] || s.phase || 'Other'}`}</span>
                <span>{s.tools && s.tools.length ? s.tools.join(', ') : 'text'}</span>
                <strong>{formatCompact(s.output_tokens)} out</strong>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
