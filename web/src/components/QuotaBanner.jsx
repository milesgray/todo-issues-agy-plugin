import React, { useEffect, useRef } from 'react';
import { useApp } from '../store/AppContext.jsx';
import { API_BASE } from '../lib/constants.js';

export default function QuotaBanner() {
  const { state, actions, api } = useApp();
  const quota = state.pluginStatus?.state?.quota_pause;
  const paused = Boolean(quota && quota.paused);
  const wasPaused = useRef(false);

  let detail = 'Autonomous and queued dispatches are paused to prevent wasted retries.';
  if (paused) {
    const parts = [];
    if (quota.affected_issue_id) parts.push(`Issue ${quota.affected_issue_id} preserved in Ready`);
    if (quota.reset_hint) parts.push(`Reset hint: ${quota.reset_hint}`);
    if (quota.reason) parts.push(quota.reason);
    detail = parts.join(' · ') || 'Model quota limit reached.';
  }

  useEffect(() => {
    if (paused && !wasPaused.current) {
      wasPaused.current = true;
      actions.showToast('⚠ Model quota exhausted — execution paused automatically', true);
      if ('Notification' in window && Notification.permission === 'granted') {
        try {
          new Notification('Todo Issues — Quota Exhausted', { body: detail.slice(0, 160) });
        } catch (_) { /* ignore */ }
      }
    } else if (!paused) {
      wasPaused.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paused]);

  const resume = async () => {
    try {
      await api(`${API_BASE}/quota/resume`, { method: 'POST' });
      actions.showToast('Execution resumed after quota pause');
      await actions.refreshAll();
    } catch (err) {
      actions.showToast(err.message, true);
    }
  };

  return (
    <div className={`ti-quota-banner${paused ? '' : ' hidden'}`} id="quotaAlertBanner" role="alert">
      <div className="ti-quota-banner-left">
        <span className="ti-quota-icon">⚠</span>
        <div className="ti-quota-copy">
          <div className="ti-quota-title">Execution Paused — Model Quota Exhausted</div>
          <div className="ti-quota-detail" id="quotaAlertDetail">{detail}</div>
        </div>
      </div>
      <div className="ti-quota-actions">
        <button type="button" className="ti-btn ti-btn-primary ti-btn-sm" id="btnResumeQuota" onClick={resume}>
          <span>▶ Resume Execution</span>
        </button>
      </div>
    </div>
  );
}
