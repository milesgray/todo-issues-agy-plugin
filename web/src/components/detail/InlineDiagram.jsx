import React, { useEffect, useRef } from 'react';
import { API_BASE } from '../../lib/constants.js';

/**
 * Inline embedded Archify diagram preview (#drawerInlineDiagramBox).
 * Only rendered content when the diagram is ready. Collapse state is owned by the parent.
 */
export default function InlineDiagram({ issue, collapsed, onToggle, onExpand }) {
  const iframeRef = useRef(null);
  const lastUrlRef = useRef('');
  const isReady = (issue.diagram_status || 'none') === 'ready';
  const diagramUrl = `${API_BASE}/issues/${encodeURIComponent(issue.id)}/diagram`;
  const cacheKey = `${diagramUrl}?v=${encodeURIComponent(issue.diagram_updated_at || issue.updated_at || '')}`;

  useEffect(() => {
    const frame = iframeRef.current;
    if (!frame) return;
    if (isReady) {
      if (!collapsed && lastUrlRef.current !== cacheKey) {
        lastUrlRef.current = cacheKey;
        frame.src = cacheKey;
      }
    } else if (lastUrlRef.current) {
      frame.src = 'about:blank';
      lastUrlRef.current = '';
    }
  }, [isReady, collapsed, cacheKey]);

  // Forward Escape pressed inside the iframe to the document-level handler.
  const attachEscapeForwarding = () => {
    try {
      const doc = iframeRef.current && iframeRef.current.contentDocument;
      if (!doc || doc.__tiEscBound) return;
      doc.__tiEscBound = true;
      doc.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !e.defaultPrevented) {
          document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        }
      });
    } catch (_) {
      /* cross-origin or unavailable */
    }
  };

  return (
    <div className={`ti-inline-diagram-box${isReady ? '' : ' hidden'}`} id="drawerInlineDiagramBox">
      <div className="ti-inline-diagram-head">
        <div className="ti-inline-diagram-title">
          <span className="ti-meta-label">RELATED ISSUE DIAGRAM</span>
          <span className="ti-inline-diagram-path mono" id="drawerInlineDiagramPath">
            {isReady
              ? `sidecar/diagrams/${issue.id}/diagram.html${issue.diagram_type ? ` (${issue.diagram_type})` : ''}`
              : 'sidecar/diagrams/'}
          </span>
        </div>
        <div className="ti-inline-diagram-links">
          <button
            type="button"
            className="ti-btn ti-btn-ghost ti-btn-xs"
            id="btnToggleInlineDiagram"
            title="Show or collapse inline diagram preview"
            onClick={onToggle}
          >
            <span id="inlineDiagramToggleText">{collapsed ? '▶ Show Preview' : '▼ Hide Preview'}</span>
          </button>
          <button
            type="button"
            className="ti-btn ti-btn-secondary ti-btn-xs"
            id="btnExpandInlineDiagram"
            title="Expand diagram in full modal"
            onClick={onExpand}
          >
            <span>⤢ Expand</span>
          </button>
          <a
            className="ti-btn ti-btn-primary ti-btn-xs"
            id="linkInlineDiagramFull"
            href={isReady ? diagramUrl : '#'}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => {
              if (!isReady) e.preventDefault();
            }}
          >
            <span>↗ Open Full Diagram</span>
          </a>
        </div>
      </div>
      <div
        className={`ti-inline-diagram-frame-wrap${isReady && !collapsed ? '' : ' hidden'}`}
        id="drawerInlineDiagramFrameWrap"
      >
        <iframe
          ref={iframeRef}
          id="drawerInlineDiagramIframe"
          className="ti-inline-diagram-iframe"
          sandbox="allow-scripts allow-same-origin"
          title="Inline Issue Archify Diagram"
          onLoad={attachEscapeForwarding}
        />
      </div>
    </div>
  );
}
