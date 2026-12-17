import React from 'react';

/** `.ti-form-group` wrapper with label. `children` is the control. */
export function FormField({ id, label, children, style }) {
  return (
    <div className="ti-form-group" style={style}>
      <label className="ti-form-label" htmlFor={id}>
        {label}
      </label>
      {children}
    </div>
  );
}

/** `.ti-checkbox-label` controlled checkbox. `children` is the label text. */
export function Checkbox({ id, checked, onChange, children, style }) {
  return (
    <label className="ti-checkbox-label" style={style}>
      <input type="checkbox" id={id} checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>{children}</span>
    </label>
  );
}

const MODEL_IDS = [
  'gemini-3.8-flash-high',
  'gemini-3.8-flash',
  'gemini-3.5-flash',
  'gemini-3.5-pro',
  'claude-sonnet-4-6',
  'claude-opus-4-6',
  'flash_lite',
  'flash',
  'pro',
];

/** Shared datalist referenced by `list="knownModelIds"` inputs (always mounted by Dock). */
export function KnownModelIds() {
  return (
    <datalist id="knownModelIds">
      {MODEL_IDS.map((m) => (
        <option key={m} value={m} />
      ))}
    </datalist>
  );
}
