export const PLUGIN_SLUG = 'todo-issues';
export const API_BASE = `/api/plugins/${PLUGIN_SLUG}`;
export const PAGE_SIZE_STORAGE_KEY = 'ti_page_size';
export const ALLOWED_PAGE_SIZES = [10, 20, 50, 100];
export const DEFAULT_PAGE_SIZE = 20;

export const TOKEN_BUDGET_OPTIONS = [
  { value: '1000000', label: '1M tokens', tokens: 1_000_000 },
  { value: '2000000', label: '2M tokens', tokens: 2_000_000 },
  { value: '4000000', label: '4M tokens', tokens: 4_000_000 },
  { value: '8000000', label: '8M tokens', tokens: 8_000_000 },
  { value: '16000000', label: '16M tokens', tokens: 16_000_000 },
  { value: '32000000', label: '32M tokens', tokens: 32_000_000 },
  { value: '64000000', label: '64M tokens', tokens: 64_000_000 },
  { value: '', label: 'Unlimited', tokens: null },
];

/** Kanban column key -> metadata. `statuses` is the comma list sent to the API. */
export const KANBAN_COLUMNS = {
  backlog: { statuses: 'backlog', emptyText: 'No backlog issues', dropStatus: 'backlog' },
  ready: { statuses: 'ready', emptyText: 'No issues queued in Ready', dropStatus: 'ready' },
  active: { statuses: 'planning,implementing', emptyText: 'No active /new or /full-flow run' },
  done: { statuses: 'done', emptyText: 'No completed issues yet', dropStatus: 'done' },
  failed: { statuses: 'failed,cancelled', emptyText: 'No failed or cancelled runs' },
};
export const KANBAN_KEYS = Object.keys(KANBAN_COLUMNS);
