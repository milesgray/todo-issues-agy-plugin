import React from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { formatPrLabel, formatStage2Command, getSafePrUrl, renderCardSnippet } from '../../lib/format.js';
import TokenBadge from './TokenBadge.jsx';

const lastSeg = (p) => (p ? p.split('/').filter(Boolean).slice(-1)[0] : '');

export default function IssueCard({ issue: iss }) {
  const { state, actions } = useApp();
  const swarmOn = !state.config || state.config.use_swarm !== false;
  const selected = iss.id === state.selectedIssueId;
  const stopLabel =
    iss.stop_phase === 'full' ? 'full-flow' : iss.stop_phase === 'quick' ? 'full-flow_todo:quick' : `full-flow:${iss.stop_phase}`;
  const projShort = lastSeg(iss.project_path) || 'default';
  const wtShort = lastSeg(iss.worktree_path);
  const diagStatus = iss.diagram_status || 'none';
  const blockedBy = Array.isArray(iss.blocked_by) ? iss.blocked_by : [];
  const dependsOn = Array.isArray(iss.depends_on) ? iss.depends_on : [];
  const blocksList = Array.isArray(iss.blocks) ? iss.blocks : [];
  const sharedPeers = iss.shared_dependency_peers && typeof iss.shared_dependency_peers === 'object' ? iss.shared_dependency_peers : {};
  const isBlocked = blockedBy.length > 0;
  const sharedEntries = Object.entries(sharedPeers).filter(([, peers]) => Array.isArray(peers) && peers.length > 0);

  let actionBtn = null;
  if (iss.status === 'ready' || iss.status === 'backlog') {
    actionBtn = isBlocked ? (
      <button type="button" className="ti-btn ti-btn-primary ti-btn-xs" data-card-action="start" data-issue-id={iss.id}
        disabled title={`Blocked by incomplete dependencies: ${blockedBy.join(', ')}`}
        onClick={(e) => e.stopPropagation()}>⊘ Blocked</button>
    ) : (
      <button type="button" className="ti-btn ti-btn-primary ti-btn-xs" data-card-action="start" data-issue-id={iss.id}
        title={`Start Stage 0 (validity) → Stage 1 (/new) → Stage 2 (${formatStage2Command(iss.stop_phase, swarmOn)})`}
        onClick={(e) => { e.stopPropagation(); actions.quickCardAction('start', iss.id); }}>▶ Start</button>
    );
  } else if (iss.status === 'planning' || iss.status === 'implementing') {
    actionBtn = (
      <button type="button" className="ti-btn ti-btn-danger-outline ti-btn-xs" data-card-action="cancel" data-issue-id={iss.id}
        onClick={(e) => { e.stopPropagation(); actions.quickCardAction('cancel', iss.id); }}>■ Cancel</button>
    );
  } else if (iss.status === 'failed' || iss.status === 'cancelled') {
    actionBtn = (
      <button type="button" className="ti-btn ti-btn-secondary ti-btn-xs" data-card-action="retry" data-issue-id={iss.id}
        onClick={(e) => { e.stopPropagation(); actions.quickCardAction('retry', iss.id); }}>↻ Retry</button>
    );
  }

  const stageBadge =
    iss.status === 'planning'
      ? iss.current_stage === 'validating' ? 'STAGE 0: Validity Check' : 'STAGE 1: /new'
      : iss.status === 'implementing'
        ? iss.current_stage === 'closeout'
          ? 'STAGE 3: Closeout'
          : `STAGE 2: ${formatStage2Command(iss.stop_phase, swarmOn)}`
        : String(iss.status || '').toUpperCase();

  const prUrl = iss.status === 'done' ? getSafePrUrl(iss) : null;
  const prLabel = prUrl ? formatPrLabel(iss) : '';
  const snippet = iss.description ? renderCardSnippet(iss.description) : '';

  return (
    <article
      className={`ti-card ${selected ? 'selected' : ''}`}
      draggable="true"
      data-issue-id={iss.id}
      onClick={(e) => { if (e.target.closest('button, a')) return; actions.loadIssueDetail(iss.id); }}
      onDoubleClick={(e) => { if (e.target.closest('button, a')) return; actions.openDetail(iss.id); }}
      onDragStart={(e) => e.dataTransfer.setData('text/plain', iss.id)}
    >
      <div className="ti-card-top">
        <span className="ti-card-id mono">{iss.id}</span>
        <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }}>
          <span className={`ti-status-pill status-${iss.status}`}>{stageBadge}</span>
          <span className={`ti-priority-pill prio-${iss.priority}`}>{iss.priority}</span>
        </div>
      </div>
      <h4 className="ti-card-title">{iss.title}</h4>
      {snippet && <p className="ti-card-desc" dangerouslySetInnerHTML={{ __html: snippet }} />}
      <div className="ti-card-tags">
        {iss.feature && <span className="ti-feature-badge" title={`Feature: ${iss.feature}`}>◆ {iss.feature}</span>}
        {isBlocked ? (
          <span className="ti-dep-badge dep-blocked" title={`Cannot start until completed: ${blockedBy.join(', ')}`}>⊘ Blocked by {blockedBy.join(', ')}</span>
        ) : dependsOn.length > 0 ? (
          <span className="ti-dep-badge dep-met" title={`All prerequisites done: ${dependsOn.join(', ')}`}>✓ Deps met ({dependsOn.length})</span>
        ) : null}
        {blocksList.length === 1 && (
          <span className="ti-dep-badge dep-blocks" title={`Prerequisite for ${blocksList[0]}`}>↳ Blocks {blocksList[0]}</span>
        )}
        {iss.source_type && iss.source_type !== 'manual' && (
          <span className={`ti-source-badge ${iss.source_type.includes('cartographer') ? 'src-cartographer' : ''}`} title={iss.source_ref || iss.source_type}>
            {iss.source_type === 'next-steps-cartographer' ? 'cartographer' : iss.source_type}
          </span>
        )}
        {iss.seen_count > 1 && (
          <span className="ti-seen-badge" title={`Deduplicated ${iss.seen_count - 1} repeated suggestion(s)`}>×{iss.seen_count}</span>
        )}
        {diagStatus === 'ready' ? (
          <span className="ti-diagram-badge diag-ready" title={`Archify diagram ready (${iss.diagram_type || 'diagram'})`}>◇ {iss.diagram_type || 'diagram'}</span>
        ) : diagStatus === 'generating' || diagStatus === 'pending' ? (
          <span className={`ti-diagram-badge diag-${diagStatus}`} title={`Archify diagram ${diagStatus}`}>◇ {diagStatus}…</span>
        ) : diagStatus === 'failed' ? (
          <span className="ti-diagram-badge diag-failed" title={iss.diagram_error || 'Diagram generation failed'}>◇ failed</span>
        ) : null}
        <span className="ti-tag mono">{iss.model_tier}</span>
        <span className="ti-tag mono" title={`Stage 2 command: ${formatStage2Command(iss.stop_phase, swarmOn)}`}>/{stopLabel}</span>
        <span className="ti-tag mono" title={iss.project_path || ''}>{projShort}</span>
        {wtShort && (
          <span className="ti-tag mono" title={`Isolated git worktree: ${iss.worktree_path} (${iss.branch_name || ''})`}>⑂ {wtShort}</span>
        )}
        {(iss.labels || []).slice(0, 3).map((l, i) => <span className="ti-tag" key={`${l}-${i}`}>{l}</span>)}
      </div>
      {blocksList.length >= 2 && (
        <div className="ti-dep-overlap-alert" title={`Multiple issues depend on ${iss.id} — inspect to check if they overlap or are duplicates`}>
          ⚠ <strong>{blocksList.length} issues depend on this:</strong> <span className="mono">{blocksList.join(', ')}</span>{' '}
          <span className="ti-dep-overlap-hint">(check if same)</span>
        </div>
      )}
      {sharedEntries.length > 0 && (
        <div className="ti-dep-overlap-alert" title="Other open issues depend on the same prerequisite — check if they are the same work">
          ⑂ <strong>Shared dep:</strong>{' '}
          {sharedEntries.map(([prereqId, peers], i) => (
            <React.Fragment key={prereqId}>
              {i > 0 && ' · '}
              <span className="mono">{prereqId}</span> ↔ <span className="mono">{peers.join(', ')}</span>
            </React.Fragment>
          ))}{' '}
          <span className="ti-dep-overlap-hint">(check if same)</span>
        </div>
      )}
      <div className="ti-card-footer">
        <div className="ti-card-meta-group">
          <span className="ti-card-meta mono">
            {iss.conversation_id ? `conv:${iss.conversation_id.slice(0, 8)}` : `runs:${iss.run_count || 0}`}
          </span>
          <TokenBadge issue={iss} />
        </div>
        <div className="ti-card-actions">
          {prUrl && (
            <a
              className="ti-btn ti-btn-ghost ti-btn-xs ti-pr-link mono"
              href={prUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={`Open ${prLabel}: ${prUrl}`}
              onClick={(e) => e.stopPropagation()}
            >
              ↗ {prLabel}
            </a>
          )}
          <button type="button" className="ti-btn ti-btn-ghost ti-btn-xs" data-card-action="details" data-issue-id={iss.id}
            title="Open issue details, workflow controls & diagram"
            onClick={(e) => { e.stopPropagation(); actions.quickCardAction('details', iss.id); }}>
            Details
          </button>
          {actionBtn}
        </div>
      </div>
    </article>
  );
}
