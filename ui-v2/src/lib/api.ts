export interface AccountInfo {
  id?: string;
  username?: string;
  display_name?: string;
  role?: string;
  system_only?: boolean;
  ai_access?: string;
  allowed_projects?: string[];
  allowed_hotels?: string[];
  permissions?: Record<string, string>;
}

export interface AuthSession {
  ok: boolean;
  authenticated: boolean;
  is_local: boolean;
  server_mode: boolean;
  is_admin: boolean;
  account: AccountInfo | null;
  capabilities?: {
    actions?: string[];
    modules?: string[];
    [key: string]: unknown;
  };
}

export interface ProjectItem {
  id: string;
  title: string;
  status?: string;
  mode?: string;
  task_mode?: string;
  item_type?: string;
  body?: string;
  note?: string;
  start_at?: string;
  due_at?: string;
  remind_at?: string;
  workspace_dir?: string;
  master_file?: string;
  linked_tables?: Array<{ name?: string; path?: string; note?: string } | string>;
  playbook_id?: string;
  auto_rename_enabled?: boolean;
  rename_template?: string;
  rename_field_regex?: string;
  session_label?: string;
  stage_columns?: unknown;
  allow_agent_new_extra_cols?: boolean;
  updated_at?: string;
  created_at?: string;
}

export interface LanAccountRecord {
  id: string;
  role: 'admin' | 'member' | string;
  username: string;
  display_name?: string;
  password?: string;
  enabled?: boolean;
  system_only?: boolean;
  allowed_projects?: string[];
  allowed_hotels?: string[];
  permissions?: Record<string, string>;
  action_permissions?: Record<string, boolean | null | undefined>;
  ai_access?: 'none' | 'read' | 'propose' | string;
  daily_token_warn?: number;
  daily_token_limit?: number;
}

export interface LanAccessConfig {
  enabled?: boolean;
  accounts: LanAccountRecord[];
}

export interface OptimizerConfig {
  base_url: string;
  model: string;
  fast_model: string;
  max_tool_steps: number;
  has_api_key: boolean;
  masked_api_key: string;
  fallback_enabled: boolean;
  fallback_base_url: string;
  fallback_model: string;
  fallback_fast_model: string;
  has_fallback_api_key: boolean;
  masked_fallback_api_key: string;
  failover_cooldown_minutes: number;
  circuit_status?: Record<string, unknown>;
  system_prompt?: string;
  web_search_mode: 'auto' | 'tavily' | 'searxng' | 'off';
  has_tavily_api_key: boolean;
  masked_tavily_api_key: string;
  searxng_url: string;
  web_search_configured?: boolean;
}

export interface AppSnapshot {
  tasks: ProjectItem[];
  prompt_optimizer?: OptimizerConfig;
  lan_access?: LanAccessConfig;
  project_hotels?: Record<string, Array<{ id: string; name: string }>>;
  playbooks?: Array<{ id: string; name?: string; title?: string }>;
  templates?: Array<{ id: string; name?: string; title?: string }>;
}

export interface ChatModelOption {
  value: string;
  label: string;
  slot?: string;
}

export interface ChatThread {
  thread_id: string;
  scope: 'project' | 'ephemeral' | string;
  project_id: string;
  title: string;
  model: string;
  effort: 'fast' | 'balanced' | 'deep' | string;
  archived?: boolean;
  created_at?: string;
  updated_at?: string;
  message_count?: number;
}

export interface ChatAttachment {
  name: string;
  stage_path: string;
  stage_id?: string;
  size?: number;
  preview_url?: string;
  is_image?: boolean;
  local_id?: string;
  upload_status?: 'uploading' | 'done' | 'error';
  upload_error?: string;
}

export interface ChatToolCallCard {
  kind?: string;
  tool?: string;
  args?: Record<string, unknown>;
  result?: Record<string, unknown>;
  ok?: boolean;
  duration_ms?: number;
  job_id?: string;
  status?: string;
  plan_id?: string;
  plan_kind?: string;
  project_id?: string;
  target_entity?: string;
  created?: boolean;
  autofilled_fields?: string[];
  impact_level?: string;
  summary?: string | string[];
  row_count?: number;
  updated_count?: number;
  total_tokens?: number;
  input_tokens?: number;
  output_tokens?: number;
  cached_tokens?: number;
  latency_ms?: number;
  model?: string;
}

export interface ChatMessage {
  msg_id: string;
  thread_id?: string;
  role: 'user' | 'assistant' | string;
  content: string;
  attachments?: ChatAttachment[];
  tool_calls?: ChatToolCallCard[];
  model?: string;
  effort?: string;
  status?: string;
  created_at?: string;
}

export interface ThreadsResponse {
  ok: boolean;
  threads: ChatThread[];
  models: string[];
  model_options: ChatModelOption[];
  default_model: string;
  api_configured: boolean;
}

export interface MessagesResponse {
  ok: boolean;
  thread: ChatThread;
  messages: ChatMessage[];
  active_run?: ActiveChatRun | null;
}

