import {
  renderInlineMarkdown as gvRenderInlineMarkdown,
  renderMarkdown as gvRenderMarkdown,
} from '../components/gravitron/markdown.js';

export function escapeHtml(val) {
  if (val === null || val === undefined) return '';
  return String(val)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function formatTokenCount(n) {
  const num = Number(n);
  if (!Number.isFinite(num) || num <= 0) return '0 tok';
  if (num < 1000) return `${Math.round(num)} tok`;
  if (num < 1000000) return `${(num / 1000).toFixed(1)}k tok`;
  return `${(num / 1000000).toFixed(2)}M tok`;
}

export function formatExactNumber(n) {
  const num = Number(n);
  if (!Number.isFinite(num) || num <= 0) return '0';
  return Math.round(num).toLocaleString('en-US');
}

export function formatTokenTooltip(usage) {
  const u = usage && typeof usage === 'object' ? usage : {};
  const lines = [
    `Total: ${formatExactNumber(u.total_tokens)}`,
    `Input: ${formatExactNumber(u.input_tokens)}`,
    `Cache Read: ${formatExactNumber(u.cache_read_tokens)}`,
    `Output: ${formatExactNumber(u.output_tokens)}`,
    `Conversations: ${formatExactNumber(u.conversation_count)}`,
    `Steps: ${formatExactNumber(u.step_count)}`,
  ];
  if (Number(u.subagent_count) > 0) lines.push(`Subagents: ${formatExactNumber(u.subagent_count)}`);
  if (u.last_synced_at) lines.push(`Synced: ${u.last_synced_at}`);
  return lines.join('\n');
}

export function isIssueLive(iss, usage) {
  const u = usage || (iss && iss.token_usage) || {};
  return Boolean(
    u.is_live ||
      (iss &&
        (iss.status === 'planning' ||
          iss.status === 'implementing' ||
          iss.diagram_status === 'generating'))
  );
}

export function isIssueActiveForTokens(iss) {
  return Boolean(
    iss &&
      (iss.status === 'planning' ||
        iss.status === 'implementing' ||
        iss.diagram_status === 'generating')
  );
}

/** Build the stage 2 command label shown for an issue. `swarm` = config.use_swarm !== false. */
export function formatStage2Command(stopPhase, swarm, workflow) {
  const customStage2 = workflow && typeof workflow.stage2_command === 'string' ? workflow.stage2_command.trim() : '';
  const customSwarm = workflow && typeof workflow.stage2_swarm_command === 'string' ? workflow.stage2_swarm_command.trim() : '';
  const baseCmd = customStage2 || '/full-flow';
  const base =
    stopPhase === 'quick'
      ? `${customStage2 || '/full-flow_todo'} quick`
      : stopPhase && stopPhase !== 'full'
        ? `${baseCmd} ${stopPhase}`
        : baseCmd;
  if (!swarm) return base;
  const swarmPrefix = customSwarm || '/swarm';
  const swarmBase =
    stopPhase === 'quick'
      ? `${customStage2 || '/full-flow_todo'} quick`
      : stopPhase && stopPhase !== 'full'
        ? `${baseCmd} ${stopPhase}`
        : customStage2 || '/full-flow_todo';
  return `${swarmPrefix} + ${swarmBase}`;
}

/** Returns sanitized HTML (via @gravitron-ui/markdown.js). Use with dangerouslySetInnerHTML. */
export function renderInlineMarkdown(raw) {
  return gvRenderInlineMarkdown(raw, { openFileEndpoint: '/api/open-file' });
}

export function renderMarkdown(raw) {
  return gvRenderMarkdown(raw, {
    emptyHtml: '<p>No additional description provided.</p>',
    openFileEndpoint: '/api/open-file',
  });
}

/** Compact single-line preview HTML for kanban cards. */
export function renderCardSnippet(raw) {
  const src = String(raw || '').replace(/\r\n/g, '\n').trim();
  if (!src) return '';
  const cleaned = src
    .replace(/```[a-zA-Z0-9_-]*\n[\s\S]*?```/g, ' [code] ')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1')
    .split('\n')
    .map((line) =>
      line
        .trim()
        .replace(/^#{1,6}\s+/, '')
        .replace(/^>\s?/, '')
        .replace(/^[-*]\s+/, '• ')
        .replace(/^\d+\.\s+/, '• ')
    )
    .filter(Boolean)
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim();
  return renderInlineMarkdown(cleaned);
}

/** Return active background analyzer runs (Cartographer / Code Improve) visible in the current scope. */
export function getActiveAnalyzers(state) {
  const raw = state?.pluginStatus?.state?.active_analyzers;
  if (!Array.isArray(raw) || raw.length === 0) return [];
  const allProjects = Boolean(state?.allProjects);
  const activeProject = state?.activeProject || '';
  return raw.filter((a) => {
    if (!a || (a.status && a.status !== 'running')) return false;
    if (!allProjects && activeProject && a.project_path && a.project_path !== activeProject) {
      return false;
    }
    return true;
  });
}

export function formatAnalyzerKind(kind) {
  if (kind === 'next-steps-cartographer') return 'Cartographer';
  if (kind === 'code-improve') return 'Code Improve';
  return kind || 'Analyzer';
}

export function formatAnalyzerSummary(a) {
  const name = formatAnalyzerKind(a?.kind);
  const meta = [];
  if (a?.label) meta.push(a.label);
  if (Number.isInteger(a?.last_step_index) && a.last_step_index >= 0) {
    meta.push(`step ${a.last_step_index + 1}`);
  }
  return meta.length > 0 ? `${name} (${meta.join(' · ')})` : name;
}

/** Returns a safe http(s) PR URL for an issue, or null if absent/invalid. */
export function getSafePrUrl(issue) {
  const raw = issue && typeof issue.pr_url === 'string' ? issue.pr_url.trim() : '';
  if (!raw) return null;
  if (/^https?:\/\//i.test(raw)) return raw;
  return null;
}

export function formatPrLabel(issue) {
  const num = issue && issue.pr_number != null ? Number(issue.pr_number) : NaN;
  return Number.isFinite(num) && num > 0 ? `PR #${Math.trunc(num)}` : 'PR';
}
