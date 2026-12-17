import React from 'react';
import { TopBar } from '@gravitron-ui';
import { useApp } from '../store/AppContext.jsx';
import { PLUGIN_SLUG } from '../lib/constants.js';

/** Hosts the shared GravitronUI TopBar React component and syncs daemon status from the store. */
export default function TopBarHost() {
  const { state, actions } = useApp();
  const lastEvt =
    (state.pluginStatus && state.pluginStatus.state && state.pluginStatus.state.last_event) ||
    'Ready';
  const stateName = state.pluginStatus ? String(lastEvt).slice(0, 48) : 'Initializing';

  return (
    <div id="topbarContainer">
      <TopBar
        pluginSlug={PLUGIN_SLUG}
        pluginName="Todo Issues"
        pluginSub="Issue Queue & /new → /full-flow Workflow Supervisor"
        isDaemonRunning={state.daemonRunning}
        daemonPid={state.daemonPid}
        stateName={stateName}
        webUrl={state.runtimeWebUrl}
        isSidecarPanel={state.isSidecarPanel}
        onToggleDaemon={(shouldRun) => actions.toggleDaemon(shouldRun)}
        onOpenConfig={() => actions.openConfig()}
      />
    </div>
  );
}
