import React from 'react';
import { useApp } from '../../store/AppContext.jsx';
import {
  formatAnalyzerKind,
  formatAnalyzerSummary,
  formatStage2Command,
  getActiveAnalyzers,
} from '../../lib/format.js';

export default function PipelineStrip() {
  const { state } = useApp();
  const cfg = state.config;
  const swarmOn = !cfg || cfg.use_swarm !== false;
  const autoOn = Boolean(cfg && cfg.auto_queue_enabled);
  const maxConc = (cfg && cfg.max_concurrent_per_project) || 3;
  const useWt = !cfg || cfg.use_worktrees !== false;

  const c = state.counts || {};
  const readyCount = c.ready || 0;
  const doneCount = c.done || 0;
  const planningCount = c.planning || 0;
  const implCount = c.implementing || 0;
  const activeSource =
    state.viewMode === 'kanban'
      ? state.kanban.active.items
      : state.list.items.filter((i) => i.status === 'planning' || i.status === 'implementing');
  const validatingCount = activeSource.filter((i) => i.status === 'planning' && i.current_stage === 'validating').length;
  const newStageCount = Math.max(0, planningCount - validatingCount);
  const closeoutCount = activeSource.filter((i) => i.status === 'implementing' && i.current_stage === 'closeout').length;
  const devStageCount = Math.max(0, implCount - closeoutCount);

  const activeIssues = activeSource.filter((i) => i.status === 'planning' || i.status === 'implementing');
  const activeRunFallback =
    activeIssues.length === 0 && state.pluginStatus?.state?.active_runs
      ? Object.values(state.pluginStatus.state.active_runs)
      : [];

  let running = false;
  let text;
  if (activeIssues.length > 0) {
    running = true;
    const summaries = activeIssues.map((iss) => {
      const stg =
        iss.status === 'planning'
          ? iss.current_stage === 'validating' ? 'validity-check' : '/new'
          : iss.current_stage === 'closeout'
            ? 'closeout'
            : formatStage2Command(iss.stop_phase, swarmOn);
      const wtShort = iss.worktree_path ? ` @${iss.worktree_path.split('/').filter(Boolean).slice(-1)[0]}` : '';
      return `${iss.id} (${stg}${wtShort})`;
    });
    text = `Running ${activeIssues.length}/${maxConc}: ${summaries.join(' · ')}`;
  } else if (activeRunFallback.length > 0) {
    running = true;
    const summaries = activeRunFallback.map((r) => `${r.issue_id} (${r.stage || 'active'})`);
    text = `Running ${activeRunFallback.length}/${maxConc}: ${summaries.join(' · ')}`;
  } else {
    text = autoOn
      ? `Auto-Queue armed · waiting for Ready issues (0/${maxConc} active)`
      : `Slots idle (0/${maxConc} active · ${useWt ? 'worktrees enabled' : 'shared'})`;
  }

  const activeAnalyzers = getActiveAnalyzers(state);

  const chip = (active) => `ti-stage-chip${active ? ' active-stage' : ''}`;
  return (
    <div className="ti-pipeline-strip">
      <div className="ti-pipeline-stages">
        <div className="ti-stage-chip" id="pipeChipReady">
          <span className="ti-stage-idx">Q</span>
          <span className="ti-stage-title">Ready Queue</span>
          <span className="ti-stage-count mono" id="countReadyBadge">{readyCount}</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div className={chip(validatingCount > 0)} id="pipeChipValidate">
          <span className="ti-stage-idx">0</span>
          <span className="ti-stage-title">Stage 0: Validity</span>
          <span className="ti-stage-desc">Done? · Changed?</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div className={chip(newStageCount > 0)} id="pipeChipNew">
          <span className="ti-stage-idx">1</span>
          <span className="ti-stage-title">Stage 1: <code>/new</code></span>
          <span className="ti-stage-desc">Branch · Specs · Plan DAG</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div className="ti-stage-gate" id="pipeChipGate">
          <span>Gate: Clean Exit</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div
          className={chip(devStageCount > 0)}
          id="pipeChipFlow"
          title={swarmOn
            ? 'Stage 2 runs /swarm + /full-flow_todo (Swarm UI board & coordinated worker waves)'
            : 'Stage 2 runs legacy /full-flow directly'}
        >
          <span className="ti-stage-idx">2</span>
          <span className="ti-stage-title">
            {swarmOn ? (
              <>Stage 2: <code>/swarm</code> + <code>/full-flow_todo</code></>
            ) : (
              <>Stage 2: <code>/full-flow</code></>
            )}
          </span>
          <span className="ti-stage-desc">Refine · Dev · Audits</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div
          className={chip(closeoutCount > 0)}
          id="pipeChipCloseout"
          title="Stage 3 runs Closeout in a fresh conversation (/verify → /save-todo → /review → /merge-todo)"
        >
          <span className="ti-stage-idx">3</span>
          <span className="ti-stage-title">Stage 3: Closeout</span>
          <span className="ti-stage-desc">Verify · PR · Review · Merge</span>
        </div>
        <span className="ti-stage-arrow">→</span>
        <div className="ti-stage-chip" id="pipeChipDone">
          <span className="ti-stage-idx">✓</span>
          <span className="ti-stage-title">Done</span>
          <span className="ti-stage-count mono" id="countDoneBadge">{doneCount}</span>
        </div>
      </div>

      <div className="ti-pipeline-status-group">
        {activeAnalyzers.length > 0 && (
          <div
            className="ti-analyzer-banner running"
            id="activeAnalyzerBanner"
            role="status"
            aria-live="polite"
            title={activeAnalyzers
              .map((a) => `${formatAnalyzerKind(a.kind)} · ${a.trigger_source || 'post_pr'} · ${a.conversation_id || ''}`)
              .join('\n')}
          >
            <span className="ti-analyzer-spinner" aria-hidden="true"></span>
            <span className="ti-analyzer-text" id="activeAnalyzerText">
              {`Analyzing: ${activeAnalyzers.map(formatAnalyzerSummary).join(' · ')}`}
            </span>
          </div>
        )}
        <div className={`ti-active-run-banner${running ? ' running' : ''}`} id="activeRunBanner">
          <span className="ti-run-dot"></span>
          <span className="ti-run-text" id="activeRunText">{text}</span>
        </div>
      </div>
    </div>
  );
}