/* ========== 业务板块数据结构（阶段 2） ========== */
export interface GuestRecord {
  guest_id: string;
  name: string;
  dept?: string;
  department?: string;
  gender?: string;
  mobile?: string;
  id_card?: string;
  is_staff?: number | boolean;
  vip_level?: string;
  role?: string;
  title?: string;
  inviter?: string;
  diet?: string;
  dietary?: string;
  note?: string;
  source_note?: string;
  attendance_status?: string;
  status?: string;
  arr_date?: string;
  arr_flight?: string;
  arr_time?: string;
  arr_route?: string;
  dep_date?: string;
  dep_flight?: string;
  dep_time?: string;
  dep_route?: string;
  extra_fields?: Record<string, unknown>;
  extra_json?: string;
  archived_at?: string;
  archive_reason?: string;
  updated_at?: string;
  assigned_hotel_id?: string;
  assigned_hotel_from?: string;
  room_pref_mode?: string;
  room_type_pref?: string;
  room_group_id?: string;
  room_pref?: { mode?: string; room_type_pref?: string; group_id?: string; partner_ids?: string[]; partner_names?: string[] };
}

export interface TripRecord {
  trip_id?: string;
  guest_id: string;
  direction: 'arrival' | 'departure' | string;
  trip_date?: string;
  transport_no?: string;
  trip_time?: string;
  eta?: string;
  route?: string;
  terminal?: string;
  remark?: string;
  review_state?: string;
  status?: string;
}

export interface RoomRecord {
  room_id: string;
  hotel_id?: string;
  hotel_name?: string;
  room_no?: string;
  room_type?: string;
  room_type_id?: string;
  capacity?: number;
  extra_cap?: number;
  locked?: boolean;
  checked_in?: boolean;
  unit_price?: number;
  note?: string;
  slots?: Array<{ type?: string; guest_id?: string; name?: string; stay_id?: string; locked?: boolean }>;
}

export interface RoomStayRecord {
  stay_id?: string;
  room_id: string;
  guest_id: string;
  check_in: string;
  check_out: string;
  status?: string;
  locked?: boolean;
  checked_in_days?: string[];
}

export interface HotelConfig {
  id?: string;
  hotel_id?: string;
  name?: string;
  hotel_name?: string;
  active_from?: string;
  active_to?: string;
  roomTypes?: Array<{ id?: string; name: string; cap?: number; capacity?: number; count?: number; unit_price?: number; order?: number }>;
  room_types?: Array<{ id?: string; name: string; cap?: number; capacity?: number; count?: number; unit_price?: number; bed_category?: string }>;
}

export interface TransferVehicle {
  id: string;
  name: string;
  seats?: number;
  driver?: string;
  phone?: string;
  plate?: string;
}

export interface MealTableRecord {
  meal_id: string;
  meal_date?: string;
  meal_slot?: string;
  table_no?: string;
  capacity?: number;
  is_main?: boolean;
  locked?: boolean;
  slots?: Array<{ type?: string; guest_id?: string; name?: string; ext_id?: string; dept?: string; diet?: string }>;
}

export interface StayConflictRecord {
  conflict_id?: string;
  kind?: string;
  day?: string;
  room_id?: string;
  room_no?: string;
  hotel_id?: string;
  hotel_name?: string;
  expected_hotel_id?: string;
  guest_id?: string;
  guest_ids?: string[];
  stay_ids?: string[];
  cap?: number;
  count?: number;
  trip_check_in?: string;
  trip_check_out?: string;
  stay_check_in?: string;
  stay_check_out?: string;
  mismatch_days?: string[];
  desc: string;
}

export interface LogisticsBoard {
  guests: GuestRecord[];
  trips: TripRecord[];
  rooms: RoomRecord[];
  room_stays?: RoomStayRecord[];
  timeline_days?: string[];
  guest_trip_windows?: Record<string, { check_in: string; check_out: string; nights?: number }>;
  closed_days?: string[];
  closed_days_by_hotel?: Record<string, string[]>;
  stay_conflicts?: StayConflictRecord[];
  hotel_cap_conflicts?: Array<{ hotel_id: string; shortage: number; desc: string }>;
  hotel_night_stats?: Record<string, { closed_room_nights?: number; planned_room_nights?: number; total_room_nights?: number }>;
  room_undo_depth?: number;
  all_hotel_names?: Record<string, string>;
  other_hotel_locked_guests?: Record<string, { hotel_id?: string; hotel_name?: string; room_no?: string } | string | boolean>;
  hotels_config?: HotelConfig[];
  hotels?: HotelConfig[];
  hotel_assignments?: Record<string, string>;
  room_prefs?: Record<string, { mode?: string; room_type_pref?: string; group_id?: string; partner_ids?: string[]; partner_names?: string[] }>;
  transfers?: Array<Record<string, unknown>>;
  transfer_fleet?: TransferVehicle[];
  transfer_plans?: Record<string, {
    mode?: string;
    bus_ids?: string[];
    custom_vehicle?: string;
    driver?: string;
    depart_time?: string;
    leader?: string;
    note?: string;
  }>;
  transfer_guest_overrides?: Record<string, { mode?: 'bus' | 'car' | 'self' | 'host' | string; note?: string; updated_at?: string }>;
  transfer_assigned_gids?: { arrival?: string[]; departure?: string[] };
  meals?: MealTableRecord[];
  meal_calendar?: Record<string, Record<string, { enabled?: boolean; config?: Record<string, unknown> }>>;
  conflicts?: Array<{ target_id?: string; desc?: string; severity?: string; kind?: string }>;
  counts?: Record<string, number>;
  extra_columns?: Array<{ key?: string; label?: string }>;
}

