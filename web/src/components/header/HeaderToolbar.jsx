import React, { useState } from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { API_BASE } from '../../lib/constants.js';
import { formatAnalyzerSummary, getActiveAnalyzers } from '../../lib/format.js';

export default function HeaderToolbar() {
  const { state, actions, api } = useApp();
  const [pendingKey, setPendingKey] = useState(null);

  const run = (key, path, bodyFn, fallbackMsg) => async () => {
    if (pendingKey === key) return;
    setPendingKey(key);
    try {
      const res = await api(`${API_BASE}${path}`, { method: 'POST', body: JSON.stringify(bodyFn()) });
      actions.showToast((res && res.message) || (typeof fallbackMsg === 'function' ? fallbackMsg(res) : fallbackMsg));
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    } finally {
      setPendingKey((cur) => (cur === key ? null : cur));
    }
  };
  const proj = () => state.activeProject || undefined;

  const decideNext = run('decideNext', '/autonomous/cycle', () => ({ project_path: proj() }), (r) => `Autonomous cycle: ${r && r.mode}`);
  const syncSpec = run('syncSpec', '/hooks/spec-changed', () => ({ project_path: proj(), force: true }), 'Spec sync triggered');
  const postPR = run('postPR', '/hooks/pr-completed', () => ({ project_path: proj(), force: true }), 'Triggered post-PR analyzers');
  const tick = run('tick', '/action', () => ({ action: 'tick', payload: {} }), 'Synchronized active runs');

  const activeAnalyzers = getActiveAnalyzers(state);
  const postPrAnalyzers = activeAnalyzers.filter(
    (a) => !a.trigger_source || ['post_pr', 'manual_pr_scan', 'autonomous_scan'].includes(a.trigger_source)
  );
  const specAnalyzers = activeAnalyzers.filter(
    (a) => a.trigger_source === 'spec_change' || a.trigger_source === 'manual_spec_sync'
  );
  const postPrActive = pendingKey === 'postPR' || postPrAnalyzers.length > 0;
  const specActive = pendingKey === 'syncSpec' || specAnalyzers.length > 0;

  const postPrTitle = postPrAnalyzers.length > 0
    ? `Running: ${postPrAnalyzers.map(formatAnalyzerSummary).join(', ')}`
    : 'Run code-improve-issues & next-steps-cartographer-todo on latest merged PR';
  const specTitle = specAnalyzers.length > 0
    ? `Running: ${specAnalyzers.map(formatAnalyzerSummary).join(', ')}`
    : 'Scan spec documents (docs/, CONTEXT.md) and generate new feature issues';

  return (
    <div className="ti-toolbar-right">
      <div className="ti-search-wrap">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="11" cy="11" r="8"></circle>
          <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
        </svg>
        <input
          type="text"
          id="searchInput"
          className="ti-input-search"
          placeholder="Filter issues by ID, title, label..."
          value={state.searchQuery}
          onChange={(e) => actions.setSearchQuery(e.target.value)}
        />
      </div>

      <select
        id="priorityFilter"
        className="ti-select ti-select-sm"
        title="Filter by priority"
        value={state.priorityFilter}
        onChange={(e) => actions.setPriorityFilter(e.target.value)}
      >
        <option value="">All Priorities</option>
        <option value="critical">Critical</option>
        <option value="high">High</option>
        <option value="medium">Medium</option>
        <option value="low">Low</option>
      </select>

      <select
        id="pageSizeSelect"
        className="ti-select ti-select-sm"
        title="Issues loaded per column (Kanban) or per page (List)"
        value={String(state.pageSize)}
        onChange={(e) => actions.setPageSize(parseInt(e.target.value, 10))}
      >
        <option value="10">10 / page</option>
        <option value="20">20 / page</option>
        <option value="50">50 / page</option>
        <option value="100">100 / page</option>
      </select>

      <div className="ti-view-segmented" role="tablist" aria-label="View mode">
        <button type="button" className={`ti-seg-btn${state.viewMode === 'kanban' ? ' active' : ''}`} data-view="kanban" id="btnViewKanban" onClick={() => actions.setViewMode('kanban')}>Kanban</button>
        <button type="button" className={`ti-seg-btn${state.viewMode === 'list' ? ' active' : ''}`} data-view="list" id="btnViewList" onClick={() => actions.setViewMode('list')}>List</button>
      </div>

      <button
        type="button"
        className={`ti-btn ti-btn-secondary ti-btn-sm${pendingKey === 'decideNext' ? ' ti-btn-running' : ''}`}
        id="btnDecideNext"
        onClick={decideNext}
        disabled={pendingKey === 'decideNext'}
        title="Run autonomous issue-selector cycle (spec sync -> feature work -> code improve)"
      >
        {pendingKey === 'decideNext' && <span className="ti-btn-spinner" aria-hidden="true" />}
        <span>🤖 Decide Next</span>
      </button>
      <button
        type="button"
        className={`ti-btn ti-btn-secondary ti-btn-sm${specActive ? ' ti-btn-running' : ''}`}
        id="btnSyncSpec"
        onClick={syncSpec}
        disabled={pendingKey === 'syncSpec'}
        title={specTitle}
      >
        {pendingKey === 'syncSpec'
          ? <span className="ti-btn-spinner" aria-hidden="true" />
          : specAnalyzers.length > 0 && <span className="ti-live-dot" aria-hidden="true" />}
        <span>{pendingKey === 'syncSpec' ? 'Syncing…' : '📄 Sync Spec'}</span>
      </button>
      <button
        type="button"
        className={`ti-btn ti-btn-secondary ti-btn-sm${postPrActive ? ' ti-btn-running' : ''}`}
        id="btnRunPostPR"
        onClick={postPR}
        disabled={pendingKey === 'postPR'}
        title={postPrTitle}
      >
        {pendingKey === 'postPR'
          ? <span className="ti-btn-spinner" aria-hidden="true" />
          : postPrAnalyzers.length > 0 && <span className="ti-live-dot" aria-hidden="true" />}
        <span>{pendingKey === 'postPR' ? 'Scanning…' : postPrAnalyzers.length > 0 ? '⚡ Scanning…' : '⚡ Post-PR Scan'}</span>
      </button>
      <button
        type="button"
        className={`ti-btn ti-btn-secondary ti-btn-sm${pendingKey === 'tick' ? ' ti-btn-running' : ''}`}
        id="btnTickNow"
        onClick={tick}
        disabled={pendingKey === 'tick'}
        title="Check active conversation transcripts now"
      >
        {pendingKey === 'tick' && <span className="ti-btn-spinner" aria-hidden="true" />}
        <span>↻ Sync Runs</span>
      </button>
      <button type="button" className="ti-btn ti-btn-primary" id="btnNewIssue" onClick={() => actions.openIssueForm('create')}>
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4">
          <line x1="12" y1="5" x2="12" y2="19"></line>
          <line x1="5" y1="12" x2="19" y2="12"></line>
        </svg>
        <span>New Issue</span>
      </button>
    </div>
  );
}
