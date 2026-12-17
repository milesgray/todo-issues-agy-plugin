import React, { useCallback, useEffect, useRef, useState } from 'react';
import { LiveTranscript } from '@gravitron-ui';
import { useApp } from '../store/AppContext.jsx';
import { EventsList, RunsList } from './dock/DockTimeline.jsx';
import { KnownModelIds } from './forms/FormField.jsx';

const DEFAULT_EXPANDED = 360;
const COLLAPSED_HEIGHT = 48;

function syncDockVar(h) {
  document.documentElement.style.setProperty('--ti-dock-height', `${h}px`);
}

function Transcript({ records }) {
  return (
    <div id="chatStreamContainer">
      <LiveTranscript records={records} openFileEndpoint="/api/open-file" />
    </div>
  );
}

const EMPTY = [];

export default function Dock() {
  const { state } = useApp();
  const [collapsed, setCollapsed] = useState(true);
  const [tab, setTab] = useState('transcript');
  const [height, setHeight] = useState(DEFAULT_EXPANDED);
  const [resizing, setResizing] = useState(false);
  const lastExpanded = useRef(DEFAULT_EXPANDED);
  const dockRef = useRef(null);

  const detail = state.selectedDetail;
  const iss = detail?.issue || null;
  const events = detail?.events || EMPTY;
  const runs = detail?.runs || EMPTY;
  const records = (iss && state.selectedTranscript?.records) || EMPTY;

  // Keep the layout CSS variable in sync with dock state.
  useEffect(() => {
    syncDockVar(collapsed ? COLLAPSED_HEIGHT : height);
  }, [collapsed, height]);

  const expandTo = useCallback((h) => {
    lastExpanded.current = h;
    setHeight(h);
    setCollapsed(false);
  }, []);

  const onToggle = () => {
    if (collapsed) expandTo(lastExpanded.current);
    else setCollapsed(true);
  };

  const onMaximize = () => {
    const targetTall = Math.round(window.innerHeight * 0.72);
    const el = dockRef.current;
    if (!collapsed && el && el.offsetHeight >= targetTall - 40) expandTo(DEFAULT_EXPANDED);
    else expandTo(targetTall);
  };

  const onResizeStart = (e) => {
    e.preventDefault();
    if (collapsed) expandTo(lastExpanded.current);
    setResizing(true);
    const onMove = (m) => {
      const h = Math.round(
        Math.max(140, Math.min(window.innerHeight * 0.85, window.innerHeight - m.clientY))
      );
      lastExpanded.current = h;
      setHeight(h);
    };
    const onUp = () => {
      setResizing(false);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const selectTab = (t) => {
    setTab(t);
    if (collapsed) expandTo(lastExpanded.current);
  };

  const tabBtn = (t, children) => (
    <button
      type="button"
      className={`ti-tab-btn${tab === t ? ' active' : ''}`}
      data-tab={t}
      onClick={() => selectTab(t)}
    >
      {children}
    </button>
  );

  const cls = `ti-bottom-dock${collapsed ? ' collapsed' : ''}${resizing ? ' resizing' : ''}`;

  return (
    <>
      <KnownModelIds />
      <section
        className={cls}
        id="telemetryStream"
        aria-label="Live Transcript and Audit Dock"
        ref={dockRef}
        style={collapsed ? undefined : { height: `${height}px` }}
      >
        <div
          className="ti-dock-resize-handle"
          id="dockResizeHandle"
          title="Drag up or down to resize panel"
          onMouseDown={onResizeStart}
        >
          <span className="ti-dock-grip" />
        </div>
        <div className="ti-dock-bar">
          <div className="ti-dock-left">
            <span className="ti-dock-issue-pill mono" id="dockIssueLabel">
              {iss ? `${iss.id} · ${iss.title}` : 'No issue selected'}
            </span>
            <div className="ti-dock-tabs">
              {tabBtn('transcript', 'Live Transcript')}
              {tabBtn(
                'events',
                <>
                  Audit Timeline (<span id="eventCountSpan">{events.length}</span>)
                </>
              )}
              {tabBtn(
                'runs',
                <>
                  Runs (<span id="runCountSpan">{runs.length}</span>)
                </>
              )}
            </div>
          </div>
          <div className="ti-dock-controls">
            <button
              type="button"
              className="ti-btn ti-btn-ghost ti-btn-xs"
              id="btnDockToggle"
              title="Expand or collapse bottom dock"
              onClick={onToggle}
            >
              <span id="dockToggleLabel">{collapsed ? '▲ Expand' : '▼ Collapse'}</span>
            </button>
            <button
              type="button"
              className="ti-btn ti-btn-ghost ti-btn-xs"
              id="btnDockMaximize"
              title="Expand to tall view"
              onClick={onMaximize}
            >
              <span>⤢ Tall</span>
            </button>
          </div>
        </div>

        <div className="ti-dock-body" id="dockBody">
          <div className={`ti-tab-panel${tab === 'transcript' ? '' : ' hidden'}`} id="tabPanelTranscript">
            <Transcript records={records} />
          </div>
          <div className={`ti-tab-panel${tab === 'events' ? '' : ' hidden'}`} id="tabPanelEvents">
            <div className="ti-timeline-list" id="eventsTimelineList">
              <EventsList events={events} />
            </div>
          </div>
          <div className={`ti-tab-panel${tab === 'runs' ? '' : ' hidden'}`} id="tabPanelRuns">
            <div className="ti-runs-list" id="runsHistoryList">
              <RunsList runs={runs} />
            </div>
          </div>
        </div>
      </section>
    </>
  );
}
