import React, { useEffect, useRef } from 'react';
import { useApp } from '../store/AppContext.jsx';
import { API_BASE } from '../lib/constants.js';
import Modal from './Modal.jsx';

export default function DiagramModal() {
  const { state, actions, api } = useApp();
  const d = state.ui.diagram;
  const open = Boolean(d);
  const iframeRef = useRef(null);
  const closeRef = useRef(actions.closeDiagram);
  closeRef.current = actions.closeDiagram;

  const issue =
    (d?.issueId && state.selectedDetail?.issue?.id === d.issueId && state.selectedDetail.issue) || null;
  const issueId = d?.issueId || '';
  const title = d?.title ?? issue?.title ?? 'Issue Diagram';
  const url = d?.url || '';
  const type = (d?.type || d?.diagramType || issue?.diagram_type || 'archify').toUpperCase();

  // Load / reset iframe src and forward Escape key presses from the frame document.
  useEffect(() => {
    const iframe = iframeRef.current;
    if (!iframe) return undefined;
    iframe.src = open && url ? url : 'about:blank';
    let boundDoc = null;
    const onKey = (e) => {
      if (e.key === 'Escape' && !e.defaultPrevented) closeRef.current();
    };
    const attach = () => {
      try {
        const doc = iframe.contentDocument;
        if (!doc || doc === boundDoc) return;
        if (boundDoc) boundDoc.removeEventListener('keydown', onKey);
        boundDoc = doc;
        doc.addEventListener('keydown', onKey);
      } catch (_) {
        /* cross-origin or unavailable */
      }
    };
    iframe.addEventListener('load', attach);
    attach();
    return () => {
      iframe.removeEventListener('load', attach);
      try {
        boundDoc?.removeEventListener('keydown', onKey);
      } catch (_) {
        /* ignore */
      }
      iframe.src = 'about:blank';
    };
  }, [open, url]);

  const regenerate = async () => {
    actions.closeDiagram();
    if (!issueId) return;
    try {
      const payload = { force: true };
      const t = issue?.diagram_type;
      if (t) payload.diagram_type = t;
      if (issue?.model_tier) payload.model_tier = issue.model_tier;
      const res = await api(`${API_BASE}/issues/${encodeURIComponent(issueId)}/diagram/generate`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      actions.showToast(res.message || `Started Archify diagram for ${issueId}`);
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message || 'Failed to generate diagram', true);
    }
  };

  return (
    <Modal open={open} onClose={actions.closeDiagram} id="diagramModal">
      <div className="ti-modal-card ti-diagram-modal-card">
        <div className="ti-modal-header">
          <div className="ti-diagram-modal-title-wrap">
            <span className="ti-issue-id-badge mono" id="diagramModalIssueId">
              {issueId || 'ISS-000'}
            </span>
            <h3 id="diagramModalTitle">{title}</h3>
            <span className="ti-diagram-pill diag-ready" id="diagramModalType">
              {type}
            </span>
          </div>
          <div className="ti-diagram-modal-actions">
            <a
              className="ti-btn ti-btn-secondary ti-btn-xs"
              id="diagramModalOpenTab"
              href={url || '#'}
              target="_blank"
              rel="noopener noreferrer"
            >
              <span>↗ Open in New Tab</span>
            </a>
            <button
              type="button"
              className="ti-btn ti-btn-ghost ti-btn-xs"
              id="btnModalRegenerateDiagram"
              onClick={regenerate}
            >
              <span>↻ Regenerate</span>
            </button>
            <button
              type="button"
              className="ti-modal-close"
              id="btnCloseDiagramModal"
              aria-label="Close diagram modal"
              onClick={actions.closeDiagram}
            >
              &times;
            </button>
          </div>
        </div>
        <div className="ti-diagram-modal-body">
          <iframe
            id="diagramIframe"
            ref={iframeRef}
            className="ti-diagram-iframe"
            sandbox="allow-scripts allow-same-origin"
            title="Archify Issue Diagram"
          />
        </div>
      </div>
    </Modal>
  );
}
