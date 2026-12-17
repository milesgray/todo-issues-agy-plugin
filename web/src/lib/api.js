function getSidecarToken() {
  if (typeof window === 'undefined') return '';
  const injected = window.__ANTIGRAVITY_SIDECAR_CONFIG__?.token;
  if (typeof injected === 'string' && injected) return injected;
  try {
    const rawSearch = window.__ANTIGRAVITY_SIDECAR_SEARCH__ || window.location?.search || '';
    const params = new URLSearchParams(rawSearch.startsWith('?') ? rawSearch : `?${rawSearch}`);
    return params.get('token') || '';
  } catch (_) {
    return '';
  }
}

/** fetch wrapper: JSON in/out, attaches X-Sidecar-Token when present, throws Error(detail) on non-2xx. */
export async function apiFetch(path, options = {}) {
  const token = getSidecarToken();
  const opts = { headers: { 'Content-Type': 'application/json' }, ...options };
  if (token) {
    opts.headers = { ...opts.headers, 'X-Sidecar-Token': token };
  }
  const res = await fetch(path, opts);
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    data = null;
  }
  if (!res.ok) {
    throw new Error((data && (data.detail || data.message)) || `HTTP ${res.status}`);
  }
  return data;
}
