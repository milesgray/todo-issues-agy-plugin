import React, { useEffect, useState } from 'react';
import { useApp } from '../store/AppContext.jsx';
import { API_BASE } from '../lib/constants.js';
import Modal from './Modal.jsx';
import { Checkbox, FormField } from './forms/FormField.jsx';

function serializeOverrides(obj) {
  if (!obj || typeof obj !== 'object') return '';
  return Object.entries(obj)
    .map(([k, v]) => `${k}=${v}`)
    .join('\n');
}

function parseOverrides(text) {
  const out = {};
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq <= 0) continue;
    const k = line.slice(0, eq).trim();
    const v = line.slice(eq + 1).trim();
    if (k && v) out[k] = v;
  }
  return out;
}

function buildInitial(cfgIn, activeProject) {
  const cfg = cfgIn || {};
  const wf = cfg.workflow || {};
  return {
    activeProject: cfg.active_project || activeProject || '',
    defaultModel: cfg.default_model || 'flash',
    defaultStopPhase: cfg.default_stop_phase || 'full',
    pollInterval: cfg.poll_interval_seconds || 5,
    stageTimeout: cfg.stage_timeout_minutes || 60,
    maxConcurrent: cfg.max_concurrent_per_project || 3,
    useWorktrees: cfg.use_worktrees !== false,
    autoQueue: Boolean(cfg.auto_queue_enabled),
    validityCheck: cfg.validity_check_enabled !== false,
    useSwarm: cfg.use_swarm !== false,
    postPrHooks: cfg.post_pr_hooks_enabled !== false,
    postPrCodeImprove: cfg.post_pr_run_code_improve !== false,
    postPrCartographer: cfg.post_pr_run_cartographer !== false,
    issueCreation: cfg.issue_creation_enabled !== false,
    cartographer: cfg.cartographer_enabled !== false,
    codeImprove: cfg.code_improve_enabled !== false,
    postPrBranch: cfg.post_pr_branch || 'main',
    autonomous: Boolean(cfg.autonomous_mode_enabled),
    selectorAgent: cfg.autonomous_use_selector_agent !== false,
    specWatch: cfg.spec_watch_enabled !== false,
    improveCooldown: cfg.improve_cooldown_minutes || 30,
    wfStage1Enabled: wf.stage1_enabled !== false,
    wfStage1Command: wf.stage1_command ?? '/new',
    wfStage1SkillPath: wf.stage1_skill_path ?? '',
    wfStage2Command: wf.stage2_command ?? '/full-flow-todo',
    wfStage2SkillPath: wf.stage2_skill_path ?? '',
    wfStage2SwarmCommand: wf.stage2_swarm_command ?? '/swarm',
    wfStage2SwarmSkillPath: wf.stage2_swarm_skill_path ?? '',
    wfStage3Enabled: wf.stage3_enabled !== false,
    wfStage3SkillPath: wf.stage3_skill_path ?? '',
    wfStage3VerifyCommand: wf.stage3_verify_command ?? '/verify',
    wfStage3SaveCommand: wf.stage3_save_command ?? '/save-todo',
    wfStage3ReviewCommand: wf.stage3_review_command ?? '/review',
    wfStage3AddressCommand: wf.stage3_address_command ?? '/address',
    wfStage3MergeCommand: wf.stage3_merge_command ?? '/merge-todo',
    wfDiscoveryTool: wf.discovery_tool || 'auto',
    wfCodeImproveCommand: wf.code_improve_command ?? '/code-improve-todo',
    wfCartographerAgent: wf.cartographer_agent ?? 'next-steps-cartographer-todo',
    wfArchifyEnabled: wf.archify_enabled !== false,
    wfArchifyDir: wf.archify_dir ?? '',
    wfOverridesText: serializeOverrides(wf.external_skill_overrides),
  };
}

const sectionStyle = { borderTop: '1px solid var(--ti-border-subtle)', paddingTop: '12px' };
const mt6 = { marginTop: '6px' };

