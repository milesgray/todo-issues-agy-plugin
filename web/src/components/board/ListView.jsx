import React from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { formatPrLabel, formatStage2Command, getSafePrUrl } from '../../lib/format.js';
import TokenBadge from './TokenBadge.jsx';

function Row({ iss }) {
  const { state, actions } = useApp();
  const swarmOn = !state.config || state.config.use_swarm !== false;
  const projShort = iss.project_path ? iss.project_path.split('/').filter(Boolean).slice(-1)[0] : '--';
  const updated = iss.updated_at
    ? new Date(iss.updated_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : '--';
  const act = (a) => (e) => { e.stopPropagation(); actions.quickCardAction(a, iss.id); };
  const blockedBy = iss.blocked_by || [];
  const blocks = iss.blocks || [];
  const prUrl = iss.status === 'done' ? getSafePrUrl(iss) : null;
  const prLabel = prUrl ? formatPrLabel(iss) : '';
  const statusLabel =
    iss.status === 'implementing' && iss.current_stage === 'closeout' ? 'closeout' : iss.status;
  return (
    <tr
      className={iss.id === state.selectedIssueId ? 'selected' : ''}
      data-row-issue-id={iss.id}
      onClick={(e) => { if (e.target.closest('button, a')) return; actions.loadIssueDetail(iss.id); }}
      onDoubleClick={(e) => { if (e.target.closest('button, a')) return; actions.openDetail(iss.id); }}
    >
      <td className="mono">{iss.id}</td>
      <td>
        <div style={{ fontWeight: 600 }}>{iss.title}</div>
        <div style={{ display: 'flex', gap: '4px', marginTop: '3px', flexWrap: 'wrap' }}>
          {iss.feature && <span className="ti-feature-badge">◆ {iss.feature}</span>}
          {blockedBy.length > 0 && <span className="ti-dep-badge dep-blocked">⊘ Blocked by {blockedBy.join(', ')}</span>}
          {blocks.length >= 2 && <span className="ti-dep-badge dep-overlap">⚠ {blocks.length} depend on this: {blocks.join(', ')}</span>}
          {(iss.labels || []).map((l, i) => <span className="ti-tag" key={`${l}-${i}`}>{l}</span>)}
        </div>
      </td>
      <td><span className={`ti-priority-pill prio-${iss.priority}`}>{iss.priority}</span></td>
      <td><span className={`ti-status-pill status-${iss.status}`}>{statusLabel}</span></td>
      <td className="mono">{iss.model_tier} · {formatStage2Command(iss.stop_phase, swarmOn)}</td>
      <td className="ti-list-tokens-cell"><TokenBadge issue={iss} /></td>
      <td className="mono" title={iss.project_path || ''}>{projShort}</td>
      <td className="mono">{updated}</td>
      <td className="text-right">
        <div className="ti-list-actions">
          <button type="button" className="ti-btn ti-btn-ghost ti-btn-xs" data-card-action="details" data-issue-id={iss.id}
            title="Open issue details, workflow controls & diagram" onClick={act('details')}>Details</button>
          {iss.status === 'ready' || iss.status === 'backlog' ? (
            <button type="button" className="ti-btn ti-btn-primary ti-btn-xs" data-card-action="start" data-issue-id={iss.id} onClick={act('start')}>▶ Start</button>
          ) : iss.status === 'planning' || iss.status === 'implementing' ? (
            <button type="button" className="ti-btn ti-btn-danger-outline ti-btn-xs" data-card-action="cancel" data-issue-id={iss.id} onClick={act('cancel')}>■ Cancel</button>
          ) : iss.status === 'failed' || iss.status === 'cancelled' ? (
            <button type="button" className="ti-btn ti-btn-secondary ti-btn-xs" data-card-action="retry" data-issue-id={iss.id} onClick={act('retry')}>↻ Retry</button>
          ) : prUrl ? (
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
          ) : (
            <span className="mono" style={{ fontSize: '11px', color: 'var(--ti-text-muted)' }} title="Change status from Done to start or cancel">Locked (Done)</span>
          )}
        </div>
      </td>
    </tr>
  );
}

export default function ListView({ hidden }) {
  const { state, actions } = useApp();
  const list = state.list;
  const items = list.items || [];
  const shown = items.length;
  const total = list.total;
  const footerVisible = !(total === 0 || (!list.hasMore && shown >= total));
  const remaining = Math.max(0, total - shown);
  const nextBatch = Math.min(state.pageSize, remaining);
  const label = list.loadingMore ? 'Loading…' : `Show more (+${nextBatch} · ${remaining} remaining)`;

  return (
    <div className={`ti-list-view${hidden ? ' hidden' : ''}`} id="listView">
      <table className="ti-table">
        <thead>
          <tr>
            <th>ID</th>
            <th>Title &amp; Labels</th>
            <th>Priority</th>
            <th>Status / Stage</th>
            <th>Model · Stop Phase</th>
            <th>Tokens</th>
            <th>Project</th>
            <th>Updated</th>
            <th className="text-right">Actions</th>
          </tr>
        </thead>
        <tbody id="listTableBody">
          {items.length ? (
            items.map((iss) => <Row key={iss.id} iss={iss} />)
          ) : (
            <tr>
              <td colSpan="9" style={{ textAlign: 'center', color: 'var(--ti-text-muted)', padding: '28px' }}>
                No issues match current filter.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      <div className={`ti-list-show-more${footerVisible ? '' : ' hidden'}`} id="listPaginationFooter">
        {footerVisible && (
          <>
            <span className="ti-pagination-meta mono">Showing {shown} of {total} issues</span>
            <button type="button" className="ti-btn ti-btn-secondary ti-btn-sm ti-show-more-btn" id="btnListShowMore"
              disabled={list.loadingMore} onClick={() => actions.loadMoreList()}>
              {label}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