export interface DashboardData {
  ok: boolean;
  project_id: string;
  project_title: string;
  generated_at: number;
  warning?: string;
  modules?: string[];
  kpi: {
    total_guests: number;
    staff_count: number;
    client_count: number;
    vip_count: number;
    trip_ready_count: number;
    trip_ready_pct: number;
    roundtrip_ready_pct?: number;
    missing_trip_count: number;
    missing_dep_trip_count?: number;
    missing_phone_count?: number;
    multileg_review_count?: number;
    room_assigned_count: number;
    needs_room_count?: number;
    hotel_assigned_count: number;
    room_assigned_pct: number;
    unassigned_room_count: number;
    transfer_assigned_count: number;
    transfer_coverage_pct?: number;
    transfer_assigned_batch_count?: number;
    transfer_batch_count?: number;
    scatter_people_count?: number;
    meal_assigned_count: number;
    meal_pending_count?: number;
    diet_special_count: number;
    pending_collab_count: number;
    conflicts_count: number;
  };
  demographics: {
    role_split: Array<{ label: string; count: number; pct: number }>;
    gender_split: Array<{ label: string; count: number; pct: number }>;
    people_split?: Array<{ key: string; label: string; count: number }>;
    top_depts: Array<{ name: string; count: number; clients?: number; staff?: number; pct?: number }>;
    vip_list: Array<{ name: string; dept?: string; role?: string; arr_flight?: string; hotel?: string }>;
  };
  arrival_peaks?: Array<{ date?: string; hour?: string; label?: string; count: number; flights?: Array<{ code: string; time: string; guests: Array<{ name: string; dept?: string }> }> }>;
  departure_peaks?: Array<{ date?: string; hour?: string; label?: string; count: number; flights?: Array<{ code: string; time: string; guests: Array<{ name: string; dept?: string }> }> }>;
  flight_groups?: Array<{ code: string; date: string; time: string; count: number; guests?: string[] }>;
  transfer_scatter_points?: Array<{
    id: string;
    date: string;
    time?: string;
    depart_time?: string;
    code: string;
    vehicle?: string;
    direction?: string;
    count: number;
    assigned?: boolean;
    status?: string;
  }>;
  room_timeline?: Array<{
    date: string;
    checked_in_beds?: number;
    awaiting_beds?: number;
    available_beds?: number;
    reserved_beds?: number;
    occupied_beds?: number;
    inventory_beds?: number;
    hotels?: Array<{
      id: string;
      name: string;
      occupied_beds?: number;
      inventory_beds?: number;
      awaiting_beds?: number;
      available_beds?: number;
      closed?: boolean;
    }>;
  }>;
  hotels?: Array<{
    id?: string;
    name: string;
    guests: number;
    rooms: number;
    assigned_people?: number;
    pending_people?: number;
    inventory_rooms?: number;
    inventory_beds?: number;
    occupied_rooms?: number;
    occupied_beds?: number;
    occupancy_day?: string;
    pct?: number | null;
  }>;
  diet_summary?: Array<{ note: string; count: number; guests?: string[] }>;
  diet_breakdown?: Array<{ label: string; count: number }>;
  conflict_details?: Array<{ desc: string }>;
}

export interface CollabApproval {
  module: string;
  status: string;
  approver_name?: string;
  note?: string;
  decided_at?: number | string;
}

export interface CollabRequestItem {
  req_id?: string;
  id?: string;
  plan_id?: string;
  project_id?: string;
  target_entity?: string;
  title?: string;
  summary?: string;
  impact_level?: string;
  status: string;
  proposer_name?: string;
  created_at?: number | string;
  affected_modules?: string[];
  approvals?: CollabApproval[];
  requires_review?: boolean;
  kind?: string;
  diffs?: Array<Record<string, unknown>>;
  followups?: Record<string, string>;
  can_review?: boolean;
  can_execute?: boolean;
  can_rollback?: boolean;
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status = 500) {
    super(message);
    this.status = status;
  }
}

function notifyUnauthorized(url: string) {
  if (typeof window === 'undefined') return;
  if (url.includes('/api/auth/login') || url.includes('/api/auth/me')) return;
  window.dispatchEvent(new CustomEvent('zywoo:unauthorized'));
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    credentials: 'same-origin',
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.headers || {}),
    },
  });
  let data: unknown = null;
  let jsonParseError = false;
  try {
    data = await resp.json();
  } catch {
    data = null;
    jsonParseError = true;
  }
  if (!resp.ok) {
    if (resp.status === 401) notifyUnauthorized(url);
    const rawErr =
      data && typeof data === 'object' && 'error' in data ? (data as { error?: unknown }).error : undefined;
    const errMsg = rawErr ? String(rawErr) : `请求失败 (${resp.status})`;
    throw new ApiError(errMsg, resp.status);
  }
  if (jsonParseError || data === null) {
    throw new ApiError(`服务返回了空或无效响应 (${resp.status})，请重试`, resp.status || 502);
  }
  return data as T;
}

export async function getAuthMe(): Promise<AuthSession> {
  return fetchJson<AuthSession>('/api/auth/me');
}

export async function login(username: string, password: string): Promise<{ ok: boolean; account: AccountInfo }> {
  return fetchJson('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
}

export async function logout(): Promise<{ ok: boolean }> {
  return fetchJson('/api/auth/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' } });
}

export async function callAppTool<T = Record<string, unknown>>(
  name: string,
  argumentsObj: Record<string, unknown> = {},
): Promise<T> {
  const res = await fetchJson<{
    isError?: boolean;
    content?: Array<{ type?: string; text?: string }>;
    structuredContent?: T;
    error?: string;
  }>('/api/tool', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, arguments: argumentsObj }),
  });
  if (!res || typeof res !== 'object') {
    throw new ApiError('工具接口返回空响应，请重试', 502);
  }
  if (res.isError) {
    const msg = res.content?.[0]?.text || res.error || '操作执行失败';
    throw new ApiError(msg, 400);
  }
  if (res.structuredContent !== undefined) {
    return res.structuredContent;
  }
  return res as unknown as T;
}

