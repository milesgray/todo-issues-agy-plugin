import React, { useEffect, useState } from 'react';
import { useApp } from '../store/AppContext.jsx';
import { API_BASE, TOKEN_BUDGET_OPTIONS } from '../lib/constants.js';
import Modal from './Modal.jsx';
import { Checkbox, FormField } from './forms/FormField.jsx';

const EDITABLE_STATUSES = ['backlog', 'ready', 'done', 'failed', 'cancelled'];

function buildInitial(mode, issue, state) {
  if (mode === 'edit' && issue) {
    return {
      id: issue.id,
      title: issue.title ?? '',
      priority: issue.priority,
      status: EDITABLE_STATUSES.includes(issue.status) ? issue.status : 'ready',
      modelTier: issue.model_tier ?? '',
      stopPhase: issue.stop_phase,
      tokenBudget: issue.token_budget != null ? String(issue.token_budget) : '',
      projectPath: issue.project_path ?? '',
      labels: (issue.labels || []).join(', '),
      description: issue.description || '',
      criteria: (issue.acceptance_criteria || []).join('\n'),
      autoQueue: Boolean(issue.auto_queue_eligible),
    };
  }
  return {
    id: '',
    title: '',
    priority: 'medium',
    status: 'ready',
    modelTier: state.config?.default_model || 'flash',
    stopPhase: state.config?.default_stop_phase || 'full',
    tokenBudget: '',
    projectPath: state.activeProject || '',
    labels: '',
    description: '',
    criteria: '',
    autoQueue: true,
  };
}

const splitClean = (s, sep) =>
  s
    .split(sep)
    .map((x) => x.trim())
    .filter(Boolean);

