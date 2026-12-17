import React, { useState } from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { apiFetch } from '../../lib/api.js';
import { API_BASE, KANBAN_COLUMNS } from '../../lib/constants.js';
import IssueCard from './IssueCard.jsx';

const COLUMNS = [
  { key: 'backlog', status: 'backlog', title: 'Backlog', dot: 'dot-slate', id: 'Backlog' },
  { key: 'ready', status: 'ready', title: 'Ready', dot: 'dot-indigo', id: 'Ready' },
  { key: 'active', status: 'in_progress', title: null, dot: 'dot-violet pulse', id: 'Active', cls: ' ti-col-active' },
  { key: 'done', status: 'done', title: 'Done', dot: 'dot-emerald', id: 'Done' },
  { key: 'failed', status: 'failed', title: 'Failed / Cancelled', dot: 'dot-rose', id: 'Failed' },
];

function Column({ col }) {
  const { state, actions } = useApp();
  const [dragOver, setDragOver] = useState(false);
  const meta = KANBAN_COLUMNS[col.key];
  const cs = state.kanban[col.key];
  const items = cs.items || [];
  const shown = items.length;
  const total = cs.total;
  const dropStatus = meta.dropStatus;

  const countText = shown < total ? `${shown}/${total}` : String(total);
  const countTitle = shown < total ? `Showing ${shown} of ${total} issues` : `${total} issue${total === 1 ? '' : 's'}`;

  const dropProps = dropStatus
    ? {
        'data-drop-status': dropStatus,
        onDragOver: (e) => { e.preventDefault(); setDragOver(true); },
        onDragLeave: () => setDragOver(false),
        onDrop: async (e) => {
          e.preventDefault();
          setDragOver(false);
          const issueId = e.dataTransfer.getData('text/plain');
          if (!issueId || !dropStatus) return;
          try {
            await apiFetch(`${API_BASE}/issues/${encodeURIComponent(issueId)}`, {
              method: 'PATCH',
              body: JSON.stringify({ status: dropStatus }),
            });
            actions.showToast(`Moved ${issueId} to ${dropStatus}`);
            await actions.refreshAll();
          } catch (err) {
            actions.showToast(err.message, true);
          }
        },
      }
    : {};

  const remaining = Math.max(0, total - shown);
  const nextBatch = Math.min(state.pageSize, remaining);
  const label = cs.loadingMore ? 'Loading…' : `Show more (+${nextBatch} · ${remaining} left)`;

  return (
    <div className={`ti-kanban-col${col.cls || ''}`} data-status={col.status}>
      <div className="ti-col-header">
        <div className="ti-col-title">
          <span className={`ti-dot ${col.dot}`}></span>
          {col.key === 'active' ? <h3>In Progress (<code>/new</code> → <code>{state.config?.use_swarm !== false ? '/swarm + /full-flow_todo' : '/full-flow'}</code>)</h3> : <h3>{col.title}</h3>}
        </div>
        <span className="ti-col-count mono" id={`colCount${col.id}`} title={countTitle}>{countText}</span>
      </div>
      <div className={`ti-col-body${dragOver ? ' drag-over' : ''}`} id={`colBody${col.id}`} {...dropProps}>
        {!items.length ? (
          <div className="ti-empty-col">{meta.emptyText}</div>
        ) : (
          <>
            {items.map((iss) => <IssueCard key={iss.id} issue={iss} />)}
            {cs.hasMore && shown < total && (
              <div className="ti-col-show-more">
                <button type="button" className="ti-btn ti-btn-secondary ti-btn-sm ti-show-more-btn"
                  data-show-more-col={col.key} disabled={cs.loadingMore}
                  onClick={(e) => { e.stopPropagation(); actions.loadMoreColumn(col.key); }}>
                  {label}
                </button>
                <span className="ti-pagination-meta mono">Showing {shown} of {total}</span>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default function KanbanView({ hidden }) {
  return (
    <div className={`ti-kanban-grid${hidden ? ' hidden' : ''}`} id="kanbanView">
      {COLUMNS.map((c) => <Column key={c.key} col={c} />)}
    </div>
  );
}
