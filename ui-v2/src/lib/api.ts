export interface AccountInfo {
  id?: string;
  username?: string;
  display_name?: string;
  role?: string;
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
  capabilities?: Record<string, unknown>;
}

export interface ProjectItem {
  id: string;
  title: string;
  status?: string;
  mode?: string;
  note?: string;
  updated_at?: string;
  created_at?: string;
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
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status = 500) {
    super(message);
    this.status = status;
  }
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
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const rawErr =
      data && typeof data === 'object' && 'error' in data ? (data as { error?: unknown }).error : undefined;
    const errMsg = rawErr ? String(rawErr) : `请求失败 (${resp.status})`;
    throw new ApiError(errMsg, resp.status);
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
  return fetchJson('/api/auth/logout', { method: 'POST' });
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

export async function uploadStageFile(file: File, taskId = ''): Promise<ChatAttachment> {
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
    throw new ApiError(data?.error || `上传失败 (${resp.status})`, resp.status);
  }
  return {
    name: file.name,
    stage_path: String(data.path || data.staged_file?.stage_path || ''),
    stage_id: String(data.stage_id || data.staged_file?.stage_id || ''),
    size: file.size,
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
