import React, { useEffect, useState } from 'react';
import { useApp } from '../../store/AppContext.jsx';
import { API_BASE, TOKEN_BUDGET_OPTIONS } from '../../lib/constants.js';
import useDraft from './useDraft.js';

const DIAGRAM_LABELS = (iss) => ({
  none: 'NOT GENERATED',
  pending: 'QUEUED…',
  generating: 'GENERATING…',
  ready: iss.diagram_type ? `READY · ${iss.diagram_type.toUpperCase()}` : 'READY',
  failed: 'FAILED',
});

/**
 * Workflow steering deck (#actionDrawer): model/stop phase/status/priority/auto-queue,
 * start/ready/retry/cancel buttons, archify diagram card, live steering input.
 * `issue` may be null (empty drawer: everything disabled).
 */
export default function SteeringCard({ issue, onExpandDiagram }) {
  const { state, actions, api } = useApp();
  const { showToast, refreshAll, refreshIssues, quickCardAction } = actions;
  const swarmOn = !state.config || state.config.use_swarm !== false;
  const id = issue ? issue.id : null;
  const isRunning = Boolean(issue) && (issue.status === 'planning' || issue.status === 'implementing');
  const isDone = Boolean(issue) && issue.status === 'done';

  const [model, setModel] = useDraft(issue ? issue.model_tier : '', id);
  const [stopPhase, setStopPhase] = useDraft(issue ? issue.stop_phase : 'full', id);
  const [status, setStatus] = useDraft(issue ? issue.status : 'backlog', id);
  const [priority, setPriority] = useDraft(issue ? issue.priority : 'medium', id);
  const [tokenBudget, setTokenBudget] = useDraft(
    issue && issue.token_budget != null ? String(issue.token_budget) : '',
    id
  );
  const [autoQueue, setAutoQueue] = useDraft(issue ? Boolean(issue.auto_queue_eligible) : false, id);
  const [diagType, setDiagType] = useState('');
  const [steerMsg, setSteerMsg] = useState('');

  // Legacy: adopt the issue's diagram type only when the select is still empty.
  useEffect(() => {
    if (issue && issue.diagram_type) setDiagType((cur) => cur || issue.diagram_type);
  }, [issue && issue.diagram_type]); // eslint-disable-line react-hooks/exhaustive-deps

  const issueUrl = (suffix = '') => `${API_BASE}/issues/${encodeURIComponent(id)}${suffix}`;

  const patchField = async (body, message, revert) => {
    if (!id) return;
    try {
      await api(issueUrl(), { method: 'PATCH', body: JSON.stringify(body) });
      showToast(message);
      await refreshIssues();
    } catch (err) {
      if (revert) revert();
      showToast(err.message, true);
    }
  };

  const commitModel = () => {
    if (!issue || model === issue.model_tier) return;
    patchField({ model_tier: model }, `Updated model tier to ${model}`, () => setModel(issue.model_tier));
  };

  const onStart = async () => {
    if (!id) return;
    try {
      const res = await api(issueUrl('/start'), {
        method: 'POST',
        body: JSON.stringify({ model_tier: model, stop_phase: stopPhase }),
      });
      showToast(res.message);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
      await refreshAll();
    }
  };

  const onResume = async () => {
    if (!id) return;
    try {
      const res = await api(issueUrl('/resume'), {
        method: 'POST',
        body: JSON.stringify({}),
      });
      showToast(res.message || `Resumed ${id}`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
      await refreshAll();
    }
  };

  const onReady = async () => {
    if (!id) return;
    try {
      await api(issueUrl(), { method: 'PATCH', body: JSON.stringify({ status: 'ready' }) });
      showToast(`Moved ${id} to Ready`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  };

  const onGenerateDiagram = async () => {
    if (!id) return;
    try {
      const payload = { force: true };
      if (diagType) payload.diagram_type = diagType;
      if (model) payload.model_tier = model;
      const res = await api(issueUrl('/diagram/generate'), {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      showToast(res.message || `Started Archify diagram for ${id}`);
      await refreshAll();
    } catch (err) {
      showToast(err.message || 'Failed to generate diagram', true);
    }
  };

  const hasCid = Boolean(issue && issue.conversation_id);
  const wtName = issue && issue.worktree_path ? issue.worktree_path.split('/').filter(Boolean).slice(-1)[0] : '';
  const cidBadge = hasCid
    ? `conv: ${issue.conversation_id.slice(0, 12)}…${wtName ? ` · wt:${wtName}` : ''}`
    : wtName
      ? `wt: ${wtName}`
      : 'No conversation';

  const sendSteering = async () => {
    if (!id) return;
    const msg = (steerMsg || '').trim();
    if (!msg) return;
    try {
      const res = await api(issueUrl('/steer'), { method: 'POST', body: JSON.stringify({ message: msg }) });
      setSteerMsg('');
      showToast(res.message || 'Steering message delivered');
      await actions.loadIssueDetail(id);
    } catch (err) {
      showToast(err.message, true);
    }
  };

  const dStatus = (issue && issue.diagram_status) || 'none';
  const isReady = dStatus === 'ready';
  const isBusy = dStatus === 'generating' || dStatus === 'pending';
  const diagramUrl = id ? issueUrl('/diagram') : '#';
  const noIssue = !issue;

  return (
    <div className="ti-steering-card" id="actionDrawer">
      <div className="ti-steering-section-head">
        <span className="ti-meta-label">WORKFLOW EXECUTION &amp; HOW ISSUE IS WORKED</span>
        <label
          className="ti-autoqueue-inline-toggle"
          title="Allow Auto-Queue to pick up this issue automatically when status is Ready"
        >
          <input
            type="checkbox"
            id="drawerAutoQueueCheck"
            disabled={noIssue || isRunning}
            checked={autoQueue}
            onChange={(e) => {
              const eligible = Boolean(e.target.checked);
              setAutoQueue(eligible);
              patchField(
                { auto_queue_eligible: eligible },
                `Auto-Queue eligibility ${eligible ? 'enabled' : 'disabled'} for ${id}`,
                () => setAutoQueue(!eligible)
              );
            }}
          />
          <span>Auto-Queue Eligible</span>
        </label>
      </div>

      <div className="ti-steering-top">
        <div className="ti-field-col">
          <label className="ti-meta-label" htmlFor="drawerModelSelect">MODEL ID</label>
          <input
            type="text"
            id="drawerModelSelect"
            className="ti-input ti-select-sm mono"
            list="knownModelIds"
            placeholder="e.g. gemini-3.8-flash-high"
            disabled={noIssue || isRunning}
            value={model}
            onChange={(e) => setModel(e.target.value)}
            onBlur={commitModel}
            onKeyDown={(e) => {
              if (e.key === 'Enter') commitModel();
            }}
          />
        </div>
        <div className="ti-field-col">
          <label className="ti-meta-label" htmlFor="drawerStopPhaseSelect">STOP PHASE</label>
          <select
            id="drawerStopPhaseSelect"
            className="ti-select ti-select-sm"
            disabled={noIssue || isRunning}
            value={stopPhase}
            onChange={(e) => {
              const prev = stopPhase;
              setStopPhase(e.target.value);
              patchField(
                { stop_phase: e.target.value },
                `Updated /full-flow stop phase to ${e.target.value}`,
                () => setStopPhase(prev)
              );
            }}
          >
            <option value="full">Full (1→2→3)</option>
            <option value="quick">Quick (Proceed→Save→Merge)</option>
            <option value="2">Phase 2 (Dev)</option>
            <option value="1">Phase 1 (Plan)</option>
          </select>
        </div>
        <div className="ti-field-col">
          <label className="ti-meta-label" htmlFor="drawerStatusSelect">STATUS</label>
          <select
            id="drawerStatusSelect"
            className="ti-select ti-select-sm"
            disabled={noIssue || isRunning}
            value={status}
            onChange={(e) => {
              const prev = status;
              setStatus(e.target.value);
              patchField({ status: e.target.value }, `Moved ${id} to ${e.target.value}`, () => setStatus(prev));
            }}
          >
            <option value="backlog">Backlog</option>
            <option value="ready">Ready</option>
            <option value="planning" disabled>Planning (/new)</option>
            <option value="implementing" disabled>Implementing</option>
            <option value="done">Done</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>
        <div className="ti-field-col">
          <label className="ti-meta-label" htmlFor="drawerPrioritySelect">PRIORITY</label>
          <select
            id="drawerPrioritySelect"
            className="ti-select ti-select-sm"
            disabled={noIssue || isRunning}
            value={priority}
            onChange={(e) => {
              const prev = priority;
              setPriority(e.target.value);
              patchField({ priority: e.target.value }, `Updated priority to ${e.target.value}`, () =>
                setPriority(prev)
              );
            }}
          >
            <option value="critical">Critical</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </div>
        <div className="ti-field-col">
          <label className="ti-meta-label" htmlFor="drawerTokenBudgetSelect">TOKEN BUDGET</label>
          <select
            id="drawerTokenBudgetSelect"
            className="ti-select ti-select-sm"
            disabled={noIssue}
            value={tokenBudget}
            onChange={(e) => {
              const prev = tokenBudget;
              const raw = e.target.value;
              const nextTokens = raw ? Number(raw) : null;
              const optLabel = TOKEN_BUDGET_OPTIONS.find((o) => o.value === raw)?.label || 'Unlimited';
              setTokenBudget(raw);
              patchField(
                { token_budget: nextTokens },
                `Updated token budget to ${optLabel}`,
                () => setTokenBudget(prev)
              );
            }}
          >
            {tokenBudget && !TOKEN_BUDGET_OPTIONS.some((o) => o.value === tokenBudget) && (
              <option value={tokenBudget}>{`${(Number(tokenBudget) / 1_000_000).toFixed(2)}M tokens`}</option>
            )}
            {TOKEN_BUDGET_OPTIONS.map((opt) => (
              <option key={opt.value || 'unlimited'} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="ti-action-btn-row">
        {hasCid && !isRunning && !isDone && (
          <button
            type="button"
            className="ti-btn ti-btn-primary ti-btn-sm"
            id="btnDrawerResume"
            title="Resume this issue in its existing conversation from where it stopped"
            onClick={onResume}
          >
            <span>▶ Resume</span>
          </button>
        )}
        <button
          type="button"
          className={`ti-btn ${hasCid && !isRunning && !isDone ? 'ti-btn-secondary' : 'ti-btn-primary'} ti-btn-sm`}
          id="btnDrawerStart"
          disabled={noIssue || isRunning || isDone}
          title={
            swarmOn
              ? 'Start Stage 0 (validity) → Stage 1 (/new) → Stage 2 (/swarm + /full-flow_todo)'
              : 'Start Stage 0 (validity) → Stage 1 (/new) → Stage 2 (/full-flow)'
          }
          onClick={onStart}
        >
          <span>{swarmOn ? '▶ Start /new → /swarm + /full-flow_todo' : '▶ Start /new → /full-flow'}</span>
        </button>
        <button
          type="button"
          className="ti-btn ti-btn-secondary ti-btn-sm"
          id="btnDrawerReady"
          disabled={noIssue || isRunning || (issue && issue.status === 'ready')}
          onClick={onReady}
        >
          <span>Move to Ready</span>
        </button>
        <button
          type="button"
          className="ti-btn ti-btn-secondary ti-btn-sm"
          id="btnDrawerRetry"
          disabled={noIssue || isRunning || isDone}
          onClick={() => id && quickCardAction('retry', id)}
        >
          <span>↻ Retry</span>
        </button>
        {hasCid && typeof window !== 'undefined' && window.sidecar?.ui?.toggleConversation && (
          <button
            type="button"
            className="ti-btn ti-btn-secondary ti-btn-sm"
            id="btnDrawerOpenChat"
            title="Open this issue's conversation in Antigravity"
            onClick={() => window.sidecar.ui.toggleConversation(issue.conversation_id)}
          >
            <span>💬 Open Chat</span>
          </button>
        )}
        <button
          type="button"
          className="ti-btn ti-btn-danger-outline ti-btn-sm"
          id="btnDrawerCancel"
          disabled={noIssue || !isRunning || isDone}
          onClick={() => id && quickCardAction('cancel', id)}
        >
          <span>■ Cancel Run</span>
        </button>
      </div>

      {/* Integrated On-Demand Archify Diagram Trigger & Viewer Strip */}
      <div className="ti-diagram-card" id="drawerDiagramCard">
        <div className="ti-diagram-card-head">
          <div className="ti-diagram-title-group">
            <span className="ti-meta-label">ARCHIFY EXPLAINER DIAGRAM</span>
            <span className="ti-diagram-mode-hint">On-Demand Only</span>
          </div>
          <span className={`ti-diagram-pill diag-${noIssue ? 'none' : dStatus}`} id="drawerDiagramBadge">
            {noIssue ? 'NOT GENERATED' : DIAGRAM_LABELS(issue)[dStatus] || dStatus.toUpperCase()}
          </span>
        </div>
        <div
          className={`ti-diagram-error${issue && issue.diagram_error ? '' : ' hidden'}`}
          id="drawerDiagramError"
        >
          {issue && issue.diagram_error ? issue.diagram_error : ''}
        </div>
        <div className="ti-diagram-actions">
          <select
            id="drawerDiagramTypeSelect"
            className="ti-select ti-select-xs"
            title="Preferred Archify diagram style"
            disabled={noIssue || isBusy}
            value={diagType}
            onChange={(e) => setDiagType(e.target.value)}
          >
            <option value="">Auto Type</option>
            <option value="architecture">Architecture</option>
            <option value="workflow">Workflow</option>
            <option value="sequence">Sequence</option>
            <option value="dataflow">Dataflow</option>
            <option value="lifecycle">Lifecycle</option>
          </select>
          <button
            type="button"
            className="ti-btn ti-btn-archify ti-btn-xs"
            id="btnRegenerateDiagram"
            disabled={noIssue || isBusy}
            title="Trigger Archify on demand to build an interactive diagram explaining this issue"
            onClick={onGenerateDiagram}
          >
            <span>
              {isBusy ? '⏳ Building Diagram…' : noIssue || dStatus === 'none' ? '◇ Explain with Archify' : '↻ Rebuild Diagram'}
            </span>
          </button>
          <button
            type="button"
            className="ti-btn ti-btn-secondary ti-btn-xs"
            id="btnViewDiagram"
            disabled={noIssue || !isReady}
            onClick={onExpandDiagram}
          >
            <span>⤢ Modal View</span>
          </button>
          <a
            className={`ti-btn ti-btn-ghost ti-btn-xs${isReady ? '' : ' ti-link-disabled'}`}
            id="linkOpenDiagram"
            href={isReady ? diagramUrl : '#'}
            target="_blank"
            rel="noopener noreferrer"
            aria-disabled={String(!isReady)}
            onClick={(e) => {
              if (!isReady) e.preventDefault();
            }}
          >
            <span>↗ Open Diagram</span>
          </a>
        </div>
      </div>

      {/* Live Conversation Interrupt / Steering Box */}
      <div className="ti-live-steer-box">
        <div className="ti-steer-header">
          <span className="ti-meta-label">LIVE CONVERSATION STEERING</span>
          <span className="ti-cid-badge mono" id="drawerCidBadge">{cidBadge}</span>
        </div>
        <div className="ti-steer-input-row">
          <input
            type="text"
            id="steerMessageInput"
            className="ti-input"
            placeholder="Send guidance into active session..."
            disabled={!hasCid}
            value={steerMsg}
            onChange={(e) => setSteerMsg(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                sendSteering();
              }
            }}
          />
          <button
            type="button"
            className="ti-btn ti-btn-secondary ti-btn-sm"
            id="btnSendSteer"
            disabled={!hasCid}
            onClick={sendSteering}
          >
            <span>Send</span>
          </button>
        </div>
      </div>
    </div>
  );
}
