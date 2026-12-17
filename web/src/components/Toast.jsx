import React from 'react';
import { useApp } from '../store/AppContext.jsx';

export default function Toast() {
  const { state } = useApp();
  const t = state.toast;
  return (
    <div
      id="toastBanner"
      className={`ti-toast${t ? '' : ' hidden'}`}
      style={t ? { borderColor: t.isError ? 'var(--ti-accent-rose)' : 'var(--ti-border-glow)' } : undefined}
    >
      {t ? t.msg : ''}
    </div>
  );
}
