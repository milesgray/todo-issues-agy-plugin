import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { closeFileLinkTooltip } from '@gravitron-ui';
import { apiFetch } from '../lib/api.js';
import {
  ALLOWED_PAGE_SIZES,
  API_BASE,
  DEFAULT_PAGE_SIZE,
  KANBAN_COLUMNS,
  KANBAN_KEYS,
  PAGE_SIZE_STORAGE_KEY,
  PLUGIN_SLUG,
} from '../lib/constants.js';
import { isIssueActiveForTokens } from '../lib/format.js';

/**
 * Central app store (React context). Components read `useApp()`:
 *   state  – see initialState() below
 *   actions – stable functions (see `actions` object at bottom of provider)
 *
 * Modal visibility lives in `state.ui`:
 *   ui.detailOpen: boolean
 *   ui.issueForm:  null | { mode: 'create' | 'edit', issue?: Issue }
 *   ui.configOpen: boolean
 *   ui.diagram:    null | any payload passed to actions.openDiagram(payload)
 */

function loadInitialPageSize() {
  try {
    const saved = parseInt(window.localStorage.getItem(PAGE_SIZE_STORAGE_KEY) || '', 10);
    if (ALLOWED_PAGE_SIZES.includes(saved)) return saved;
  } catch (_) {
    /* storage unavailable */
  }
  return DEFAULT_PAGE_SIZE;
}

const slice = (limit) => ({ items: [], total: 0, limit, hasMore: false, loadingMore: false });

function initialState() {
  const ps = loadInitialPageSize();
  return {
    pageSize: ps,
    kanban: Object.fromEntries(KANBAN_KEYS.map((k) => [k, slice(ps)])),
    list: slice(ps),
    counts: {},
    activeProject: '',
    knownProjects: [],
    allProjects: false,
    searchQuery: '',
    priorityFilter: '',
    viewMode:
      typeof window !== 'undefined' && window.innerWidth > 0 && window.innerWidth < 720
        ? 'list'
        : 'kanban', // 'kanban' | 'list'
    selectedIssueId: null,
    selectedDetail: null, // GET /issues/:id  ({ issue, ... })
    selectedTranscript: null, // GET /issues/:id/transcript
    pluginStatus: null,
    config: null,
    daemonRunning: false,
    daemonPid: null,
    runtimeWebUrl: '',
    isSidecarPanel:
      typeof window !== 'undefined' && Boolean(window.sidecar && window.parent !== window),
    toast: null, // { id, msg, isError }
    ui: { detailOpen: false, issueForm: null, configOpen: false, diagram: null },
  };
}

const AppContext = createContext(null);

export function useApp() {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used inside <AppProvider>');
  return ctx;
}

function patchIssueEverywhere(state, issueId, mutate) {
  const apply = (items) => items.map((i) => (i.id === issueId ? mutate(i) : i));
  const kanban = {};
  for (const k of KANBAN_KEYS) kanban[k] = { ...state.kanban[k], items: apply(state.kanban[k].items) };
  const next = { ...state, kanban, list: { ...state.list, items: apply(state.list.items) } };
  if (state.selectedDetail?.issue?.id === issueId) {
    next.selectedDetail = { ...state.selectedDetail, issue: mutate(state.selectedDetail.issue) };
  }
  return next;
}

export function getLoadedIssues(state) {
  if (state.viewMode === 'kanban') return KANBAN_KEYS.flatMap((k) => state.kanban[k].items);
  return state.list.items;
}