export async function getAppSnapshot(): Promise<AppSnapshot> {
  return callAppTool<AppSnapshot>('app_get_state', {});
}

export async function getLogisticsBoard(projectId: string): Promise<LogisticsBoard> {
  const res = await callAppTool<{ logistics_board?: LogisticsBoard } & LogisticsBoard>('app_get_logistics_board', {
    task_id: projectId,
  });
  return (res.logistics_board || res) as LogisticsBoard;
}

export async function getProjectDashboard(projectId: string): Promise<DashboardData> {
  return fetchJson<DashboardData>(`/api/project/dashboard?project_id=${encodeURIComponent(projectId)}`);
}

export async function upsertMasterGuest(
  projectId: string,
  guest: Record<string, unknown>,
  confirmed = true,
): Promise<{ ok: boolean; needs_review?: boolean; logistics_board?: LogisticsBoard }> {
  return fetchJson('/api/master/guest/upsert', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, guest, confirmed }),
  });
}

export async function removeMasterGuests(
  projectId: string,
  guestIds: string[],
  confirmed = true,
): Promise<{ ok: boolean; needs_review?: boolean; logistics_board?: LogisticsBoard }> {
  return fetchJson('/api/master/guest/remove', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, guest_ids: guestIds, confirmed }),
  });
}

export async function listArchivedGuests(projectId: string): Promise<{ ok: boolean; guests: GuestRecord[] }> {
  return fetchJson(`/api/master/guests/archived?project_id=${encodeURIComponent(projectId)}`);
}

export async function restoreArchivedGuest(
  projectId: string,
  guestId: string,
): Promise<{ ok: boolean; logistics_board?: LogisticsBoard }> {
  return fetchJson('/api/master/guest/restore', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId, guest_id: guestId }),
  });
}

export async function updateTripCell(
  projectId: string,
  payload: Record<string, unknown>,
): Promise<{ needs_review?: boolean; logistics_board?: LogisticsBoard }> {
  return callAppTool('app_human_update_logistics', {
    task_id: projectId,
    kind: 'trips',
    items: [payload],
  });
}

export async function syncTripsFromMaster(projectId: string): Promise<Record<string, unknown>> {
  return callAppTool('app_sync_trips_from_master', { task_id: projectId });
}

export type RoomActionName =
  | 'undo' | 'swap_guests' | 'set_room_pref' | 'place_guest' | 'remove_slot'
  | 'remove_guest_from_all' | 'batch_set_lock' | 'batch_checkin' | 'batch_delete'
  | 'toggle_lock' | 'toggle_checkin' | 'add_placeholder' | 'extra_bed' | 'reduce_bed'
  | 'rename_room' | 'add_one_room' | 'delete_room' | 'clear_unlocked'
  | 'assign_guests_hotel' | 'transfer_guest_hotel' | 'rough_assign' | 'repack_room_type'
  | 'place_guest_stay' | 'update_stay_dates' | 'split_stay' | 'remove_stay'
  | 'align_stay_to_trip' | 'toggle_stay_day_checkin' | 'resolve_stay_conflict'
  | 'close_day' | 'reopen_day';

export type TransferActionName =
  | 'save_fleet' | 'add_vehicle' | 'update_vehicle' | 'delete_vehicle'
  | 'save_block_plan' | 'set_guest_override' | 'batch_guest_override';

export type MealActionName =
  | 'save_calendar_day' | 'auto_assign' | 'add_table' | 'update_table'
  | 'delete_table' | 'clean_empty_tables' | 'swap_tables' | 'add_external_guests'
  | 'delete_external_guests' | 'save_presets' | 'move_guest' | 'toggle_guest_vip';

export async function logisticsRoomAction(
  projectId: string,
  action: RoomActionName,
  payload: Record<string, unknown> = {},
): Promise<{ logistics_board?: LogisticsBoard; [key: string]: unknown }> {
  return callAppTool('app_logistics_room_action', { task_id: projectId, action, payload });
}

export async function logisticsTransferAction(
  projectId: string,
  action: TransferActionName,
  payload: Record<string, unknown> = {},
): Promise<{ logistics_board?: LogisticsBoard; [key: string]: unknown }> {
  return callAppTool('app_logistics_transfer_action', { task_id: projectId, action, payload });
}

export async function logisticsMealAction(
  projectId: string,
  action: MealActionName,
  payload: Record<string, unknown> = {},
): Promise<{ logistics_board?: LogisticsBoard; [key: string]: unknown }> {
  return callAppTool('app_logistics_meal_action', { task_id: projectId, action, payload });
}

export async function listCollabRequests(projectId: string): Promise<{ ok: boolean; requests: CollabRequestItem[] }> {
  return fetchJson(`/api/collab/requests?project_id=${encodeURIComponent(projectId)}`);
}

export interface CollabUnreadProjectSummary {
  latest_ts: number;
  pending_count: number;
}

export async function getCollabUnreadSummary(): Promise<{
  ok: boolean;
  projects: Record<string, CollabUnreadProjectSummary>;
}> {
  return fetchJson('/api/collab/unread_summary');
}