export default function ConfigModal() {
  const { state, actions, api } = useApp();
  const open = state.ui.configOpen;
  const [f, setF] = useState(() => buildInitial(state.config, state.activeProject));

  useEffect(() => {
    if (open) setF(buildInitial(state.config, state.activeProject));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const set = (k) => (e) => setF((p) => ({ ...p, [k]: e.target.value }));
  const chk = (k) => (v) => setF((p) => ({ ...p, [k]: v }));

  const submit = async (e) => {
    e.preventDefault();
    const payload = {
      active_project: f.activeProject.trim(),
      default_model: f.defaultModel,
      default_stop_phase: f.defaultStopPhase,
      poll_interval_seconds: Number(f.pollInterval),
      stage_timeout_minutes: Number(f.stageTimeout),
      max_concurrent_per_project: Number(f.maxConcurrent || 3),
      use_worktrees: f.useWorktrees,
      auto_queue_enabled: f.autoQueue,
      validity_check_enabled: f.validityCheck,
      use_swarm: f.useSwarm,
      post_pr_hooks_enabled: f.postPrHooks,
      post_pr_run_code_improve: f.postPrCodeImprove,
      post_pr_run_cartographer: f.postPrCartographer,
      issue_creation_enabled: f.issueCreation,
      cartographer_enabled: f.cartographer,
      code_improve_enabled: f.codeImprove,
      post_pr_branch: f.postPrBranch.trim() || 'main',
      autonomous_mode_enabled: f.autonomous,
      autonomous_use_selector_agent: f.selectorAgent,
      spec_watch_enabled: f.specWatch,
      improve_cooldown_minutes: Number(f.improveCooldown),
      workflow: {
        stage1_enabled: f.wfStage1Enabled,
        stage1_command: f.wfStage1Command.trim(),
        stage1_skill_path: f.wfStage1SkillPath.trim(),
        stage2_command: f.wfStage2Command.trim(),
        stage2_skill_path: f.wfStage2SkillPath.trim(),
        stage2_swarm_command: f.wfStage2SwarmCommand.trim(),
        stage2_swarm_skill_path: f.wfStage2SwarmSkillPath.trim(),
        stage3_enabled: f.wfStage3Enabled,
        stage3_skill_path: f.wfStage3SkillPath.trim(),
        stage3_verify_command: f.wfStage3VerifyCommand.trim(),
        stage3_save_command: f.wfStage3SaveCommand.trim(),
        stage3_review_command: f.wfStage3ReviewCommand.trim(),
        stage3_address_command: f.wfStage3AddressCommand.trim(),
        stage3_merge_command: f.wfStage3MergeCommand.trim(),
        discovery_tool: f.wfDiscoveryTool,
        code_improve_command: f.wfCodeImproveCommand.trim(),
        cartographer_agent: f.wfCartographerAgent.trim(),
        archify_enabled: f.wfArchifyEnabled,
        archify_dir: f.wfArchifyDir.trim(),
        external_skill_overrides: parseOverrides(f.wfOverridesText),
      },
    };
    try {
      await api(`${API_BASE}/config`, { method: 'PATCH', body: JSON.stringify(payload) });
      actions.showToast('Sidecar configuration saved');
      actions.closeConfig();
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    }
  };

  return (
    <Modal open={open} onClose={actions.closeConfig} id="configModal">
      <div className="ti-modal-card ti-modal-sm">
        <div className="ti-modal-header">
          <h3>Todo Issues Sidecar Configuration</h3>
          <button type="button" className="ti-modal-close" id="btnCloseConfigModal" onClick={actions.closeConfig}>
            &times;
          </button>
        </div>
        <form id="configForm" className="ti-modal-body" onSubmit={submit}>
          <FormField id="cfgActiveProject" label="Active Connected Project Path">
            <input type="text" id="cfgActiveProject" className="ti-input mono" required value={f.activeProject} onChange={set('activeProject')} />
          </FormField>

          <div className="ti-form-row">
            <FormField id="cfgDefaultModel" label="Default Model ID">
              <input
                type="text"
                id="cfgDefaultModel"
                className="ti-input mono"
                list="knownModelIds"
                placeholder="e.g. gemini-3.8-flash-high"
                required
                value={f.defaultModel}
                onChange={set('defaultModel')}
              />
            </FormField>
            <FormField id="cfgDefaultStopPhase" label="Default Stop Phase">
              <select id="cfgDefaultStopPhase" className="ti-select" value={f.defaultStopPhase} onChange={set('defaultStopPhase')}>
                <option value="full">Full (1 → 2 → 3)</option>
                <option value="quick">Quick (Proceed → Save → Merge)</option>
                <option value="2">Phase 2</option>
                <option value="1">Phase 1</option>
              </select>
            </FormField>
          </div>

          <div className="ti-form-row">
            <FormField id="cfgPollInterval" label="Heartbeat Poll Interval (sec)">
              <input type="number" id="cfgPollInterval" className="ti-input mono" min={2} max={300} required value={f.pollInterval} onChange={set('pollInterval')} />
            </FormField>
            <FormField id="cfgStageTimeout" label="Stage Timeout (minutes)">
              <input type="number" id="cfgStageTimeout" className="ti-input mono" min={5} max={480} required value={f.stageTimeout} onChange={set('stageTimeout')} />
            </FormField>
          </div>

          <div className="ti-form-row">
            <FormField id="cfgMaxConcurrent" label="Max Concurrent Issues / Project">
              <input type="number" id="cfgMaxConcurrent" className="ti-input mono" min={1} max={16} required value={f.maxConcurrent} onChange={set('maxConcurrent')} />
            </FormField>
            <div className="ti-form-group" style={{ display: 'flex', alignItems: 'flex-end', paddingBottom: '6px' }}>
              <Checkbox id="cfgUseWorktrees" checked={f.useWorktrees} onChange={chk('useWorktrees')}>
                Dedicated Git Worktree / Issue (<code>.worktrees/</code>)
              </Checkbox>
            </div>
          </div>

          <div className="ti-form-check-row">
            <Checkbox id="cfgAutoQueue" checked={f.autoQueue} onChange={chk('autoQueue')}>
              Enable Concurrent Worktree Auto-Queue
            </Checkbox>
          </div>
          <div className="ti-form-check-row">
            <Checkbox id="cfgValidityCheckEnabled" checked={f.validityCheck} onChange={chk('validityCheck')}>
              Pre-<code>/new</code> Validity Check (skip already-done or obsolete issues &amp; inject related-change notes)
            </Checkbox>
          </div>
          <div className="ti-form-check-row">
            <Checkbox id="cfgUseSwarm" checked={f.useSwarm} onChange={chk('useSwarm')}>
              Use Native <code>/swarm</code> Flow (uncheck for original <code>/new</code> → <code>/full-flow-todo</code> workflow)
            </Checkbox>
          </div>

          <div className="ti-form-group" style={sectionStyle}>
            <label className="ti-meta-label">ISSUE GENERATION (MASTER SWITCHES)</label>
            <Checkbox id="cfgIssueCreationEnabled" checked={f.issueCreation} onChange={chk('issueCreation')} style={mt6}>
              Allow creating new issues (off = reject all create/ingest &amp; never dispatch issue generators)
            </Checkbox>
            <Checkbox id="cfgCartographerEnabled" checked={f.cartographer} onChange={chk('cartographer')} style={mt6}>
              Allow calling <code>next-steps-cartographer</code> (post-PR, spec-change &amp; autonomous)
            </Checkbox>
            <Checkbox id="cfgCodeImproveEnabled" checked={f.codeImprove} onChange={chk('codeImprove')} style={mt6}>
              Allow calling <code>code-improve</code> (PR-merge &amp; autonomous empty-queue scans)
            </Checkbox>
          </div>

          <div className="ti-form-group" style={sectionStyle}>
            <label className="ti-meta-label">POST-PR COMPLETED ANALYZERS</label>
            <Checkbox id="cfgPostPrHooks" checked={f.postPrHooks} onChange={chk('postPrHooks')} style={mt6}>
              Auto-watch completed PRs on target branch
            </Checkbox>
            <div className="ti-form-row" style={mt6}>
              <Checkbox id="cfgPostPrCodeImprove" checked={f.postPrCodeImprove} onChange={chk('postPrCodeImprove')}>
                Run <code>code-improve-issues</code>
              </Checkbox>
              <Checkbox id="cfgPostPrCartographer" checked={f.postPrCartographer} onChange={chk('postPrCartographer')}>
                Run <code>next-steps-cartographer-todo</code>
              </Checkbox>
            </div>
            <FormField id="cfgPostPrBranch" label="Watched Merge Branch" style={{ marginTop: '8px' }}>
              <input type="text" id="cfgPostPrBranch" className="ti-input mono" placeholder="main" value={f.postPrBranch} onChange={set('postPrBranch')} />
            </FormField>
          </div>

          <div className="ti-form-group" style={sectionStyle}>
            <label className="ti-meta-label">AUTONOMOUS SPEC &amp; IMPROVEMENT LOOP</label>
            <Checkbox id="cfgAutonomousMode" checked={f.autonomous} onChange={chk('autonomous')} style={mt6}>
              Enable Autonomous Loop (Spec → Features → Codebase Improvement)
            </Checkbox>
            <Checkbox id="cfgUseSelectorAgent" checked={f.selectorAgent} onChange={chk('selectorAgent')} style={mt6}>
              Use <code>issue-selector</code> LLM agent when choosing among multiple candidates
            </Checkbox>
            <Checkbox id="cfgSpecWatch" checked={f.specWatch} onChange={chk('specWatch')} style={mt6}>
              Watch spec documents (<code>docs/**/*.md</code>, <code>CONTEXT.md</code>) for changes
            </Checkbox>
            <FormField id="cfgImproveCooldown" label="Code-Improve Scan Cooldown (minutes)" style={{ marginTop: '8px' }}>
              <input type="number" id="cfgImproveCooldown" className="ti-input mono" min={5} max={1440} value={f.improveCooldown} onChange={set('improveCooldown')} />
            </FormField>
          </div>

          <div className="ti-form-group" style={sectionStyle}>
            <label className="ti-meta-label">WORKFLOW &amp; EXTERNAL PLUGINS (MODULAR)</label>
            <Checkbox id="cfgWfStage1Enabled" checked={f.wfStage1Enabled} onChange={chk('wfStage1Enabled')} style={mt6}>
              Enable Stage 1 Planning (uncheck to dispatch Stage 2 directly)
            </Checkbox>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage1Command" label="Stage 1 Command">
                <input type="text" id="cfgWfStage1Command" className="ti-input mono" placeholder="/new" value={f.wfStage1Command} onChange={set('wfStage1Command')} />
              </FormField>
              <FormField id="cfgWfStage1SkillPath" label="Stage 1 Custom SKILL.md (optional)">
                <input type="text" id="cfgWfStage1SkillPath" className="ti-input mono" placeholder="/path/to/SKILL.md" value={f.wfStage1SkillPath} onChange={set('wfStage1SkillPath')} />
              </FormField>
            </div>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage2Command" label="Stage 2 Command">
                <input type="text" id="cfgWfStage2Command" className="ti-input mono" placeholder="/full-flow-todo" value={f.wfStage2Command} onChange={set('wfStage2Command')} />
              </FormField>
              <FormField id="cfgWfStage2SkillPath" label="Stage 2 Custom SKILL.md (optional)">
                <input type="text" id="cfgWfStage2SkillPath" className="ti-input mono" placeholder="/path/to/SKILL.md" value={f.wfStage2SkillPath} onChange={set('wfStage2SkillPath')} />
              </FormField>
            </div>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage2SwarmCommand" label="Stage 2 Swarm Command">
                <input type="text" id="cfgWfStage2SwarmCommand" className="ti-input mono" placeholder="/swarm" value={f.wfStage2SwarmCommand} onChange={set('wfStage2SwarmCommand')} />
              </FormField>
              <FormField id="cfgWfStage2SwarmSkillPath" label="Swarm Custom SKILL.md (optional)">
                <input type="text" id="cfgWfStage2SwarmSkillPath" className="ti-input mono" placeholder="/path/to/SKILL.md" value={f.wfStage2SwarmSkillPath} onChange={set('wfStage2SwarmSkillPath')} />
              </FormField>
            </div>
            <Checkbox id="cfgWfStage3Enabled" checked={f.wfStage3Enabled} onChange={chk('wfStage3Enabled')} style={mt6}>
              Enable Stage 3 Closeout Conversation
            </Checkbox>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage3Verify" label="Stage 3 Verify (blank = skip)">
                <input type="text" id="cfgWfStage3Verify" className="ti-input mono" placeholder="/verify" value={f.wfStage3VerifyCommand} onChange={set('wfStage3VerifyCommand')} />
              </FormField>
              <FormField id="cfgWfStage3Save" label="Stage 3 Save Command">
                <input type="text" id="cfgWfStage3Save" className="ti-input mono" placeholder="/save-todo" value={f.wfStage3SaveCommand} onChange={set('wfStage3SaveCommand')} />
              </FormField>
            </div>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage3Review" label="Stage 3 Review (blank = skip)">
                <input type="text" id="cfgWfStage3Review" className="ti-input mono" placeholder="/review" value={f.wfStage3ReviewCommand} onChange={set('wfStage3ReviewCommand')} />
              </FormField>
              <FormField id="cfgWfStage3Address" label="Stage 3 Address (blank = skip)">
                <input type="text" id="cfgWfStage3Address" className="ti-input mono" placeholder="/address" value={f.wfStage3AddressCommand} onChange={set('wfStage3AddressCommand')} />
              </FormField>
            </div>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfStage3Merge" label="Stage 3 Merge Command">
                <input type="text" id="cfgWfStage3Merge" className="ti-input mono" placeholder="/merge-todo" value={f.wfStage3MergeCommand} onChange={set('wfStage3MergeCommand')} />
              </FormField>
              <FormField id="cfgWfDiscoveryTool" label="Codebase Discovery Tool">
                <select id="cfgWfDiscoveryTool" className="ti-select" value={f.wfDiscoveryTool} onChange={set('wfDiscoveryTool')}>
                  <option value="auto">Auto (graphify / sigmap)</option>
                  <option value="graphify">Graphify only</option>
                  <option value="sigmap">Sigmap only</option>
                  <option value="none">None (standard rg / read_file)</option>
                </select>
              </FormField>
            </div>
            <div className="ti-form-row" style={mt6}>
              <FormField id="cfgWfCodeImprove" label="Code-Improve Command">
                <input type="text" id="cfgWfCodeImprove" className="ti-input mono" placeholder="/code-improve-todo" value={f.wfCodeImproveCommand} onChange={set('wfCodeImproveCommand')} />
              </FormField>
              <FormField id="cfgWfCartographer" label="Cartographer Agent / Command">
                <input type="text" id="cfgWfCartographer" className="ti-input mono" placeholder="next-steps-cartographer-todo" value={f.wfCartographerAgent} onChange={set('wfCartographerAgent')} />
              </FormField>
            </div>
            <Checkbox id="cfgWfArchifyEnabled" checked={f.wfArchifyEnabled} onChange={chk('wfArchifyEnabled')} style={mt6}>
              Enable On-Demand Archify Diagrams
            </Checkbox>
            <FormField id="cfgWfArchifyDir" label="Archify Skill Directory (optional, auto-discovered)" style={mt6}>
              <input type="text" id="cfgWfArchifyDir" className="ti-input mono" placeholder="~/.gemini/config/skills/archify" value={f.wfArchifyDir} onChange={set('wfArchifyDir')} />
            </FormField>
            <FormField id="cfgWfOverrides" label="External Skill Overrides (step=command per line, optional)" style={mt6}>
              <textarea id="cfgWfOverrides" className="ti-textarea mono" rows={2} placeholder="proceed=/my-proceed" value={f.wfOverridesText} onChange={set('wfOverridesText')} />
            </FormField>
          </div>

          <div className="ti-modal-footer">
            <button type="button" className="ti-btn ti-btn-secondary" id="btnCancelConfigModal" onClick={actions.closeConfig}>
              Cancel
            </button>
            <button type="submit" className="ti-btn ti-btn-primary">
              Save Configuration
            </button>
          </div>
        </form>
      </div>
    </Modal>
  );
}
