import React from 'react';
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, waitFor, fireEvent } from '@testing-library/react';

let mockCtx;
vi.mock('../src/store/AppContext.jsx', () => ({ useApp: () => mockCtx }));

import Modal from '../src/components/Modal.jsx';
import ConfigModal from '../src/components/ConfigModal.jsx';
import IssueFormModal from '../src/components/IssueFormModal.jsx';
import { FormField, Checkbox, KnownModelIds } from '../src/components/forms/FormField.jsx';
import Toast from '../src/components/Toast.jsx';
import QuotaBanner from '../src/components/QuotaBanner.jsx';

const mkActions = () => ({
  showToast: vi.fn(), closeConfig: vi.fn(), closeIssueForm: vi.fn(),
  refreshAll: vi.fn().mockResolvedValue(undefined), selectIssue: vi.fn(),
});
const setCtx = (state = {}, api) => {
  mockCtx = { state: { ui: {}, ...state }, actions: mkActions(), api: api || vi.fn().mockResolvedValue({ id: 'ISS-9' }) };
  return mockCtx;
};
beforeEach(() => setCtx());
afterEach(() => cleanup());

describe('Modal', () => {
  it('renders nothing when closed', () => {
    const { container } = render(<Modal open={false} onClose={() => {}}><p>x</p></Modal>);
    expect(container.innerHTML).toBe('');
  });
  it('renders children and attrs when open', () => {
    const { container } = render(<Modal open id="m1" role="dialog" ariaLabelledby="t" onClose={() => {}}><p>hi</p></Modal>);
    const b = container.querySelector('.ti-modal-backdrop');
    expect(b.id).toBe('m1');
    expect(b.getAttribute('aria-modal')).toBe('true');
    expect(b.getAttribute('aria-labelledby')).toBe('t');
    expect(screen.getByText('hi')).toBeTruthy();
  });
  it('omits aria-modal for non-dialog role', () => {
    const { container } = render(<Modal open role="alertdialog" onClose={() => {}}>a</Modal>);
    expect(container.querySelector('.ti-modal-backdrop').hasAttribute('aria-modal')).toBe(false);
  });
  it('closes on backdrop click', () => {
    const onClose = vi.fn();
    const { container } = render(<Modal open onClose={onClose}><p>c</p></Modal>);
    fireEvent.click(container.querySelector('.ti-modal-backdrop'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
  it('does not close on click inside card', () => {
    const onClose = vi.fn();
    render(<Modal open onClose={onClose}><p>c</p></Modal>);
    fireEvent.click(screen.getByText('c'));
    expect(onClose).not.toHaveBeenCalled();
  });
  it('does not close when press started inside and released on backdrop', () => {
    const onClose = vi.fn();
    const { container } = render(<Modal open onClose={onClose}><p>c</p></Modal>);
    const b = container.querySelector('.ti-modal-backdrop');
    fireEvent.mouseDown(screen.getByText('c'));
    fireEvent.click(b);
    expect(onClose).not.toHaveBeenCalled();
    // flag reset: next backdrop click closes
    fireEvent.mouseDown(b);
    fireEvent.click(b);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
  it('blurs focused element inside on close', () => {
    const { rerender } = render(<Modal open onClose={() => {}}><input data-testid="i" /></Modal>);
    const i = screen.getByTestId('i');
    i.focus();
    expect(document.activeElement).toBe(i);
    rerender(<Modal open={false} onClose={() => {}}><input data-testid="i" /></Modal>);
    expect(document.activeElement).not.toBe(i);
  });
});

describe('FormField', () => {
  it('links label to control', () => {
    const { container } = render(<FormField id="a" label="Lbl"><input id="a" /></FormField>);
    const l = container.querySelector('label.ti-form-label');
    expect(l.getAttribute('for')).toBe('a');
    expect(l.textContent).toBe('Lbl');
  });
  it('applies style', () => {
    const { container } = render(<FormField id="a" label="L" style={{ marginTop: '8px' }}><i /></FormField>);
    expect(container.querySelector('.ti-form-group').style.marginTop).toBe('8px');
  });
  it('Checkbox reports boolean through onChange', () => {
    const onChange = vi.fn();
    const { container } = render(<Checkbox id="c" checked={false} onChange={onChange}>Opt</Checkbox>);
    expect(container.querySelector('span').textContent).toBe('Opt');
    fireEvent.click(container.querySelector('#c'));
    expect(onChange).toHaveBeenCalledWith(true);
  });
  it('Checkbox reflects checked prop', () => {
    const { container } = render(<Checkbox id="c" checked onChange={() => {}}>Opt</Checkbox>);
    expect(container.querySelector('#c').checked).toBe(true);
  });
  it('KnownModelIds renders datalist options', () => {
    const { container } = render(<KnownModelIds />);
    expect(container.querySelector('datalist#knownModelIds')).not.toBeNull();
    const vals = [...container.querySelectorAll('option')].map((o) => o.value);
    expect(vals).toContain('claude-opus-4-6');
    expect(vals).toContain('flash');
    expect(vals.length).toBe(9);
  });
});

describe('Toast', () => {
  it('hidden with empty text when no toast', () => {
    const { container } = render(<Toast />);
    const t = container.querySelector('#toastBanner');
    expect(t.classList.contains('hidden')).toBe(true);
    expect(t.textContent).toBe('');
  });
  it('shows message with glow border', () => {
    setCtx({ toast: { msg: 'Saved' } });
    const { container } = render(<Toast />);
    const t = container.querySelector('#toastBanner');
    expect(t.classList.contains('hidden')).toBe(false);
    expect(t.textContent).toBe('Saved');
    expect(t.style.borderColor).toContain('border-glow');
  });
  it('uses rose border on error', () => {
    setCtx({ toast: { msg: 'Boom', isError: true } });
    const { container } = render(<Toast />);
    expect(container.querySelector('#toastBanner').style.borderColor).toContain('accent-rose');
  });
});

describe('QuotaBanner', () => {
  const paused = (q = {}) => ({ pluginStatus: { state: { quota_pause: { paused: true, ...q } } } });
  it('hidden by default with default detail and no toast', () => {
    const { container } = render(<QuotaBanner />);
    expect(container.querySelector('#quotaAlertBanner').classList.contains('hidden')).toBe(true);
    expect(container.querySelector('#quotaAlertDetail').textContent).toContain('paused to prevent wasted retries');
    expect(mockCtx.actions.showToast).not.toHaveBeenCalled();
  });
  it('hidden when quota_pause.paused false', () => {
    setCtx({ pluginStatus: { state: { quota_pause: { paused: false } } } });
    const { container } = render(<QuotaBanner />);
    expect(container.querySelector('#quotaAlertBanner').classList.contains('hidden')).toBe(true);
  });
  it('shows joined detail and toasts once', () => {
    setCtx(paused({ affected_issue_id: 'ISS-3', reset_hint: '2h', reason: 'limit' }));
    const { container, rerender } = render(<QuotaBanner />);
    expect(container.querySelector('#quotaAlertBanner').classList.contains('hidden')).toBe(false);
    expect(container.querySelector('#quotaAlertDetail').textContent)
      .toBe('Issue ISS-3 preserved in Ready · Reset hint: 2h · limit');
    expect(mockCtx.actions.showToast).toHaveBeenCalledTimes(1);
    expect(mockCtx.actions.showToast.mock.calls[0][1]).toBe(true);
    rerender(<QuotaBanner />);
    expect(mockCtx.actions.showToast).toHaveBeenCalledTimes(1);
  });
  it('falls back to generic detail when paused with no fields', () => {
    setCtx(paused());
    const { container } = render(<QuotaBanner />);
    expect(container.querySelector('#quotaAlertDetail').textContent).toBe('Model quota limit reached.');
  });
  it('resume posts, toasts and refreshes', async () => {
    setCtx(paused());
    const { container } = render(<QuotaBanner />);
    mockCtx.actions.showToast.mockClear();
    fireEvent.click(container.querySelector('#btnResumeQuota'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    expect(mockCtx.api).toHaveBeenCalledWith('/api/plugins/todo-issues/quota/resume', { method: 'POST' });
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Execution resumed after quota pause');
  });
  it('resume failure shows error toast and skips refresh', async () => {
    setCtx(paused(), vi.fn().mockRejectedValue(new Error('nope')));
    const { container } = render(<QuotaBanner />);
    fireEvent.click(container.querySelector('#btnResumeQuota'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('nope', true));
    expect(mockCtx.actions.refreshAll).not.toHaveBeenCalled();
  });
  it('fires Notification when permission granted', () => {
    const N = vi.fn();
    N.permission = 'granted';
    vi.stubGlobal('Notification', N);
    window.Notification = N;
    setCtx(paused({ reason: 'r' }));
    render(<QuotaBanner />);
    expect(N).toHaveBeenCalledTimes(1);
    expect(N.mock.calls[0][1].body).toBe('r');
    delete window.Notification;
    vi.unstubAllGlobals();
  });
});

describe('ConfigModal', () => {
  const open = (config, extra = {}) => setCtx({ ui: { configOpen: true }, config, activeProject: '/proj', ...extra });
  it('renders nothing when closed', () => {
    setCtx({ ui: { configOpen: false } });
    const { container } = render(<ConfigModal />);
    expect(container.innerHTML).toBe('');
  });
  it('seeds defaults from empty config', () => {
    open(undefined);
    const { container } = render(<ConfigModal />);
    expect(container.querySelector('#cfgActiveProject').value).toBe('/proj');
    expect(container.querySelector('#cfgDefaultModel').value).toBe('flash');
    expect(container.querySelector('#cfgPollInterval').value).toBe('5');
    expect(container.querySelector('#cfgStageTimeout').value).toBe('60');
    expect(container.querySelector('#cfgMaxConcurrent').value).toBe('3');
    expect(container.querySelector('#cfgUseWorktrees').checked).toBe(true);
    expect(container.querySelector('#cfgAutoQueue').checked).toBe(false);
    expect(container.querySelector('#cfgAutonomousMode').checked).toBe(false);
    expect(container.querySelector('#cfgPostPrBranch').value).toBe('main');
  });
  it('seeds from config values', () => {
    open({ active_project: '/cfg', default_model: 'pro', poll_interval_seconds: 9, use_worktrees: false, auto_queue_enabled: true, improve_cooldown_minutes: 45 });
    const { container } = render(<ConfigModal />);
    expect(container.querySelector('#cfgActiveProject').value).toBe('/cfg');
    expect(container.querySelector('#cfgDefaultModel').value).toBe('pro');
    expect(container.querySelector('#cfgPollInterval').value).toBe('9');
    expect(container.querySelector('#cfgUseWorktrees').checked).toBe(false);
    expect(container.querySelector('#cfgAutoQueue').checked).toBe(true);
    expect(container.querySelector('#cfgImproveCooldown').value).toBe('45');
  });
  it('cancel and close buttons call closeConfig', () => {
    open({});
    const { container } = render(<ConfigModal />);
    fireEvent.click(container.querySelector('#btnCancelConfigModal'));
    fireEvent.click(container.querySelector('#btnCloseConfigModal'));
    expect(mockCtx.actions.closeConfig).toHaveBeenCalledTimes(2);
  });
  it('submits PATCH payload with edits, coerced numbers and trimmed strings', async () => {
    open({});
    const { container } = render(<ConfigModal />);
    fireEvent.change(container.querySelector('#cfgActiveProject'), { target: { value: '  /new  ' } });
    fireEvent.change(container.querySelector('#cfgPollInterval'), { target: { value: '12' } });
    fireEvent.click(container.querySelector('#cfgAutoQueue'));
    fireEvent.click(container.querySelector('#cfgUseSwarm'));
    fireEvent.change(container.querySelector('#cfgPostPrBranch'), { target: { value: '   ' } });
    fireEvent.submit(container.querySelector('#configForm'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    const [url, opts] = mockCtx.api.mock.calls[0];
    expect(url).toBe('/api/plugins/todo-issues/config');
    expect(opts.method).toBe('PATCH');
    const p = JSON.parse(opts.body);
    expect(p.active_project).toBe('/new');
    expect(p.poll_interval_seconds).toBe(12);
    expect(p.auto_queue_enabled).toBe(true);
    expect(p.use_swarm).toBe(false);
    expect(p.post_pr_branch).toBe('main');
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Sidecar configuration saved');
    expect(mockCtx.actions.closeConfig).toHaveBeenCalled();
  });
  it('submit failure toasts error and keeps modal open', async () => {
    open({}, {});
    mockCtx.api = vi.fn().mockRejectedValue(new Error('bad cfg'));
    const { container } = render(<ConfigModal />);
    fireEvent.submit(container.querySelector('#configForm'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('bad cfg', true));
    expect(mockCtx.actions.closeConfig).not.toHaveBeenCalled();
    expect(mockCtx.actions.refreshAll).not.toHaveBeenCalled();
  });
  it('re-seeds form on reopen', () => {
    open({ default_model: 'pro' });
    const { container, rerender } = render(<ConfigModal />);
    fireEvent.change(container.querySelector('#cfgDefaultModel'), { target: { value: 'edited' } });
    mockCtx.state = { ...mockCtx.state, ui: { configOpen: false } };
    rerender(<ConfigModal />);
    mockCtx.state = { ...mockCtx.state, ui: { configOpen: true } };
    rerender(<ConfigModal />);
    expect(container.querySelector('#cfgDefaultModel').value).toBe('pro');
  });
});

describe('IssueFormModal', () => {
  const openForm = (form, extra = {}) => setCtx({ ui: { issueForm: form }, activeProject: '/proj', config: { default_model: 'pro', default_stop_phase: 'quick' }, ...extra });
  it('renders nothing when form is null', () => {
    setCtx({ ui: { issueForm: null } });
    const { container } = render(<IssueFormModal />);
    expect(container.innerHTML).toBe('');
  });
  it('create mode shows defaults', () => {
    openForm({ mode: 'create' });
    const { container } = render(<IssueFormModal />);
    expect(container.querySelector('#issueModalTitle').textContent).toBe('Create New Issue');
    expect(container.querySelector('#formPriority').value).toBe('medium');
    expect(container.querySelector('#formStatus').value).toBe('ready');
    expect(container.querySelector('#formModelTier').value).toBe('pro');
    expect(container.querySelector('#formStopPhase').value).toBe('quick');
    expect(container.querySelector('#formProjectPath').value).toBe('/proj');
    expect(container.querySelector('#formAutoQueueEligible').checked).toBe(true);
    expect(container.querySelector('#formIssueId').value).toBe('');
  });
  it('edit mode prefills from issue', () => {
    openForm({ mode: 'edit', issue: { id: 'ISS-5', title: 'T', priority: 'high', status: 'failed', model_tier: 'm', stop_phase: '2', project_path: '/p', labels: ['a', 'b'], description: 'D', acceptance_criteria: ['x', 'y'], auto_queue_eligible: false } });
    const { container } = render(<IssueFormModal />);
    expect(container.querySelector('#issueModalTitle').textContent).toBe('Edit ISS-5');
    expect(container.querySelector('#formTitle').value).toBe('T');
    expect(container.querySelector('#formPriority').value).toBe('high');
    expect(container.querySelector('#formStatus').value).toBe('failed');
    expect(container.querySelector('#formStopPhase').value).toBe('2');
    expect(container.querySelector('#formLabels').value).toBe('a, b');
    expect(container.querySelector('#formCriteria').value).toBe('x\ny');
    expect(container.querySelector('#formAutoQueueEligible').checked).toBe(false);
    expect(container.querySelector('#formIssueId').value).toBe('ISS-5');
  });
  it('edit mode coerces non-editable status to ready', () => {
    openForm({ mode: 'edit', issue: { id: 'ISS-6', status: 'implementing', priority: 'low', stop_phase: 'full' } });
    const { container } = render(<IssueFormModal />);
    expect(container.querySelector('#formStatus').value).toBe('ready');
  });
  it('create submit POSTs cleaned payload, then selects, closes, refreshes', async () => {
    openForm({ mode: 'create' });
    const { container } = render(<IssueFormModal />);
    fireEvent.change(container.querySelector('#formTitle'), { target: { value: '  My title ' } });
    fireEvent.change(container.querySelector('#formLabels'), { target: { value: ' a, ,b ,' } });
    fireEvent.change(container.querySelector('#formCriteria'), { target: { value: 'one\n\n  two  \n' } });
    fireEvent.change(container.querySelector('#formPriority'), { target: { value: 'critical' } });
    fireEvent.click(container.querySelector('#formAutoQueueEligible'));
    fireEvent.submit(container.querySelector('#issueForm'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    const [url, opts] = mockCtx.api.mock.calls[0];
    expect(url).toBe('/api/plugins/todo-issues/issues');
    expect(opts.method).toBe('POST');
    const p = JSON.parse(opts.body);
    expect(p.title).toBe('My title');
    expect(p.labels).toEqual(['a', 'b']);
    expect(p.acceptance_criteria).toEqual(['one', 'two']);
    expect(p.priority).toBe('critical');
    expect(p.auto_queue_eligible).toBe(false);
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Created ISS-9');
    expect(mockCtx.actions.selectIssue).toHaveBeenCalledWith('ISS-9');
    expect(mockCtx.actions.closeIssueForm).toHaveBeenCalled();
  });
  it('edit submit PATCHes encoded id', async () => {
    openForm({ mode: 'edit', issue: { id: 'ISS/7', title: 'x', priority: 'low', status: 'ready', stop_phase: 'full' } });
    const { container } = render(<IssueFormModal />);
    fireEvent.submit(container.querySelector('#issueForm'));
    await waitFor(() => expect(mockCtx.actions.refreshAll).toHaveBeenCalled());
    const [url, opts] = mockCtx.api.mock.calls[0];
    expect(url).toBe('/api/plugins/todo-issues/issues/ISS%2F7');
    expect(opts.method).toBe('PATCH');
    expect(mockCtx.actions.showToast).toHaveBeenCalledWith('Updated ISS/7');
    expect(mockCtx.actions.selectIssue).toHaveBeenCalledWith('ISS/7');
  });
  it('API failure toasts error and does not close', async () => {
    openForm({ mode: 'create' });
    mockCtx.api = vi.fn().mockRejectedValue(new Error('server down'));
    const { container } = render(<IssueFormModal />);
    fireEvent.submit(container.querySelector('#issueForm'));
    await waitFor(() => expect(mockCtx.actions.showToast).toHaveBeenCalledWith('server down', true));
    expect(mockCtx.actions.closeIssueForm).not.toHaveBeenCalled();
  });
  it('tolerates missing selectIssue action', async () => {
    openForm({ mode: 'create' });
    delete mockCtx.actions.selectIssue;
    const { container } = render(<IssueFormModal />);
    fireEvent.submit(container.querySelector('#issueForm'));
    await waitFor(() => expect(mockCtx.actions.closeIssueForm).toHaveBeenCalled());
  });
  it('cancel and close buttons call closeIssueForm; backdrop click too', () => {
    openForm({ mode: 'create' });
    const { container } = render(<IssueFormModal />);
    fireEvent.click(container.querySelector('#btnCancelIssueModal'));
    fireEvent.click(container.querySelector('#btnCloseIssueModal'));
    fireEvent.click(container.querySelector('#issueModal'));
    expect(mockCtx.actions.closeIssueForm).toHaveBeenCalledTimes(3);
  });
  it('title input has required and maxLength 240', () => {
    openForm({ mode: 'create' });
    const { container } = render(<IssueFormModal />);
    const t = container.querySelector('#formTitle');
    expect(t.required).toBe(true);
    expect(t.maxLength).toBe(240);
  });
});