export function AppProvider({ children }) {
  const [state, setState] = useState(initialState);
  const stateRef = useRef(state);
  const reqSeq = useRef(0);
  const detailSeq = useRef(0);
  const toastTimer = useRef(null);
  const liveTokenInFlight = useRef(false);

  /** Synchronous-ish update: patch object or (prev)=>patch. Keeps stateRef current for async code. */
  const update = useCallback((patch) => {
    const prev = stateRef.current;
    const p = typeof patch === 'function' ? patch(prev) : patch;
    stateRef.current = { ...prev, ...p };
    setState(stateRef.current);
  }, []);
  const replace = useCallback((fn) => {
    stateRef.current = fn(stateRef.current);
    setState(stateRef.current);
  }, []);

  // ---- toast -------------------------------------------------------------
  const showToast = useCallback(
    (msg, isError = false) => {
      clearTimeout(toastTimer.current);
      update({ toast: { id: Date.now() + Math.random(), msg, isError } });
      toastTimer.current = setTimeout(() => update({ toast: null }), 3600);
    },
    [update]
  );

  // ---- data loading ------------------------------------------------------
  const buildBaseFilterParams = useCallback(() => {
    const s = stateRef.current;
    const params = new URLSearchParams();
    if (s.allProjects) params.set('all_projects', 'true');
    else if (s.activeProject) params.set('project_path', s.activeProject);
    if (s.priorityFilter) params.set('priority', s.priorityFilter);
    if (s.searchQuery.trim()) params.set('search', s.searchQuery.trim());
    return params;
  }, []);

  const loadIssueDetail = useCallback(
    async (issueId) => {
      const seq = ++detailSeq.current;
      update({ selectedIssueId: issueId });
      try {
        const [detail, transcript] = await Promise.all([
          apiFetch(`${API_BASE}/issues/${encodeURIComponent(issueId)}`),
          apiFetch(`${API_BASE}/issues/${encodeURIComponent(issueId)}/transcript`),
        ]);
        if (seq !== detailSeq.current) return;
        update({ selectedDetail: detail, selectedTranscript: transcript });
      } catch (err) {
        console.warn('Failed loading issue detail:', err);
      }
    },
    [update]
  );

  const refreshStatus = useCallback(async () => {
    try {
      const [runtime, hub] = await Promise.all([
        apiFetch(`${API_BASE}/status`),
        apiFetch(`/api/plugins/${PLUGIN_SLUG}`).catch(() => null),
      ]);
      update((s) => ({
        pluginStatus: runtime,
        config: runtime.config || {},
        activeProject: (runtime.config && runtime.config.active_project) || s.activeProject,
        daemonRunning: Boolean((hub && hub.running) || runtime.daemon_running),
        daemonPid: (hub && hub.pid) || null,
      }));
    } catch (err) {
      console.warn('Status refresh warning:', err);
    }
  }, [update]);

  const refreshIssues = useCallback(async () => {
    const seq = ++reqSeq.current;
    const s0 = stateRef.current;
    const params = buildBaseFilterParams();
    let data;

    if (s0.viewMode === 'kanban') {
      params.set('page_size', String(s0.pageSize));
      for (const k of KANBAN_KEYS) params.set(`${k}_limit`, String(s0.kanban[k].limit));
      data = await apiFetch(`${API_BASE}/issues/board?${params.toString()}`);
      if (seq !== reqSeq.current) return;
      const cols = (data && data.columns) || {};
      replace((s) => {
        const kanban = {};
        for (const k of KANBAN_KEYS) {
          const page = cols[k] || {};
          const items = Array.isArray(page.items) ? page.items : [];
          kanban[k] = {
            ...s.kanban[k],
            items,
            total: Number.isFinite(page.total) ? page.total : items.length,
            hasMore: Boolean(page.has_more),
            loadingMore: false,
          };
        }
        return { ...s, kanban, list: { ...s.list, items: [] } };
      });
    } else {
      params.set('limit', String(s0.list.limit));
      params.set('offset', '0');
      data = await apiFetch(`${API_BASE}/issues?${params.toString()}`);
      if (seq !== reqSeq.current) return;
      const items = Array.isArray(data.issues) ? data.issues : [];
      replace((s) => ({
        ...s,
        list: {
          ...s.list,
          items,
          total: Number.isFinite(data.total) ? data.total : items.length,
          hasMore: Boolean(data.has_more),
          loadingMore: false,
        },
        kanban: Object.fromEntries(KANBAN_KEYS.map((k) => [k, { ...s.kanban[k], items: [] }])),
      }));
    }

    update((s) => ({
      counts: (data && data.counts) || {},
      knownProjects:
        data && Array.isArray(data.projects)
          ? Array.from(new Set([...s.knownProjects, ...data.projects]))
          : s.knownProjects,
      activeProject: s.activeProject || (data && data.active_project) || '',
    }));

    const cur = stateRef.current;
    const loaded = getLoadedIssues(cur);
    if (cur.selectedIssueId) await loadIssueDetail(cur.selectedIssueId);
    else if (loaded.length > 0) await loadIssueDetail(loaded[0].id);
    else update({ selectedDetail: null, selectedTranscript: null });
  }, [buildBaseFilterParams, loadIssueDetail, replace, update]);

  const refreshAll = useCallback(
    () => Promise.all([refreshStatus(), refreshIssues().catch((e) => console.warn(e))]),
    [refreshStatus, refreshIssues]
  );

  const resetPaginationLimits = useCallback(() => {
    replace((s) => ({
      ...s,
      kanban: Object.fromEntries(
        KANBAN_KEYS.map((k) => [k, { ...s.kanban[k], limit: s.pageSize, loadingMore: false }])
      ),
      list: { ...s.list, limit: s.pageSize, loadingMore: false },
    }));
  }, [replace]);

  const loadMoreColumn = useCallback(
    async (colKey) => {
      const meta = KANBAN_COLUMNS[colKey];
      const col = stateRef.current.kanban[colKey];
      if (!meta || !col || col.loadingMore || !col.hasMore) return;
      replace((s) => ({ ...s, kanban: { ...s.kanban, [colKey]: { ...s.kanban[colKey], loadingMore: true } } }));
      try {
        const params = buildBaseFilterParams();
        params.set('statuses', meta.statuses);
        params.set('offset', String(col.items.length));
        params.set('limit', String(stateRef.current.pageSize));
        const data = await apiFetch(`${API_BASE}/issues?${params.toString()}`);
        reqSeq.current += 1; // invalidate in-flight polls
        replace((s) => {
          const cur = s.kanban[colKey];
          const seen = new Set(cur.items.map((x) => x.id));
          const items = [...cur.items, ...(data.issues || []).filter((i) => !seen.has(i.id))];
          const total = Number.isFinite(data.total) ? data.total : items.length;
          return {
            ...s,
            kanban: {
              ...s.kanban,
              [colKey]: {
                ...cur,
                items,
                total,
                limit: Math.max(cur.limit + s.pageSize, items.length),
                hasMore: Boolean(data.has_more) && items.length < total,
              },
            },
          };
        });
      } catch (err) {
        showToast(`Failed to load more ${colKey} issues: ${err.message}`, true);
      } finally {
        replace((s) => ({ ...s, kanban: { ...s.kanban, [colKey]: { ...s.kanban[colKey], loadingMore: false } } }));
      }
    },
    [buildBaseFilterParams, replace, showToast]
  );

  const loadMoreList = useCallback(async () => {
    const cur0 = stateRef.current.list;
    if (cur0.loadingMore || !cur0.hasMore) return;
    replace((s) => ({ ...s, list: { ...s.list, loadingMore: true } }));
    try {
      const params = buildBaseFilterParams();
      params.set('offset', String(cur0.items.length));
      params.set('limit', String(stateRef.current.pageSize));
      const data = await apiFetch(`${API_BASE}/issues?${params.toString()}`);
      reqSeq.current += 1;
      replace((s) => {
        const seen = new Set(s.list.items.map((x) => x.id));
        const items = [...s.list.items, ...(data.issues || []).filter((i) => !seen.has(i.id))];
        const total = Number.isFinite(data.total) ? data.total : items.length;
        return {
          ...s,
          list: {
            ...s.list,
            items,
            total,
            limit: Math.max(s.list.limit + s.pageSize, items.length),
            hasMore: Boolean(data.has_more) && items.length < total,
          },
        };
      });
    } catch (err) {
      showToast(`Failed to load more issues: ${err.message}`, true);
    } finally {
      replace((s) => ({ ...s, list: { ...s.list, loadingMore: false } }));
    }
  }, [buildBaseFilterParams, replace, showToast]);

  // ---- filters / scope ---------------------------------------------------
  const setProject = useCallback(
    async (newProj) => {
      if (!newProj) return;
      try {
        await apiFetch(`${API_BASE}/config`, { method: 'PATCH', body: JSON.stringify({ active_project: newProj }) });
        await apiFetch(`/api/sidecars/${PLUGIN_SLUG}/project`, {
          method: 'POST',
          body: JSON.stringify({ project_path: newProj }),
        }).catch(() => null);
        update({ activeProject: newProj });
        resetPaginationLimits();
        showToast(`Active project switched to ${newProj}`);
        await refreshAll();
      } catch (err) {
        showToast(err.message, true);
      }
    },
    [refreshAll, resetPaginationLimits, showToast, update]
  );

  const setAllProjects = useCallback(
    async (v) => {
      update({ allProjects: Boolean(v) });
      resetPaginationLimits();
      await refreshIssues();
    },
    [refreshIssues, resetPaginationLimits, update]
  );

  const searchTimer = useRef(null);
  const setSearchQuery = useCallback(
    (q) => {
      update({ searchQuery: q });
      clearTimeout(searchTimer.current);
      searchTimer.current = setTimeout(() => {
        resetPaginationLimits();
        refreshIssues();
      }, 200);
    },
    [refreshIssues, resetPaginationLimits, update]
  );

  const setPriorityFilter = useCallback(
    async (p) => {
      update({ priorityFilter: p });
      resetPaginationLimits();
      await refreshIssues();
    },
    [refreshIssues, resetPaginationLimits, update]
  );

  const setPageSize = useCallback(
    async (n) => {
      if (!ALLOWED_PAGE_SIZES.includes(n)) return;
      update({ pageSize: n });
      try {
        window.localStorage.setItem(PAGE_SIZE_STORAGE_KEY, String(n));
      } catch (_) {
        /* ignore */
      }
      resetPaginationLimits();
      await refreshIssues();
    },
    [refreshIssues, resetPaginationLimits, update]
  );

  const setViewMode = useCallback(
    async (mode) => {
      if (mode === stateRef.current.viewMode) return;
      update({ viewMode: mode });
      resetPaginationLimits();
      await refreshIssues();
    },
    [refreshIssues, resetPaginationLimits, update]
  );

  // ---- selection / modals ------------------------------------------------
  const selectIssue = useCallback(
    (id) => {
      if (!id) {
        update({ selectedIssueId: null, selectedDetail: null, selectedTranscript: null });
        return Promise.resolve();
      }
      return loadIssueDetail(id);
    },
    [loadIssueDetail, update]
  );
  const openDetail = useCallback(
    async (id) => {
      if (!id) return;
      update((s) => ({ ui: { ...s.ui, detailOpen: true } }));
      await loadIssueDetail(id);
    },
    [loadIssueDetail, update]
  );
  const closeDetail = useCallback(() => {
    update((s) => ({ ui: { ...s.ui, detailOpen: false } }));
    closeFileLinkTooltip();
  }, [update]);
  const openIssueForm = useCallback(
    (mode, issue) => update((s) => ({ ui: { ...s.ui, issueForm: { mode, issue: issue || null } } })),
    [update]
  );
  const closeIssueForm = useCallback(() => update((s) => ({ ui: { ...s.ui, issueForm: null } })), [update]);
  const openConfig = useCallback(() => update((s) => ({ ui: { ...s.ui, configOpen: true } })), [update]);
  const closeConfig = useCallback(() => update((s) => ({ ui: { ...s.ui, configOpen: false } })), [update]);
  const openDiagram = useCallback((payload = true) => update((s) => ({ ui: { ...s.ui, diagram: payload } })), [update]);
  const closeDiagram = useCallback(() => update((s) => ({ ui: { ...s.ui, diagram: null } })), [update]);

  /** details | start | cancel | retry */
  const quickCardAction = useCallback(
    async (action, issueId) => {
      if (!issueId) return;
      if (action === 'details') return openDetail(issueId);
      try {
        const base = `${API_BASE}/issues/${encodeURIComponent(issueId)}`;
        let res;
        if (action === 'start') {
          res = await apiFetch(`${base}/start`, { method: 'POST', body: JSON.stringify({}) });
          showToast(res.message || `Started ${issueId}`);
        } else if (action === 'cancel') {
          res = await apiFetch(`${base}/cancel`, { method: 'POST' });
          showToast(res.message || `Cancelled ${issueId}`);
        } else if (action === 'retry') {
          res = await apiFetch(`${base}/retry`, { method: 'POST', body: JSON.stringify({ auto_start: false }) });
          showToast(res.message || `Moved ${issueId} to Ready`);
        }
        await refreshAll();
        await loadIssueDetail(issueId);
      } catch (err) {
        showToast(err.message, true);
        await refreshAll();
      }
    },
    [loadIssueDetail, openDetail, refreshAll, showToast]
  );

  const toggleAutoQueue = useCallback(async () => {
    const next = !(stateRef.current.config && stateRef.current.config.auto_queue_enabled);
    try {
      await apiFetch(`${API_BASE}/action`, {
        method: 'POST',
        body: JSON.stringify({ action: 'toggle_auto_queue', payload: { enabled: next } }),
      });
      showToast(`Sequential Auto-Queue ${next ? 'ENABLED' : 'DISABLED'}`);
      await refreshAll();
    } catch (err) {
      showToast(err.message, true);
    }
  }, [refreshAll, showToast]);

  const toggleDaemon = useCallback(
    async (shouldRun) => {
      try {
        const res = await apiFetch(`${API_BASE}/${shouldRun ? 'start' : 'stop'}`, { method: 'POST' });
        showToast(res.message || (shouldRun ? 'Daemon started' : 'Daemon stopped'));
        await refreshAll();
      } catch (err) {
        showToast(`Daemon toggle failed: ${err.message}`, true);
      }
    },
    [refreshAll, showToast]
  );

  // ---- live tokens -------------------------------------------------------
  const applyLiveTokenUpdate = useCallback(
    (item) => {
      if (!item || !item.issue_id || !item.token_usage) return;
      replace((s) =>
        patchIssueEverywhere(s, item.issue_id, (i) => ({
          ...i,
          token_usage: item.token_usage,
          ...(item.status ? { status: item.status } : {}),
          ...(item.diagram_status ? { diagram_status: item.diagram_status } : {}),
        }))
      );
    },
    [replace]
  );

  const hasActiveTokenIssues = useCallback(() => {
    const s = stateRef.current;
    if (getLoadedIssues(s).some(isIssueActiveForTokens)) return true;
    if (s.selectedDetail && isIssueActiveForTokens(s.selectedDetail.issue)) return true;
    return (s.counts.planning || 0) > 0 || (s.counts.implementing || 0) > 0;
  }, []);

  const pollLiveTokens = useCallback(async () => {
    if (liveTokenInFlight.current || !hasActiveTokenIssues()) return;
    liveTokenInFlight.current = true;
    try {
      const s = stateRef.current;
      const params = new URLSearchParams();
      if (s.allProjects) params.set('all_projects', 'true');
      else if (s.activeProject) params.set('project_path', s.activeProject);
      params.set('include_recent_seconds', '15');
      const data = await apiFetch(`${API_BASE}/tokens/live?${params.toString()}`);
      for (const item of (data && data.items) || []) applyLiveTokenUpdate(item);
    } catch (err) {
      console.warn('Live token poll warning:', err);
    } finally {
      liveTokenInFlight.current = false;
    }
  }, [applyLiveTokenUpdate, hasActiveTokenIssues]);

  // ---- lifecycle ---------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    let unsubWorkspace = null;
    const uriToPath = (u) => {
      if (typeof u !== 'string') return '';
      return u.startsWith('file://') ? decodeURIComponent(u.slice(7)) : u;
    };

    if (typeof window !== 'undefined' && window.sidecar) {
      if (typeof window.sidecar.getWorkspaceUris === 'function') {
        window.sidecar
          .getWorkspaceUris()
          .then((uris) => {
            if (cancelled || !Array.isArray(uris)) return;
            const paths = uris.map(uriToPath).filter(Boolean);
            if (paths.length > 0) {
              update((s) => ({
                knownProjects: Array.from(new Set([...paths, ...s.knownProjects])),
                activeProject: s.activeProject || paths[0],
              }));
            }
          })
          .catch(() => {});
      }
      if (typeof window.sidecar.onWorkspaceChange === 'function') {
        unsubWorkspace = window.sidecar.onWorkspaceChange((uris) => {
          if (cancelled || !Array.isArray(uris)) return;
          const paths = uris.map(uriToPath).filter(Boolean);
          if (paths.length > 0) {
            update((s) => ({
              knownProjects: Array.from(new Set([...paths, ...s.knownProjects])),
              activeProject: s.activeProject || paths[0],
            }));
          }
        });
      }
    }

    (async () => {
      try {
        const [projRes, rtRes] = await Promise.all([
          apiFetch(`${API_BASE}/projects`).catch(() => apiFetch('/api/projects')),
          apiFetch(`${API_BASE}/runtime-info`).catch(() => null),
        ]);
        if (!cancelled && projRes && Array.isArray(projRes.projects)) {
          const paths = projRes.projects.map((p) => p.path).filter(Boolean);
          update((s) => ({ knownProjects: Array.from(new Set([...s.knownProjects, ...paths])) }));
        }
        if (!cancelled && rtRes && rtRes.web_url) {
          update({ runtimeWebUrl: rtRes.web_url });
        }
      } catch (_) {
        /* fall back to plugin-reported projects */
      }
      if (!cancelled) await refreshAll();
    })();

    const isHttpOrigin =
      typeof window !== 'undefined' &&
      (window.location.protocol === 'http:' || window.location.protocol === 'https:');
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = window.location.host;
    const sockets = [];
    if (isHttpOrigin && host) {
      try {
        const reload = new WebSocket(`${proto}//${host}/ws/live-reload`);
        reload.onmessage = (ev) => {
          try {
            if (JSON.parse(ev.data).slug === PLUGIN_SLUG) window.location.reload();
          } catch (_) {
            /* ignore */
          }
        };
        sockets.push(reload);
      } catch (_) {
        /* ignore */
      }
      try {
        const telem = new WebSocket(`${proto}//${host}/ws/telemetry/${PLUGIN_SLUG}`);
        telem.onmessage = () => refreshAll();
        sockets.push(telem);
      } catch (_) {
        /* ignore */
      }
    }

    const poll = setInterval(() => refreshAll(), 5000);
    const tokenPoll = setInterval(() => pollLiveTokens(), 2000);
    return () => {
      cancelled = true;
      if (typeof unsubWorkspace === 'function') unsubWorkspace();
      clearInterval(poll);
      clearInterval(tokenPoll);
      sockets.forEach((w) => w.close());
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Escape closes the top-most modal: diagram > issue form > config > detail.
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      const ui = stateRef.current.ui;
      if (ui.diagram) closeDiagram();
      else if (ui.issueForm) closeIssueForm();
      else if (ui.configOpen) closeConfig();
      else if (ui.detailOpen) closeDetail();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [closeConfig, closeDetail, closeDiagram, closeIssueForm]);

  const actions = useMemo(
    () => ({
      showToast,
      refreshAll,
      refreshIssues,
      refreshStatus,
      loadIssueDetail,
      loadMoreColumn,
      loadMoreList,
      setProject,
      setAllProjects,
      setSearchQuery,
      setPriorityFilter,
      setPageSize,
      setViewMode,
      selectIssue,
      openDetail,
      closeDetail,
      openIssueForm,
      closeIssueForm,
      openConfig,
      closeConfig,
      openDiagram,
      closeDiagram,
      quickCardAction,
      toggleAutoQueue,
      toggleDaemon,
      resetPaginationLimits,
    }),
    [
      showToast, refreshAll, refreshIssues, refreshStatus, loadIssueDetail, loadMoreColumn, loadMoreList,
      setProject, setAllProjects, setSearchQuery, setPriorityFilter, setPageSize, setViewMode, selectIssue,
      openDetail, closeDetail, openIssueForm, closeIssueForm, openConfig, closeConfig, openDiagram,
      closeDiagram, quickCardAction, toggleAutoQueue, toggleDaemon, resetPaginationLimits,
    ]
  );

  const value = useMemo(() => ({ state, actions, api: apiFetch }), [state, actions]);
  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}
