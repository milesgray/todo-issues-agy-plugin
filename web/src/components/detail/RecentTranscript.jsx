import React, { useEffect, useMemo, useState } from 'react';
import { LiveTranscript, renderMarkdown } from '@gravitron-ui';

const ALL_FILTERS = {
  messages: true,
  tools: true,
  thinking: true,
  system: true,
};

function isUserRecord(record) {
  const type = String(record?.type || '').toUpperCase();
  const source = String(record?.source || '').toUpperCase();
  return source.includes('USER') || type === 'USER_INPUT';
}

function isSystemRecord(record) {
  const type = String(record?.type || '').toUpperCase();
  const source = String(record?.source || '').toUpperCase();
  return source === 'SYSTEM' || type === 'SYSTEM_MESSAGE';
}

function isGenericRecord(record) {
  return String(record?.type || '').toUpperCase() === 'GENERIC';
}

function isRenderableModelOutput(record) {
  if (!record || isUserRecord(record) || isSystemRecord(record) || isGenericRecord(record)) {
    return false;
  }
  const hasText = Boolean(record.content && String(record.content).trim());
  const hasThinking = Boolean(record.thinking && String(record.thinking).trim());
  const hasTools = Array.isArray(record.tool_calls) && record.tool_calls.length > 0;
  return hasText || hasThinking || hasTools;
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

function formatRecordTime(r) {
  if (r && r.timestamp) {
    return new Date(r.timestamp * 1000).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  }
  return '';
}

/**
 * Splits transcript records into:
 *   - userRecord: the most recent USER message sent to the model (or null)
 *   - outputRecords: the most recent `maxModelOutputs` model outputs plus any
 *     intermediate tool outputs / system messages from that point onward
 *     (excluding USER records, which are pinned above).
 */
export function selectRecentTranscriptParts(records, maxModelOutputs = 3) {
  if (!Array.isArray(records) || records.length === 0) {
    return { userRecord: null, outputRecords: [] };
  }

  let lastUserIdx = -1;
  const modelIndices = [];

  for (let i = 0; i < records.length; i++) {
    const rec = records[i];
    if (isUserRecord(rec)) {
      lastUserIdx = i;
    } else if (isRenderableModelOutput(rec)) {
      modelIndices.push(i);
    }
  }

  const userRecord = lastUserIdx >= 0 ? records[lastUserIdx] : null;

  if (modelIndices.length === 0) {
    const nonUser = records.filter((r) => !isUserRecord(r));
    return { userRecord, outputRecords: nonUser.slice(-maxModelOutputs) };
  }

  const startIdx = modelIndices[Math.max(0, modelIndices.length - maxModelOutputs)];
  const outputRecords = records.slice(startIdx).filter((r) => !isUserRecord(r));
  return { userRecord, outputRecords };
}

/**
 * Renders the pinned, collapsible latest message sent to the model above
 * the most recent 3 model outputs using LiveTranscript with all filters enabled.
 */
export default function RecentTranscript({ issue, records }) {
  const [userCollapsed, setUserCollapsed] = useState(false);
  const issueId = issue ? issue.id : null;

  useEffect(() => {
    setUserCollapsed(false);
  }, [issueId]);

  const hasRecords = Array.isArray(records) && records.length > 0;
  const { userRecord, outputRecords } = useMemo(
    () => selectRecentTranscriptParts(records, 3),
    [records]
  );

  const userPromptText = useMemo(
    () => (userRecord ? parseUserInput(userRecord.content) : ''),
    [userRecord]
  );
  const userPromptHtml = useMemo(
    () => (userPromptText ? renderMarkdown(userPromptText, { openFileEndpoint: '/api/open-file' }) : ''),
    [userPromptText]
  );
  const userPreview = useMemo(() => {
    if (!userPromptText) return '';
    const firstLine = userPromptText.split('\n').find((l) => l.trim()) || '';
    return firstLine.trim().slice(0, 120);
  }, [userPromptText]);

  if (!issue || (!issue.conversation_id && !hasRecords)) {
    return null;
  }

  return (
    <div className="ti-recent-transcript-box" id="drawerRecentTranscriptBox">
      <div className="ti-recent-transcript-head">
        <div className="ti-recent-transcript-title">
          <span className="ti-meta-label">RECENT TRANSCRIPT (LATEST 3 TURNS)</span>
          {issue.conversation_id ? (
            <span className="ti-recent-transcript-cid mono" id="drawerRecentTranscriptCid">
              main · {issue.conversation_id.slice(0, 12)}…
            </span>
          ) : null}
        </div>
      </div>

      {userRecord ? (
        <div className="ti-recent-transcript-pinned" id="drawerRecentTranscriptPinnedUser">
          <div className="gv-tr-msg gv-tr-user ti-pinned-user-card">
            <button
              type="button"
              className="ti-pinned-user-toggle"
              id="btnTogglePinnedUserPrompt"
              aria-expanded={!userCollapsed}
              onClick={() => setUserCollapsed((c) => !c)}
            >
              <span className="ti-pinned-user-chevron">{userCollapsed ? '▶' : '▼'}</span>
              <span className="gv-tr-badge gv-badge-user">USER</span>
              <span className="ti-pinned-user-label">Message to Model</span>
              {userCollapsed && userPreview ? (
                <span className="ti-pinned-user-preview mono">{userPreview}</span>
              ) : null}
              <span className="gv-tr-ts">
                #{userRecord.step_index} · {formatRecordTime(userRecord)}
              </span>
            </button>
            {!userCollapsed ? (
              <div
                className="gv-tr-msg-body gv-markdown ti-pinned-user-body"
                id="drawerRecentTranscriptPinnedBody"
                dangerouslySetInnerHTML={{ __html: userPromptHtml }}
              />
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="ti-recent-transcript-body" id="drawerRecentTranscriptBody">
        <LiveTranscript
          key={issue.id}
          records={outputRecords}
          filters={ALL_FILTERS}
          openFileEndpoint="/api/open-file"
          emptyText="No model outputs recorded yet."
          autoScroll={true}
        />
      </div>
    </div>
  );
}
