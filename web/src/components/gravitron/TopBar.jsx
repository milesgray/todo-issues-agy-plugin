import React from 'react';

function DefaultIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
      <polygon points="12 2 2 7 12 12 22 7 12 2" />
      <polyline points="2 17 12 22 22 17" />
      <polyline points="2 12 12 17 22 12" />
    </svg>
  );
}

export default function TopBar({
  pluginSlug = 'plugin',
  pluginName = 'Antigravity Plugin',
  pluginSub = 'Bespoke Control Plane',
  pluginIcon = null,
  isDaemonRunning = false,
  daemonPid = null,
  stateName = 'Active',
  webUrl = '',
  isSidecarPanel = false,
  onToggleDaemon = null,
  onOpenConfig = null,
}) {
  const statusText = isDaemonRunning
    ? `Daemon Running${daemonPid ? ` (${daemonPid})` : ''}`
    : 'Daemon Stopped';

  return (
    <header className="gravitron-topbar" data-plugin-slug={pluginSlug}>
      <div className="gravitron-topbar-left">
        {isSidecarPanel && webUrl ? (
          <a
            href={webUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="gravitron-hub-back-btn"
            title="Open full-screen Todo Issues Web App in browser"
          >
            <span>↗ Web App</span>
          </a>
        ) : null}
        <div className="gravitron-brand">
          <div className="gravitron-brand-icon">
            {pluginIcon ? (
              typeof pluginIcon === 'string' ? (
                <span dangerouslySetInnerHTML={{ __html: pluginIcon }} />
              ) : (
                pluginIcon
              )
            ) : (
              <DefaultIcon />
            )}
          </div>
          <div className="gravitron-brand-text">
            <div className="gravitron-brand-title">{pluginName}</div>
            <div className="gravitron-brand-sub">{pluginSub}</div>
          </div>
        </div>

        <div
          className={`gravitron-daemon-pill ${isDaemonRunning ? 'running' : ''}`}
          id="gvDaemonToggle"
          title="Click to toggle daemon start/stop"
          onClick={() => onToggleDaemon?.(!isDaemonRunning)}
        >
          <span className="gravitron-pulse-dot" />
          <span id="gvDaemonText">{statusText}</span>
        </div>
      </div>

      <div className="gravitron-topbar-right">
        <div className="gravitron-state-pill" id="gvStatePill">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
          <span id="gvStateText">{stateName}</span>
        </div>

        <button
          type="button"
          className="gravitron-btn"
          id="gvBtnConfig"
          title="Open plugin configuration modal"
          onClick={() => onOpenConfig?.()}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <circle cx="12" cy="12" r="3" />
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
          </svg>
          <span>Config</span>
        </button>
      </div>
    </header>
  );
}
