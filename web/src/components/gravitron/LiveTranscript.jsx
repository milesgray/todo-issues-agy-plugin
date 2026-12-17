import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { renderMarkdown } from './markdown.js';

function formatTime(r) {
  if (r && r.timestamp) {
    return new Date(r.timestamp * 1000).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }
  return '';
}

function basename(p) {
  if (!p) return '';
  const parts = String(p).replace(/\\/g, '/').split('/').filter(Boolean);
  return parts.length ? parts[parts.length - 1] : String(p);
}

function extractTestHighlight(text) {
  const str = String(text || '');
  const mJest = str.match(/Test Suites:\s*([^\n]+?)(?:\s+Snapshots:|\s+Time:|\n|$)/i);
  if (mJest) return `Test Suites: ${mJest[1].trim()}`;
  const mPytest = str.match(/(\d+\s+passed(?:,\s*\d+\s+\w+)*\s+in\s+[\d.]+s)/i);
  if (mPytest) return mPytest[1].trim();
  const mCommit = str.match(/(\[[\w/.-]+\s+[a-f0-9]{7,}\]\s+[^\n]{1,90})/);
  if (mCommit) return mCommit[1].trim();
  const mPr = str.match(/(https:\/\/github\.com\/[^\s]+\/pull\/\d+)/);
  if (mPr) return mPr[1];
  return '';
}

function cleanBoilerplate(raw) {
  let body = String(raw || '').replace(/\r\n/g, '\n').trim();
  body = body.replace(/^(?:(?:Created At|Completed At):\s*[^\n]*\n?)+/gm, '').trim();
  body = body
    .replace(
      /^The tool's output was truncated due to being too long\.[^\n]*\n+(?:Here is a preview[^\n]*\n+)?/i,
      ''
    )
    .trim();
  return body;
}

function parseUserInput(raw) {
  let text = String(raw || '').trim();
  const reqMatch = text.match(/<USER_REQUEST>\s*([\s\S]*?)\s*<\/USER_REQUEST>/i);
  if (reqMatch) {
    text = reqMatch[1].trim();
  } else {
    text = text.replace(/<ADDITIONAL_METADATA>[\s\S]*$/i, '').trim();
  }
  return text;
}

function parseSystemMessage(raw) {
  const text = String(raw || '').trim();
  const innerMatch = text.match(/<SYSTEM_MESSAGE>\s*([\s\S]*?)\s*<\/SYSTEM_MESSAGE>/i);
  const inner = (innerMatch ? innerMatch[1] : text).trim();

  if (/^Reminder:\s*work efficiently/i.test(inner)) {
    return {
      kind: 'noise',
      icon: 'ℹ️',
      label: 'System Reminder',
      summary: 'Efficiency reminder',
      body: inner,
      tone: 'slate',
    };
  }

  const taskDone = inner.match(/Task id\s+"[^"]*\/(task-\d+)"\s+finished with result:([\s\S]*)/i);
  if (taskDone) {
    const taskId = taskDone[1];
    const rest = taskDone[2].trim();
    const exitMatch = rest.match(/Command exited with code\s+(\d+)/i);
    const exitCode = exitMatch ? Number(exitMatch[1]) : 0;
    const highlight = extractTestHighlight(rest);
    return {
      kind: 'task_done',
      icon: exitCode === 0 ? '✅' : '❌',
      label: `Task ${taskId} Finished`,
      summary: `exit ${exitCode}${highlight ? ` · ${highlight}` : ''}`,
      body: rest,
      tone: exitCode === 0 ? 'emerald' : 'rose',
    };
  }

  const contentMatch = inner.match(/content=([\s\S]+)$/);
  const cleanBody = contentMatch ? contentMatch[1].trim() : inner;
  const firstLine = cleanBody.split('\n').find((l) => l.trim()) || 'System notification';
  return {
    kind: 'system',
    icon: '📩',
    label: 'System Message',
    summary: firstLine.slice(0, 120),
    body: cleanBody,
    tone: 'slate',
  };
}