export default function IssueFormModal() {
  const { state, actions, api } = useApp();
  const form = state.ui.issueForm;
  const open = Boolean(form);
  const [f, setF] = useState(() => buildInitial('create', null, state));

  // Re-seed the controlled form each time the modal is opened.
  useEffect(() => {
    if (form) setF(buildInitial(form.mode, form.issue, state));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [form]);

  const set = (k) => (e) => setF((p) => ({ ...p, [k]: e.target.value }));
  const editing = form?.mode === 'edit';

  const submit = async (e) => {
    e.preventDefault();
    const editingId = f.id.trim();
    const payload = {
      title: f.title.trim(),
      priority: f.priority,
      status: f.status,
      model_tier: f.modelTier,
      stop_phase: f.stopPhase,
      token_budget: f.tokenBudget ? Number(f.tokenBudget) : null,
      project_path: f.projectPath.trim(),
      labels: splitClean(f.labels, ','),
      description: f.description.trim(),
      acceptance_criteria: splitClean(f.criteria, '\n'),
      auto_queue_eligible: f.autoQueue,
    };
    try {
      if (editingId) {
        await api(`${API_BASE}/issues/${encodeURIComponent(editingId)}`, {
          method: 'PATCH',
          body: JSON.stringify(payload),
        });
        actions.showToast(`Updated ${editingId}`);
        actions.selectIssue?.(editingId);
      } else {
        const created = await api(`${API_BASE}/issues`, {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        actions.showToast(`Created ${created.id}`);
        actions.selectIssue?.(created.id);
      }
      actions.closeIssueForm();
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    }
  };

  return (
    <Modal open={open} onClose={actions.closeIssueForm} id="issueModal">
      <div className="ti-modal-card">
        <div className="ti-modal-header">
          <h3 id="issueModalTitle">{editing ? `Edit ${form.issue?.id}` : 'Create New Issue'}</h3>
          <button type="button" className="ti-modal-close" id="btnCloseIssueModal" onClick={actions.closeIssueForm}>
            &times;
          </button>
        </div>
        <form id="issueForm" className="ti-modal-body" onSubmit={submit}>
          <input type="hidden" id="formIssueId" value={f.id} readOnly />

          <FormField id="formTitle" label="Issue Title *">
            <input
              type="text"
              id="formTitle"
              className="ti-input"
              required
              maxLength={240}
              placeholder="e.g. Add causal holdback retry queue with exponential backoff"
              value={f.title}
              onChange={set('title')}
            />
          </FormField>

          <div className="ti-form-row">
            <FormField id="formPriority" label="Priority">
              <select id="formPriority" className="ti-select" value={f.priority} onChange={set('priority')}>
                <option value="critical">Critical</option>
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
              </select>
            </FormField>
            <FormField id="formStatus" label="Status">
              <select id="formStatus" className="ti-select" value={f.status} onChange={set('status')}>
                <option value="ready">Ready (Eligible to Start)</option>
                <option value="backlog">Backlog</option>
                <option value="done">Done</option>
                <option value="failed">Failed</option>
                <option value="cancelled">Cancelled</option>
              </select>
            </FormField>
            <FormField id="formModelTier" label="Model ID">
              <input
                type="text"
                id="formModelTier"
                className="ti-input mono"
                list="knownModelIds"
                placeholder="e.g. gemini-3.8-flash-high"
                required
                value={f.modelTier}
                onChange={set('modelTier')}
              />
            </FormField>
            <FormField
              id="formStopPhase"
              label={
                <>
                  <code>/full-flow</code> Stop Phase
                </>
              }
            >
              <select id="formStopPhase" className="ti-select" value={f.stopPhase} onChange={set('stopPhase')}>
                <option value="full">Full (Phase 1 → 2 → 3)</option>
                <option value="quick">Quick (Proceed → Save → Merge)</option>
                <option value="2">Phase 2 (Design &amp; Dev)</option>
                <option value="1">Phase 1 (Plan Refine)</option>
              </select>
            </FormField>
            <FormField id="formTokenBudget" label="Token Budget">
              <select id="formTokenBudget" className="ti-select" value={f.tokenBudget} onChange={set('tokenBudget')}>
                {f.tokenBudget && !TOKEN_BUDGET_OPTIONS.some((o) => o.value === f.tokenBudget) && (
                  <option value={f.tokenBudget}>{`${(Number(f.tokenBudget) / 1_000_000).toFixed(2)}M tokens`}</option>
                )}
                {TOKEN_BUDGET_OPTIONS.map((opt) => (
                  <option key={opt.value || 'unlimited'} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </FormField>
          </div>

          <div className="ti-form-row">
            <FormField id="formProjectPath" label="Target Project Directory">
              <input
                type="text"
                id="formProjectPath"
                className="ti-input mono"
                placeholder="/path/to/your/repo"
                value={f.projectPath}
                onChange={set('projectPath')}
              />
            </FormField>
            <FormField id="formLabels" label="Labels (comma-separated)">
              <input
                type="text"
                id="formLabels"
                className="ti-input"
                placeholder="feature, backend, workflow"
                value={f.labels}
                onChange={set('labels')}
              />
            </FormField>
          </div>

          <FormField
            id="formDescription"
            label={
              <>
                Detailed Description &amp; Context (passed to <code>/new</code>)
              </>
            }
          >
            <textarea
              id="formDescription"
              className="ti-textarea"
              rows={4}
              placeholder="Describe the problem statement, architectural boundaries, and key files or modules involved..."
              value={f.description}
              onChange={set('description')}
            />
          </FormField>

          <FormField id="formCriteria" label="Acceptance Criteria (one criterion per line)">
            <textarea
              id="formCriteria"
              className="ti-textarea"
              rows={3}
              placeholder={'All domain schemas use Pydantic v2 BaseModel\nUnit tests cover success and failure transitions'}
              value={f.criteria}
              onChange={set('criteria')}
            />
          </FormField>

          <div className="ti-form-check-row">
            <Checkbox
              id="formAutoQueueEligible"
              checked={f.autoQueue}
              onChange={(v) => setF((p) => ({ ...p, autoQueue: v }))}
            >
              Allow Auto-Queue to pick up this issue automatically when status is <strong>Ready</strong>
            </Checkbox>
          </div>

          <div className="ti-modal-footer">
            <button type="button" className="ti-btn ti-btn-secondary" id="btnCancelIssueModal" onClick={actions.closeIssueForm}>
              Cancel
            </button>
            <button type="submit" className="ti-btn ti-btn-primary" id="btnSaveIssue">
              Save Issue
            </button>
          </div>
        </form>
      </div>
    </Modal>
  );
}
