import React, { useEffect, useRef, useState } from 'react';
import Modal from './Modal.jsx';
import TokenBreakdown from './tokens/TokenBreakdown.jsx';
import SteeringCard from './detail/SteeringCard.jsx';
import InlineDiagram from './detail/InlineDiagram.jsx';
import RecentTranscript from './detail/RecentTranscript.jsx';
import { useApp } from '../store/AppContext.jsx';
import { API_BASE } from '../lib/constants.js';
import { formatPrLabel, getSafePrUrl, renderInlineMarkdown, renderMarkdown } from '../lib/format.js';

/**
 * Issue detail / steering modal (#issueDetailModal).
 *
 * Diagram hand-off contract (for DiagramModal):
 *   actions.openDiagram({ issueId, url, title, type })
 *     issueId: string  – issue id (e.g. "TI-12")
 *     url:     string  – `${API_BASE}/issues/<id>/diagram?t=<Date.now()>` (cache-busted iframe src / open-in-tab href)
 *     title:   string  – issue title
 *     type:    string  – diagram type, upper-cased ("ARCHITECTURE" …) or "ARCHIFY"
 *   Regenerate from the diagram modal = POST `${API_BASE}/issues/<id>/diagram/generate`
 *   body {force:true[,diagram_type][,model_tier]} then refreshAll(); legacy closed the modal first.
 * Stored in state.ui.diagram.
 */
export default function IssueDetailModal() {
  const { state, actions, api } = useApp();
  const [inlineCollapsed, setInlineCollapsed] = useState(false);
  const bodyRef = useRef(null);
  const issue = state.selectedDetail ? state.selectedDetail.issue : null;

  useEffect(() => {
    if (state.ui.detailOpen && bodyRef.current) {
      bodyRef.current.scrollTop = 0;
    }
  }, [state.ui.detailOpen, issue?.id]);

  const openDiagram = () => {
    if (!issue || issue.diagram_status !== 'ready') return;
    actions.openDiagram({
      issueId: issue.id,
      url: `${API_BASE}/issues/${encodeURIComponent(issue.id)}/diagram?t=${Date.now()}`,
      title: issue.title,
      type: (issue.diagram_type || 'archify').toUpperCase(),
    });
  };

  const onDelete = async () => {
    if (!issue) return;
    const targetId = issue.id;
    try {
      await api(`${API_BASE}/issues/${encodeURIComponent(targetId)}`, { method: 'DELETE' });
      actions.showToast(`Deleted ${targetId}`);
      await actions.selectIssue(null);
      actions.closeDetail();
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    }
  };

  const criteria = (issue && issue.acceptance_criteria) || [];
  const prUrl = issue && issue.status === 'done' ? getSafePrUrl(issue) : null;
  const prLabel = prUrl ? formatPrLabel(issue) : '';

  return (
    <Modal
      open={state.ui.detailOpen}
      onClose={actions.closeDetail}
      id="issueDetailModal"
      role="dialog"
      ariaLabelledby="drawerIssueTitle"
    >
      <div className="ti-modal-card ti-detail-modal-card" id="issueDetailDrawer">
        <div className="ti-drawer-header">
          <div className="ti-drawer-id-row">
            <span className="ti-issue-id-badge mono" id="drawerIssueId">
              {issue ? issue.id : 'No Issue Selected'}
            </span>
            <span className={`ti-status-pill${issue ? ` status-${issue.status}` : ''}`} id="drawerStatusPill">
              {issue ? issue.status.toUpperCase() : 'IDLE'}
            </span>
            <span className={`ti-priority-pill${issue ? ` prio-${issue.priority}` : ''}`} id="drawerPriorityPill">
              {issue ? issue.priority.toUpperCase() : '--'}
            </span>
            {prUrl && (
              <a
                className="ti-btn ti-btn-ghost ti-btn-xs ti-pr-link mono"
                id="drawerPrLink"
                href={prUrl}
                target="_blank"
                rel="noopener noreferrer"
                title={`Open ${prLabel}: ${prUrl}`}
              >
                ↗ {prLabel}
              </a>
            )}
          </div>
          <div className="ti-drawer-header-actions">
            <button
              type="button"
              className="ti-btn ti-btn-ghost ti-btn-xs"
              id="btnEditSelectedIssue"
              disabled={!issue}
              onClick={() => issue && actions.openIssueForm('edit', issue)}
            >
              Edit
            </button>
            <button
              type="button"
              className="ti-btn ti-btn-danger-outline ti-btn-xs"
              id="btnDeleteSelectedIssue"
              disabled={!issue}
              onClick={onDelete}
            >
              Delete
            </button>
            <button
              type="button"
              className="ti-modal-close"
              id="btnCloseDetailModal"
              aria-label="Close issue details"
              onClick={actions.closeDetail}
            >
              &times;
            </button>
          </div>
        </div>

        <div className="ti-drawer-body ti-detail-modal-body" ref={bodyRef}>
          <h2 className="ti-drawer-title" id="drawerIssueTitle">
            {issue ? issue.title : 'Select or create an issue to inspect workflow execution'}
          </h2>

          <div className={`ti-error-callout${issue && issue.last_error ? '' : ' hidden'}`} id="drawerErrorBox">
            {issue && issue.last_error ? issue.last_error : ''}
          </div>

          <SteeringCard issue={issue} onExpandDiagram={openDiagram} />

          {issue ? (
            <RecentTranscript
              issue={issue}
              records={state.selectedTranscript?.records || []}
            />
          ) : null}

          {issue ? <TokenBreakdown issue={issue} /> : null}

          {issue ? (
            <InlineDiagram
              issue={issue}
              collapsed={inlineCollapsed}
              onToggle={() => setInlineCollapsed((c) => !c)}
              onExpand={openDiagram}
            />
          ) : null}

          {issue ? (
            <div
              className="ti-drawer-desc ti-markdown"
              id="drawerIssueDesc"
              dangerouslySetInnerHTML={{
                __html: renderMarkdown(issue.description || 'No additional description provided.'),
              }}
            />
          ) : (
            <div className="ti-drawer-desc ti-markdown" id="drawerIssueDesc">
              Click any card on the board to configure model tier, stop phase, steer an active conversation, or
              stream live AgentAPI telemetry.
            </div>
          )}

          <div className={`ti-criteria-box${criteria.length ? '' : ' hidden'}`} id="drawerCriteriaBox">
            <div className="ti-meta-label">ACCEPTANCE CRITERIA</div>
            <ul className="ti-criteria-list" id="drawerCriteriaList">
              {criteria.map((c, i) => (
                <li key={i} dangerouslySetInnerHTML={{ __html: renderInlineMarkdown(c) }} />
              ))}
            </ul>
          </div>
        </div>
      </div>
    </Modal>
  );
}