function parseGenericOutput(raw, prevToolHint) {
  const body = cleanBoilerplate(raw);
  const lines = body.split('\n');
  const firstLine = (lines.find((l) => l.trim()) || '').trim();

  const readMatch = firstLine.match(/^Showing lines\s+(\d+-\d+)\s+of\s+(\d+)/i);
  if (readMatch) {
    const fileHint = prevToolHint ? `${prevToolHint} · ` : '';
    return {
      icon: '📄',
      label: 'Read File',
      summary: `${fileHint}lines ${readMatch[1]} of ${readMatch[2]}`,
      body,
      tone: 'slate',
    };
  }

  const cmdMatch = firstLine.match(/^Command exited with code\s+(\d+)/i);
  if (cmdMatch) {
    const code = Number(cmdMatch[1]);
    const highlight = extractTestHighlight(body);
    const cmdHint = prevToolHint ? `${prevToolHint} · ` : '';
    return {
      icon: code === 0 ? '✓' : '✗',
      label: `Command (exit ${code})`,
      summary: `${cmdHint}${highlight || (code === 0 ? 'Succeeded' : 'Failed')}`,
      body,
      tone: code === 0 ? 'emerald' : 'rose',
    };
  }

  const bgMatch = firstLine.match(/background task with task id:\s*[^\s/]+\/(task-\d+)/i);
  if (bgMatch) {
    const highlight = extractTestHighlight(body);
    return {
      icon: '⏳',
      label: `Background ${bgMatch[1]}`,
      summary: `${prevToolHint ? `${prevToolHint} · ` : ''}${highlight || 'Running in background'}`,
      body,
      tone: 'cyan',
    };
  }

  const statusMatch = body.match(/Task:\s*[^\s/]+\/(task-\d+)[\s\S]*?Status:\s*(\w+)/i);
  if (statusMatch) {
    const highlight = extractTestHighlight(body);
    const progMatch = body.match(/Last progress:\s*([^\n]+)/i);
    const summaryParts = [statusMatch[2]];
    if (highlight) summaryParts.push(highlight);
    else if (progMatch) summaryParts.push(`progress ${progMatch[1].trim()}`);
    return {
      icon: '🔄',
      label: `Task ${statusMatch[1]}`,
      summary: summaryParts.join(' · '),
      body,
      tone: statusMatch[2].toUpperCase() === 'RUNNING' ? 'cyan' : 'emerald',
    };
  }

  const cancelMatch = firstLine.match(/Task\s+"[^"]*\/(task-\d+)"\s+cancelled/i);
  if (cancelMatch) {
    return {
      icon: '⏹',
      label: `Task ${cancelMatch[1]}`,
      summary: 'Cancelled',
      body,
      tone: 'amber',
    };
  }

  const editMatch = firstLine.match(/^Made\s+(\d+)\s+replacement(?:s)?\s+in\s+([^\s]+)/i);
  if (editMatch) {
    return {
      icon: '✏️',
      label: 'Edited File',
      summary: `${basename(editMatch[2])} (${editMatch[1]} edit${editMatch[1] === '1' ? '' : 's'})`,
      body,
      tone: 'indigo',
    };
  }

  if (/^Created file\.?/i.test(firstLine)) {
    return {
      icon: '📝',
      label: 'Created File',
      summary: prevToolHint || 'File written',
      body,
      tone: 'emerald',
    };
  }

  return {
    icon: '🔧',
    label: prevToolHint ? `Tool · ${prevToolHint}` : 'Tool Output',
    summary: firstLine.slice(0, 120) || '(empty output)',
    body,
    tone: 'slate',
  };
}

function summarizeToolCall(tc) {
  const name = (tc && (tc.name || tc.tool_name)) || 'tool';
  const args = tc && tc.arguments && typeof tc.arguments === 'object' ? tc.arguments : {};
  if (name === 'read_file' || name === 'edit_file' || name === 'write_file') {
    const base = basename(args.Path || args.path || '');
    return {
      icon: name === 'read_file' ? '📄' : name === 'edit_file' ? '✏️' : '📝',
      label: name,
      detail: base || '',
    };
  }
  if (name === 'run_command') {
    const sum = args.toolSummary || (args.CommandLine ? String(args.CommandLine).slice(0, 64) : '');
    return { icon: '⚡', label: 'run_command', detail: sum };
  }
  if (name === 'invoke_subagent') {
    return { icon: '🤖', label: 'subagent', detail: args.Role || args.TypeName || '' };
  }
  if (name === 'manage_task') {
    return {
      icon: '🔄',
      label: 'manage_task',
      detail: `${args.Action || ''} ${args.TaskId ? args.TaskId.split('/').pop() : ''}`.trim(),
    };
  }
  return { icon: '🔧', label: name, detail: '' };
}

