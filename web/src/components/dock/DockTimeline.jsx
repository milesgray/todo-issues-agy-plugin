import React from 'react';

export function EventsList({ events }) {
  if (!events.length) return <div className="ti-empty-col">No events recorded yet.</div>;
  return (
    <>
      {events
        .slice()
        .reverse()
        .map((ev, i) => (
          <div className="ti-timeline-item" key={ev.id ?? `${ev.created_at}-${i}`}>
            <div className="ti-timeline-head">
              <span className="ti-timeline-type">{ev.event_type}</span>
              <span>{ev.created_at ? new Date(ev.created_at).toLocaleTimeString() : ''}</span>
            </div>
            <div>{ev.message}</div>
          </div>
        ))}
    </>
  );
}

export function RunsList({ runs }) {
  if (!runs.length) return <div className="ti-empty-col">No workflow runs executed yet.</div>;
  return (
    <>
      {runs.map((r, i) => (
        <div className="ti-timeline-item" key={r.id ?? i}>
          <div className="ti-timeline-head">
            <span className="ti-timeline-type">
              {`${r.id} · stage:${r.stage} · ${String(r.status || '').toUpperCase()}`}
            </span>
            <span>{r.started_at ? new Date(r.started_at).toLocaleString() : ''}</span>
          </div>
          <div className="mono" style={{ fontSize: '11px', color: 'var(--ti-text-secondary)' }}>
            {`model=${r.model_tier} | stop_phase=${r.stop_phase} | steps=${r.last_step_index >= 0 ? r.last_step_index : 0}`}
            {r.conversation_id ? ` | conv=${r.conversation_id.slice(0, 8)}` : ''}
          </div>
          {r.error_message ? (
            <div style={{ color: 'var(--ti-accent-rose)', marginTop: '4px' }}>{r.error_message}</div>
          ) : null}
        </div>
      ))}
    </>
  );
}
