import React from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { API_BASE } from '../../lib/constants.js';

function SwitchBox({ boxId, label, sub, subId, btnId, textId, on, onToggle }) {
  return (
    <div className="ti-autoqueue-box" id={boxId}>
      <div className="ti-autoqueue-info">
        <span className="ti-meta-label">{label}</span>
        <span className="ti-autoqueue-sub" id={subId}>{sub}</span>
      </div>
      <button type="button" className={`ti-switch-btn${on ? ' active' : ''}`} id={btnId} aria-pressed={String(on)} onClick={onToggle}>
        <span className="ti-switch-dot"></span>
        <span id={textId}>{on ? 'ON' : 'OFF'}</span>
      </button>
    </div>
  );
}

export default function HeaderToggles() {
  const { state, actions, api } = useApp();
  const cfg = state.config;
  const autoOn = Boolean(cfg && cfg.auto_queue_enabled);
  const autonOn = Boolean(cfg && cfg.autonomous_mode_enabled);
  const maxConc = (cfg && cfg.max_concurrent_per_project) || 3;
  const useWt = !cfg || cfg.use_worktrees !== false;

  let autonSub = 'Features first → Code Improve when stable';
  const ps = state.pluginStatus && state.pluginStatus.state;
  if (ps && autonOn) {
    const phase = ps.autonomous_phase || 'idle';
    const dec = ps.last_decision;
    autonSub = `Mode: ${phase}${dec && dec.selected_issue_id ? ` · ${dec.selected_issue_id}` : ''}`;
  }

  const toggleAutonomous = async () => {
    const nextVal = !autonOn;
    try {
      await api(`${API_BASE}/config`, { method: 'PATCH', body: JSON.stringify({ autonomous_mode_enabled: nextVal }) });
      actions.showToast(`Autonomous Spec Loop ${nextVal ? 'ENABLED' : 'DISABLED'}`);
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    }
  };

  return (
    <>
      <SwitchBox
        boxId="autoQueueControl"
        label="CONCURRENT WORKTREE QUEUE"
        subId="autoQueueSubtext"
        sub={`${maxConc} concurrent / project · ${useWt ? 'isolated worktrees' : 'shared workspace'}`}
        btnId="btnToggleAutoQueue"
        textId="autoQueueStateText"
        on={autoOn}
        onToggle={() => actions.toggleAutoQueue()}
      />
      <SwitchBox
        boxId="autonomousModeControl"
        label="AUTONOMOUS SPEC LOOP"
        subId="autonomousPhaseSubtext"
        sub={autonSub}
        btnId="btnToggleAutonomous"
        textId="autonomousStateText"
        on={autonOn}
        onToggle={toggleAutonomous}
      />
    </>
  );
}