export default function LiveTranscript({
  records: propRecords,
  viewMode: initialViewMode = 'parsed',
  filters: initialFilters = null,
  autoScroll: initialAutoScroll = true,
  emptyText = 'No transcript steps recorded yet.',
  filteredEmptyText = 'No steps match the current filters.',
  openFileEndpoint = '/api/open-file',
  conversationId = null,
  endpoint = null,
  limit = 200,
  preferFull = false,
  pollIntervalMs = 0,
  fetchOnInit = true,
  onRecords = null,
  onError = null,
}) {
  const [polledRecords, setPolledRecords] = useState([]);
  const [viewMode, setViewMode] = useState(initialViewMode === 'raw' ? 'raw' : 'parsed');
  const [filters, setFilters] = useState(() => ({
    messages: true,
    tools: true,
    thinking: false,
    system: false,
    ...(initialFilters || {}),
  }));
  const [autoScroll, setAutoScroll] = useState(Boolean(initialAutoScroll));
  const [copied, setCopied] = useState(false);

  const viewportRef = useRef(null);
  const copyTimerRef = useRef(null);
  const destroyedRef = useRef(false);
  const onRecordsRef = useRef(onRecords);
  const onErrorRef = useRef(onError);
  onRecordsRef.current = onRecords;
  onErrorRef.current = onError;

  const isPollingMode = Boolean(conversationId || endpoint);
  const records = useMemo(() => {
    if (Array.isArray(propRecords)) return propRecords;
    return isPollingMode ? polledRecords : [];
  }, [propRecords, isPollingMode, polledRecords]);

  const resolveEndpoint = useCallback(
    (cid) => {
      if (typeof endpoint === 'function') return endpoint(cid);
      if (typeof endpoint === 'string' && endpoint) return endpoint;
      const encoded = encodeURIComponent(cid);
      const fullFlag = preferFull ? '&prefer_full=true' : '';
      return `/api/transcripts/${encoded}?limit=${Number(limit) > 0 ? Number(limit) : 200}${fullFlag}`;
    },
    [endpoint, limit, preferFull]
  );

  const refresh = useCallback(async () => {
    if (destroyedRef.current || (!conversationId && !endpoint)) return null;
    try {
      const url = resolveEndpoint(conversationId || '');
      const resp = await fetch(url, { headers: { Accept: 'application/json' } });
      if (!resp.ok) throw new Error(`Transcript fetch failed (HTTP ${resp.status})`);
      const data = await resp.json();
      const nextRecords = Array.isArray(data)
        ? data
        : data && Array.isArray(data.records)
          ? data.records
          : [];
      if (!destroyedRef.current) {
        setPolledRecords(nextRecords);
        onRecordsRef.current?.(nextRecords, data);
      }
      return data;
    } catch (err) {
      if (!destroyedRef.current) {
        onErrorRef.current?.(err);
      }
      return null;
    }
  }, [conversationId, endpoint, resolveEndpoint]);

  useEffect(() => {
    destroyedRef.current = false;
    if (!conversationId && !endpoint) return () => { destroyedRef.current = true; };

    setPolledRecords([]);
    const interval = Number(pollIntervalMs) > 0 ? Number(pollIntervalMs) : 0;
    if (interval > 0) {
      refresh();
      const timer = setInterval(refresh, interval);
      return () => {
        destroyedRef.current = true;
        clearInterval(timer);
      };
    }
    if (fetchOnInit && !(Array.isArray(propRecords) && propRecords.length > 0)) {
      refresh();
    }
    return () => {
      destroyedRef.current = true;
    };
  }, [conversationId, endpoint, pollIntervalMs, fetchOnInit, refresh]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (autoScroll && viewportRef.current) {
      viewportRef.current.scrollTop = viewportRef.current.scrollHeight;
    }
  }, [records, viewMode, filters, autoScroll]);

  useEffect(
    () => () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    },
    []
  );

  const handleCopy = () => {
    const raw = records.map((r) => JSON.stringify(r)).join('\n');
    navigator.clipboard?.writeText(raw);
    setCopied(true);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => setCopied(false), 1400);
  };

  const renderedItems = useMemo(() => {
    if (!records.length || viewMode === 'raw') return null;

    const pendingToolHints = [];
    const items = [];

    for (let idx = 0; idx < records.length; idx++) {
      const r = records[idx];
      const type = String(r.type || '').toUpperCase();
      const source = String(r.source || '').toUpperCase();
      const ts = formatTime(r);
      const key = `${r.step_index ?? idx}-${idx}`;

      if (source.includes('USER') || type === 'USER_INPUT') {
        if (!filters.messages) continue;
        const cleanPrompt = parseUserInput(r.content);
        const html = renderMarkdown(cleanPrompt, { openFileEndpoint });
        items.push(
          <div key={key} className="gv-tr-msg gv-tr-user">
            <div className="gv-tr-msg-head">
              <span className="gv-tr-badge gv-badge-user">USER</span>
              <span className="gv-tr-ts">
                #{r.step_index} · {ts}
              </span>
            </div>
            <div className="gv-tr-msg-body gv-markdown" dangerouslySetInnerHTML={{ __html: html }} />
          </div>
        );
        continue;
      }

      if (source === 'SYSTEM' || type === 'SYSTEM_MESSAGE') {
        const parsed = parseSystemMessage(r.content);
        if (parsed.kind === 'noise' && !filters.system) continue;
        if (parsed.kind !== 'task_done' && !filters.system) continue;
        if (parsed.kind === 'task_done' && !filters.tools && !filters.system) continue;
        items.push(
          <details key={key} className={`gv-tr-tool gv-tone-${parsed.tone}`}>
            <summary className="gv-tr-tool-summary">
              <span className="gv-tr-tool-icon">{parsed.icon}</span>
              <span className="gv-tr-tool-label">{parsed.label}</span>
              <span className="gv-tr-tool-desc">{parsed.summary}</span>
              <span className="gv-tr-ts">
                #{r.step_index} · {ts}
              </span>
            </summary>
            <pre className="gv-tr-pre">{parsed.body}</pre>
          </details>
        );
        continue;
      }

      if (type === 'GENERIC') {
        const hint = pendingToolHints.length ? pendingToolHints.shift() : '';
        if (!filters.tools) continue;
        const parsed = parseGenericOutput(r.content, hint);
        items.push(
          <details key={key} className={`gv-tr-tool gv-tone-${parsed.tone}`}>
            <summary className="gv-tr-tool-summary">
              <span className="gv-tr-tool-icon">{parsed.icon}</span>
              <span className="gv-tr-tool-label">{parsed.label}</span>
              <span className="gv-tr-tool-desc">{parsed.summary}</span>
              <span className="gv-tr-ts">
                #{r.step_index} · {ts}
              </span>
            </summary>
            <pre className="gv-tr-pre">{parsed.body}</pre>
          </details>
        );
        continue;
      }

      const tcs = Array.isArray(r.tool_calls) ? r.tool_calls : [];
      for (const tc of tcs) {
        const sum = summarizeToolCall(tc);
        pendingToolHints.push(sum.detail || sum.label);
      }

      const hasText = Boolean(r.content && String(r.content).trim());
      const hasThinking = Boolean(r.thinking && String(r.thinking).trim());
      const showText = filters.messages && hasText;
      const showTools = filters.tools && tcs.length > 0;
      const showThinking = filters.thinking && hasThinking;

      if (!showText && !showTools && !showThinking) continue;

      items.push(
        <div key={key} className="gv-tr-msg gv-tr-agent">
          <div className="gv-tr-msg-head">
            <div className="gv-tr-badge-group">
              <span className="gv-tr-badge gv-badge-agent">AGENT</span>
              {String(r.status || '').toUpperCase() === 'ERROR' && (
                <span className="gv-tr-badge gv-badge-error">ERROR</span>
              )}
            </div>
            <span className="gv-tr-ts">
              #{r.step_index} · {ts}
            </span>
          </div>
          {showThinking && (
            <details className="gv-tr-thinking">
              <summary>🧠 Reasoning Trace</summary>
              <pre className="gv-tr-pre">{r.thinking}</pre>
            </details>
          )}
          {showTools && (
            <div className="gv-tr-call-chips">
              {tcs.map((tc, tIdx) => {
                const s = summarizeToolCall(tc);
                return (
                  <span
                    key={tIdx}
                    className="gv-tr-call-chip"
                    title={JSON.stringify(tc.arguments || {}, null, 2)}
                  >
                    {s.icon} <strong>{s.label}</strong>
                    {s.detail ? ` · ${s.detail}` : ''}
                  </span>
                );
              })}
            </div>
          )}
          {showText && (
            <div
              className="gv-tr-msg-body gv-markdown"
              dangerouslySetInnerHTML={{
                __html: renderMarkdown(r.content, { openFileEndpoint }),
              }}
            />
          )}
        </div>
      );
    }

    return items;
  }, [records, viewMode, filters, openFileEndpoint]);

  const toggleFilter = (key) => (e) => {
    const checked = e.target.checked;
    setFilters((prev) => ({ ...prev, [key]: checked }));
  };

  return (
    <div className="gv-tr-shell">
      <div className="gv-tr-toolbar">
        <div className="gv-tr-toolbar-left">
          <div className="gv-tr-segmented" data-gv-role="mode-switch">
            <button
              type="button"
              className={`gv-tr-seg-btn ${viewMode === 'parsed' ? 'active' : ''}`}
              data-mode="parsed"
              onClick={() => setViewMode('parsed')}
            >
              Parsed
            </button>
            <button
              type="button"
              className={`gv-tr-seg-btn ${viewMode === 'raw' ? 'active' : ''}`}
              data-mode="raw"
              onClick={() => setViewMode('raw')}
            >
              Raw JSONL
            </button>
          </div>
          <label className="gv-tr-check">
            <input
              type="checkbox"
              data-gv-role="chk-messages"
              checked={filters.messages}
              onChange={toggleFilter('messages')}
            />
            <span>Messages</span>
          </label>
          <label className="gv-tr-check">
            <input
              type="checkbox"
              data-gv-role="chk-tools"
              checked={filters.tools}
              onChange={toggleFilter('tools')}
            />
            <span>Tools &amp; Outputs</span>
          </label>
          <label className="gv-tr-check">
            <input
              type="checkbox"
              data-gv-role="chk-thinking"
              checked={filters.thinking}
              onChange={toggleFilter('thinking')}
            />
            <span>Thinking</span>
          </label>
          <label className="gv-tr-check">
            <input
              type="checkbox"
              data-gv-role="chk-system"
              checked={filters.system}
              onChange={toggleFilter('system')}
            />
            <span>System</span>
          </label>
        </div>
        <div className="gv-tr-toolbar-right">
          <span className="gv-tr-count" data-gv-role="step-count">
            {records.length} steps
          </span>
          <label className="gv-tr-check">
            <input
              type="checkbox"
              data-gv-role="chk-autoscroll"
              checked={autoScroll}
              onChange={(e) => setAutoScroll(e.target.checked)}
            />
            <span>Auto-Scroll</span>
          </label>
          <button type="button" className="gv-tr-btn" data-gv-role="btn-copy" onClick={handleCopy}>
            {copied ? 'Copied!' : 'Copy JSONL'}
          </button>
        </div>
      </div>
      <div className="gv-tr-viewport" data-gv-role="viewport" ref={viewportRef}>
        {!records.length ? (
          <div className="gv-tr-empty">{emptyText}</div>
        ) : viewMode === 'raw' ? (
          <pre className="gv-tr-raw">{records.map((r) => JSON.stringify(r)).join('\n')}</pre>
        ) : renderedItems && renderedItems.length ? (
          renderedItems
        ) : (
          <div className="gv-tr-empty">{filteredEmptyText}</div>
        )}
      </div>
    </div>
  );
}