export async function createCollabRequest(payload: {
  project_id: string;
  target_entity: string;
  summary: string;
  affected_modules: string[];
}): Promise<{ ok: boolean; request: CollabRequestItem }> {
  return fetchJson('/api/collab/requests', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function decideCollabRequest(payload: {
  req_id: string;
  module: string;
  decision: 'approved' | 'rejected' | 'acknowledged';
  note?: string;
}): Promise<{ ok: boolean; request: CollabRequestItem }> {
  return fetchJson('/api/collab/requests/decide', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function reviewBusinessPlan(payload: {
  project_id: string;
  plan_id: string;
  decision: 'approve' | 'reject';
  thread_id?: string;
}): Promise<{ ok: boolean; plan: Record<string, unknown> }> {
  return fetchJson('/api/business/review', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function followupBusinessPlan(payload: {
  project_id: string;
  plan_id: string;
  module: string;
  state: 'completed' | 'acknowledged';
}): Promise<{ ok: boolean }> {
  return fetchJson('/api/business/followup', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function adminApproveAllCollab(projectId: string): Promise<{
  ok: boolean;
  approved_plans: number;
  closed_followups: number;
  closed_requests: number;
}> {
  return fetchJson('/api/collab/admin_approve_all', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId }),
  });
}

export function exportMasterExcelUrl(projectId: string, columns?: string[]): string {
  const qs = new URLSearchParams({ project_id: projectId, module: 'master' });
  if (columns && columns.length > 0) qs.set('columns', columns.join(','));
  return `/api/module/sheet/export?${qs.toString()}`;
}

export function exportModuleSheetUrl(
  projectId: string,
  module: 'master' | 'trips' | 'rooms' | 'transfers' | 'meals',
): string {
  const qs = new URLSearchParams({ project_id: projectId, module });
  return `/api/module/sheet/export?${qs.toString()}`;
}

export function exportLogisticsExcelUrl(projectId: string, kind: 'trips' | 'rooms' | 'transfers' | 'meals' | 'all'): string {
  const qs = new URLSearchParams({ task_id: projectId, project_id: projectId, kind });
  return `/api/download/export?${qs.toString()}`;
}

/* ========== AI 对话接口 ========== */
export async function listChatThreads(params?: {
  scope?: string;
  project_id?: string;
  include_archived?: boolean;
}): Promise<ThreadsResponse> {
  const qs = new URLSearchParams();
  if (params?.scope) qs.set('scope', params.scope);
  if (params?.project_id) qs.set('project_id', params.project_id);
  if (params?.include_archived) qs.set('include_archived', '1');
  const qstr = qs.toString();
  return fetchJson<ThreadsResponse>(`/api/chat/threads${qstr ? `?${qstr}` : ''}`);
}

export async function createChatThread(payload: {
  scope: 'project' | 'ephemeral';
  project_id?: string;
  title?: string;
  model?: string;
  effort?: string;
}): Promise<{ ok: boolean; thread: ChatThread }> {
  return fetchJson('/api/chat/threads', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export interface ActiveChatRun {
  running: boolean;
  partial_text: string;
  live_tools: Array<{ tool: string; status: string }>;
}

export interface ChatMessagesResponse {
  ok?: boolean;
  thread?: ChatThread;
  messages: ChatMessage[];
  active_run?: ActiveChatRun | null;
}

export async function listChatMessages(threadId: string): Promise<MessagesResponse> {
  return fetchJson<MessagesResponse>(`/api/chat/messages?thread_id=${encodeURIComponent(threadId)}`);
}

export async function updateChatThread(payload: {
  thread_id: string;
  title?: string;
  model?: string;
  effort?: string;
  archived?: boolean;
}): Promise<{ ok: boolean; thread: ChatThread }> {
  return fetchJson('/api/chat/thread/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function deleteChatThread(threadId: string): Promise<{ ok: boolean }> {
  return fetchJson('/api/chat/thread/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ thread_id: threadId }),
  });
}

export async function stopChatThread(threadId: string): Promise<{ ok: boolean; stopped: boolean }> {
  return fetchJson('/api/chat/stop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ thread_id: threadId }),
  });
}

export async function retryRewindMessage(
  threadId: string,
  messageId: string,
): Promise<{ ok: boolean; content: string; attachments: ChatAttachment[] }> {
  return fetchJson('/api/chat/messages/retry_rewind', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ thread_id: threadId, message_id: messageId }),
  });
}

export async function uploadStageFile(file: File, taskId = '', existingPreviewUrl?: string): Promise<ChatAttachment> {
  const qs = new URLSearchParams({ filename: file.name });
  if (taskId) qs.set('task_id', taskId);
  const resp = await fetch(`/api/upload/stage?${qs.toString()}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data?.ok) {
    if (resp.status === 401) notifyUnauthorized('/api/upload/stage');
    throw new ApiError(data?.error || `上传失败 (${resp.status})`, resp.status);
  }
  const isImg = file.type.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp)$/i.test(file.name);
  return {
    name: file.name,
    stage_path: String(data.path || data.staged_file?.stage_path || ''),
    stage_id: String(data.stage_id || data.staged_file?.stage_id || ''),
    size: file.size,
    is_image: isImg,
    preview_url: existingPreviewUrl ?? (isImg ? URL.createObjectURL(file) : undefined),
  };
}

export interface StreamEventHandlers {
  onMeta?: (data: { thread: ChatThread; user_message: ChatMessage }) => void;
  onDelta?: (text: string) => void;
  onToolStart?: (ev: { tool: string; args?: Record<string, unknown> }) => void;
  onToolDone?: (ev: { tool: string; ok?: boolean; duration_ms?: number; result?: Record<string, unknown> }) => void;
  onDone?: (data: { thread: ChatThread; user_message: ChatMessage; assistant_message: ChatMessage }) => void;
  onError?: (err: string) => void;
}

export async function sendChatStream(
  payload: {
    thread_id?: string;
    scope?: string;
    project_id?: string;
    content: string;
    ui_context?: string;
    attachments?: ChatAttachment[];
    model?: string;
    effort?: string;
  },
  handlers: StreamEventHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch('/api/chat/send_stream', {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!resp.ok) {
    if (resp.status === 401) notifyUnauthorized('/api/chat/send_stream');
    const data = await resp.json().catch(() => ({}));
    throw new ApiError(data?.error || `发送失败 (${resp.status})`, resp.status);
  }
  if (!resp.body) {
    throw new ApiError('浏览器不支持流式读取');
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchBlock = (block: string) => {
    const lines = block.split('\n');
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const rawLine of lines) {
      const line = rawLine.replace(/\r$/, '');
      if (!line || line.startsWith(':')) continue;
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (!dataLines.length) return;
    let parsed: Record<string, unknown> = {};
    try {
      parsed = JSON.parse(dataLines.join('\n'));
    } catch {
      return;
    }
    if (eventName === 'meta') {
      handlers.onMeta?.(parsed as unknown as { thread: ChatThread; user_message: ChatMessage });
    } else if (eventName === 'delta') {
      const chunk = String(parsed.text || parsed.delta || '');
      if (chunk) handlers.onDelta?.(chunk);
    } else if (eventName === 'tool_start') {
      handlers.onToolStart?.({
        tool: String(parsed.tool || ''),
        args: (parsed.args as Record<string, unknown>) || {},
      });
    } else if (eventName === 'tool_done') {
      handlers.onToolDone?.({
        tool: String(parsed.tool || ''),
        ok: parsed.ok !== false,
        duration_ms: Number(parsed.duration_ms || 0),
        result: (parsed.result as Record<string, unknown>) || undefined,
      });
    } else if (eventName === 'done') {
      handlers.onDone?.(
        parsed as unknown as { thread: ChatThread; user_message: ChatMessage; assistant_message: ChatMessage },
      );
    } else if (eventName === 'error') {
      handlers.onError?.(String(parsed.error || '生成中断'));
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx = buffer.indexOf('\n\n');
    while (idx !== -1) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      if (block.trim()) dispatchBlock(block);
      idx = buffer.indexOf('\n\n');
    }
  }
  if (buffer.trim()) {
    dispatchBlock(buffer);
  }
}

export function downloadTraceUrl(params: { threadId?: string; msgId?: string }): string {
  const qs = new URLSearchParams({ format: 'jsonl', days: '30', limit: '200' });
  if (params.threadId) qs.set('thread_id', params.threadId);
  if (params.msgId) qs.set('msg_id', params.msgId);
  return `/api/ops/agent-traces?${qs.toString()}`;
}

/* ========== Phase 1 扩展类型与接口（与 v1 交互 100% 对齐） ========== */

export interface ServerMetrics {
  version?: string;
  uptime_sec?: number;
  active_requests?: number;
  max_requests?: number;
  disk_free_mb?: number;
  uploads_mb?: number;
  ai_today_tokens?: number;
  ai_today_calls?: number;
  [key: string]: unknown;
}

export interface AuditEvent {
  ts?: number;
  actor_id?: string;
  actor_name?: string;
  action?: string;
  status?: string;
  duration_ms?: number;
  detail?: string;
}

export interface AiUsageAccountRow {
  account_id: string;
  username: string;
  display_name?: string;
  ai_access?: string;
  today_tokens?: number;
  today_calls?: number;
  week_tokens?: number;
  total_tokens?: number;
  daily_token_warn?: number;
  daily_token_limit?: number;
  warn_exceeded?: boolean;
  limit_exceeded?: boolean;
}

export interface AiUsageResponse {
  ok?: boolean;
  totals?: {
    today_tokens?: number;
    today_calls?: number;
    today_cached?: number;
    week_tokens?: number;
    total_tokens?: number;
  };
  by_account?: AiUsageAccountRow[];
}

export interface PlanPreviewDiffChange {
  field: string;
  field_label?: string;
  before?: unknown;
  after?: unknown;
  is_overwrite?: boolean;
}

export interface PlanPreviewItem {
  name?: string;
  is_new?: boolean;
  has_overwrite?: boolean;
  changes?: PlanPreviewDiffChange[];
}

export interface BusinessPlanPreview {
  total?: number;
  overwrite_count?: number;
  truncated?: boolean;
  items?: PlanPreviewItem[];
}

export interface ModuleImportPreview {
  ok: boolean;
  can_commit?: boolean;
  error?: string;
  filename?: string;
  total_rows?: number;
  added_count?: number;
  updated_count?: number;
  unchanged_count?: number;
  to_add_count?: number;
  to_update_count?: number;
  error_count?: number;
  warning_count?: number;
  to_update?: Array<{ name?: string; dept?: string; changes?: Record<string, unknown> | Array<Record<string, unknown>> }>;
  errors?: Array<string | { row?: number; name?: string; dept?: string; reasons?: string[]; msg?: string }>;
  warnings?: Array<string | { row?: number; name?: string; msg?: string; reasons?: string[] }>;
  preview_rows?: Array<Record<string, unknown>>;
  normalized_rows?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

export async function probeLlmFailover(slot: 'primary' | 'fallback'): Promise<{
  prompt_optimizer?: OptimizerConfig;
  probe?: { ok?: boolean; error?: string };
}> {
  return callAppTool('app_probe_llm_failover', { slot });
}

export async function createProjectTask(payload: {
  title: string;
  start_at?: string;
  due_at?: string;
  workspace_dir?: string;
  playbook_id?: string;
  auto_rename_enabled?: boolean;
  rename_template?: string;
  rename_field_regex?: string;
  session_label?: string;
  force_dedicated?: boolean;
  body?: string;
  item_type?: string;
  remind_at?: string;
}): Promise<Record<string, unknown>> {
  return callAppTool('app_create_task', payload);
}

export async function updateProjectMeta(payload: {
  task_id: string;
  title: string;
  start_at?: string;
  due_at?: string;
  workspace_dir?: string;
  linked_tables?: unknown;
  playbook_id?: string;
  auto_rename_enabled?: boolean;
  rename_template?: string;
  rename_field_regex?: string;
  session_label?: string;
  stage_columns?: unknown;
  allow_agent_new_extra_cols?: boolean;
  body?: string;
  item_type?: string;
  remind_at?: string;
}): Promise<Record<string, unknown>> {
  return callAppTool('app_update_task_meta', payload);
}

export async function setTaskStatus(taskId: string, status: 'todo' | 'done' | string): Promise<Record<string, unknown>> {
  return callAppTool('app_set_task_status', { task_id: taskId, status });
}

export async function deleteTask(taskId: string): Promise<Record<string, unknown>> {
  return callAppTool('app_delete_task', { task_id: taskId });
}

export async function saveLanAccess(accounts: LanAccountRecord[]): Promise<Record<string, unknown>> {
  return callAppTool('app_save_lan_access', { accounts_json: JSON.stringify(accounts) });
}

export async function previewLanAccount(accountId: string): Promise<{ ok: boolean; error?: string }> {
  return fetchJson('/api/auth/preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ account_id: accountId }),
  });
}

export async function saveFlightWorkerConfig(payload: {
  task_id: string;
  worker_url: string;
  worker_token: string;
  train_worker_url: string;
  train_worker_token: string;
  proxy_url: string;
  enable_12306?: boolean;
  insecure_ssl?: boolean;
}): Promise<{ logistics_board?: LogisticsBoard }> {
  return callAppTool('app_save_flight_worker_config', {
    ...payload,
    enable_12306: Boolean(payload.enable_12306),
    insecure_ssl: Boolean(payload.insecure_ssl),
  });
}

export async function testFlightWorker(payload: {
  worker_url: string;
  worker_token: string;
  proxy_url: string;
  insecure_ssl?: boolean;
  kind: 'flight' | 'train';
}): Promise<{ health?: Record<string, unknown> }> {
  return callAppTool('app_test_flight_worker', {
    ...payload,
    insecure_ssl: Boolean(payload.insecure_ssl),
  });
}

export async function refreshTripSchedules(
  projectId: string,
  opts?: { nocache?: boolean },
): Promise<{
  summary: string;
  workerError?: string;
  updatedCount: number;
  workerFetched: number;
  trainFetched: number;
  logistics_board?: LogisticsBoard;
}> {
  const res = await callAppTool<{
    template_result?: {
      updated_count?: number;
      table_updated?: number;
      healed_dirty?: number;
      normalized_dates?: number;
      worker_fetched?: number;
      train_fetched?: number;
      cache_hits?: number;
      worker_error?: string;
      unmatched_codes?: string[];
    };
    logistics_board?: LogisticsBoard;
  }>('app_apply_flight_templates', {
    task_id: projectId,
    fetch_remote: true,
    ...(opts?.nocache ? { nocache: true } : {}),
  });
  const tr = res.template_result || {};
  const updatedCount = Number(tr.updated_count ?? tr.table_updated ?? 0);
  const workerFetched = Number(tr.worker_fetched || 0);
  const trainFetched = Number(tr.train_fetched || 0);
  const healed = Number(tr.healed_dirty || 0);
  const parts = [
    updatedCount > 0 ? `已校准 ${updatedCount} 条时刻` : '全部时刻已是最新',
    workerFetched > 0 ? `航班查询 ${workerFetched}` : '',
    trainFetched > 0 ? `12306 查询 ${trainFetched}` : '',
    healed > 0 ? `修复脏数据 ${healed}` : '',
  ].filter(Boolean);
  return {
    summary: parts.join(' · '),
    workerError: tr.worker_error ? String(tr.worker_error) : undefined,
    updatedCount,
    workerFetched,
    trainFetched,
    logistics_board: res.logistics_board,
  };
}

export async function syncTripsAllSteps(
  projectId: string,
  columnMap: Record<string, string>,
): Promise<{
  summary: string;
  workerError?: string;
  logistics_board?: LogisticsBoard;
}> {
  const resG = await callAppTool<{ sync_result?: Record<string, number>; logistics_board?: LogisticsBoard }>(
    'app_sync_logistics_guests',
    { task_id: projectId },
  );
  const sr = resG.sync_result || {};

  const resT = await callAppTool<{ sync_trips_result?: Record<string, number>; logistics_board?: LogisticsBoard }>(
    'app_sync_trips_from_master',
    { task_id: projectId, column_map: columnMap },
  );
  const tr = resT.sync_trips_result || {};

  const resF = await callAppTool<{
    template_result?: { updated_count?: number; worker_error?: string };
    logistics_board?: LogisticsBoard;
  }>('app_apply_flight_templates', { task_id: projectId, fetch_remote: true });
  const fr = resF.template_result || {};

  const effGuestCnt = sr.confirmed_guests ?? sr.master_count ?? sr.total_guests ?? 0;
  const parts = [
    `有效名单 ${effGuestCnt} 人${sr.added ? `(+${sr.added})` : ''}`,
    `识别 ${tr.cleaned || 0} 条`,
    fr.updated_count ? `补齐时刻 ${fr.updated_count} 条` : '',
    tr.dirty ? `待清洗 ${tr.dirty}` : '',
  ].filter(Boolean);

  return {
    summary: parts.join(' · '),
    workerError: fr.worker_error,
    logistics_board: resF.logistics_board || resT.logistics_board || resG.logistics_board,
  };
}

export interface NodeProbeItem {
  node_id: string;
  name: string;
  role: 'frontend' | 'backend' | string;
  region: string;
  ip_masked: string;
  online: boolean;
  age_sec: number;
  last_seen: number;
  cpu_pct: number;
  mem_pct: number;
  mem_used_mb: number;
  mem_total_mb: number;
  load1: number;
  cpu_history: number[];
  mem_history: number[];
}

export async function getServerMetrics(): Promise<ServerMetrics> {
  return fetchJson<ServerMetrics>('/api/metrics');
}

export async function getOpsNodes(): Promise<{ ok: boolean; nodes: NodeProbeItem[] }> {
  return fetchJson<{ ok: boolean; nodes: NodeProbeItem[] }>('/api/ops/nodes');
}

export async function getAuditLogs(limit = 40): Promise<{ ok?: boolean; events?: AuditEvent[]; total?: number }> {
  return fetchJson(`/api/audit?limit=${encodeURIComponent(String(limit))}`);
}

export async function getAiUsage(): Promise<AiUsageResponse> {
  return fetchJson<AiUsageResponse>('/api/ai/usage');
}

export async function cleanupUploads(): Promise<{ ok?: boolean; removed?: number; freed_mb?: number; message?: string }> {
  return fetchJson('/api/admin/cleanup_uploads', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) });
}

export async function previewBusinessPlan(
  projectId: string,
  planId: string,
): Promise<{ ok?: boolean; preview?: BusinessPlanPreview; error?: string }> {
  const qs = new URLSearchParams({ project_id: projectId, plan_id: planId });
  return fetchJson(`/api/business/plan/preview?${qs.toString()}`);
}

export async function rollbackBusinessPlan(payload: {
  project_id: string;
  plan_id: string;
  thread_id?: string;
}): Promise<{
  ok?: boolean;
  error?: string;
  rollback_summary?: { restored_count?: number; skipped_dirty_count?: number };
  logistics_board?: LogisticsBoard;
}> {
  return fetchJson('/api/business/rollback', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function forceCloseBusinessPlan(payload: {
  project_id: string;
  plan_id: string;
  reason?: string;
}): Promise<{ ok?: boolean; error?: string }> {
  return fetchJson('/api/business/force_close', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function optimizeChatPrompt(
  text: string,
  contextHint = '',
): Promise<{ ok?: boolean; optimized?: string; error?: string }> {
  return fetchJson('/api/chat/optimize_prompt', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, context_hint: contextHint }),
  });
}

export async function uploadProjectFile(
  file: File,
  purpose: 'master' | 'table' | 'template',
  params: Record<string, string> = {},
): Promise<Record<string, unknown>> {
  if (!file.size || file.size > 15 * 1024 * 1024) {
    throw new Error('文件为空或超过 15MB 限制');
  }
  const qs = new URLSearchParams({ ...params, filename: file.name });
  const resp = await fetch(`/api/upload/${purpose}?${qs.toString()}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  });
  const data = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
  if (!resp.ok || data.ok === false) {
    if (resp.status === 401) notifyUnauthorized(`/api/upload/${purpose}`);
    throw new Error(String(data.error || `上传失败 (${resp.status})`));
  }
  return data;
}

export async function previewModuleImport(payload: {
  project_id: string;
  module: 'master' | 'trips' | 'rooms' | 'transfers' | 'meals';
  file: File;
}): Promise<ModuleImportPreview> {
  const dataB64 = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const s = String(reader.result || '');
      const idx = s.indexOf(',');
      resolve(idx >= 0 ? s.slice(idx + 1) : s);
    };
    reader.onerror = () => reject(new Error('读取本地文件失败'));
    reader.readAsDataURL(payload.file);
  });
  return fetchJson<ModuleImportPreview>('/api/module/sheet/import_preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      project_id: payload.project_id,
      module: payload.module,
      filename: payload.file.name,
      data_b64: dataB64,
    }),
  });
}

export async function commitModuleImport(payload: {
  project_id: string;
  module: 'master' | 'trips' | 'rooms' | 'transfers' | 'meals';
  rows: Array<Record<string, unknown>>;
}): Promise<{
  ok?: boolean;
  added?: number;
  updated?: number;
  needs_review?: boolean;
  logistics_board?: LogisticsBoard;
  error?: string;
}> {
  return fetchJson('/api/module/sheet/import_commit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export function downloadProjectZipUrl(projectId: string): string {
  return `/api/download/project?task_id=${encodeURIComponent(projectId)}`;
}

export async function saveDashboardPreferences(payload: {
  project_id: string;
  preferences: Record<string, unknown>;
}): Promise<{ ok?: boolean }> {
  return fetchJson('/api/dashboard/preferences', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}
