import * as React from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  FileSpreadsheet,
  FileText,
  FolderKanban,
  Loader2,
  Menu,
  PanelLeftOpen,
  Paperclip,
  Plus,
  RotateCcw,
  Sparkles,
  Square,
  Undo2,
  Wand2,
  Wrench,
  X,
} from 'lucide-react';
import type {
  ActiveChatRun,
  AuthSession,
  ChatAttachment,
  ChatMessage,
  ChatModelOption,
  ChatThread,
  ChatToolCallCard,
  ProjectItem,
} from '../lib/api';
import {
  downloadTraceUrl,
  listChatMessages,
  listCollabRequests,
  optimizeChatPrompt,
  retryRewindMessage,
  sendChatStream,
  stopChatThread,
  uploadStageFile,
} from '../lib/api';
import { renderSafeMarkdown } from '../lib/markdown';
import { cn, copyToClipboard, formatShortTime, getEffortLabel, getToolLabel } from '../lib/utils';
import { ChatPlanCards, splitChatToolCards } from './ChatPlanCards';
import { Badge, Button, NotionSelect, Tooltip, useToast } from './ui/primitives';

interface ChatWorkspaceProps {
  activeRun?: ActiveChatRun | null;
  session: AuthSession;
  projects: ProjectItem[];
  activeThread: ChatThread | null;
  draftScope: { scope: 'project' | 'ephemeral'; projectId: string };
  messages: ChatMessage[];
  loadingMessages: boolean;
  modelOptions: ChatModelOption[];
  defaultModel: string;
  apiConfigured: boolean;
  sidebarCollapsed: boolean;
  drawerMode?: boolean;
  drawerThreads?: ChatThread[];
  uiContext?: string;
  onCloseDrawer?: () => void;
  onSelectDrawerThread?: (thread: ChatThread) => void;
  onNewDrawerThread?: () => void;
  onExpandSidebar: () => void;
  onOpenMobileSidebar: () => void;
  onThreadCreatedOrUpdated: (thread: ChatThread) => void;
  onMessagesChanged: (threadId: string) => void;
  onProjectDataMutated?: (projectId: string) => void;
  onOpenCollab?: (projectId: string) => void;
  onOpenSettings: () => void;
}

interface LiveToolItem {
  id: number;
  tool: string;
  status: 'running' | 'done' | 'error';
  duration_ms?: number;
}

interface DownloadFileInfo {
  url: string;
  filename: string;
  format: string;
  rows: number;
}

const COMPOSER_HEIGHT_KEY = 'zywoo_v2_composer_manual_height';
const EFFORT_OPTIONS = [
  { value: 'fast', label: '极速' },
  { value: 'balanced', label: '均衡' },
  { value: 'deep', label: '深度' },
];

const WRITE_TOOL_NAMES = new Set([
  'batch_upsert_master_guests',
  'batch_upsert_master_guests_tool',
  'upsert_master_guest_tool',
  'remove_master_guest_tool',
  'apply_reconcile_job',
  'set_guest_room_preferences',
  'propose_change_request',
  'prepare_business_plan',
  'execute_business_plan',
  'record_field_report',
]);

function extractDownloads(msg: ChatMessage): DownloadFileInfo[] {
  const out: DownloadFileInfo[] = [];
  const seen = new Set<string>();
  for (const tc of msg.tool_calls || []) {
    const res = tc?.result;
    if (res && typeof res === 'object') {
      const url = typeof res.download_url === 'string' ? res.download_url : '';
      if (url && !seen.has(url)) {
        seen.add(url);
        out.push({
          url,
          filename: String(res.filename || '导出文件'),
          format: String(res.format || 'FILE').toUpperCase(),
          rows: Number(res.row_count || 0),
        });
      }
      if (Array.isArray(res.files)) {
        for (const f of res.files as Array<Record<string, unknown>>) {
          const fu = typeof f?.download_url === 'string' ? f.download_url : '';
          if (fu && !seen.has(fu)) {
            seen.add(fu);
            out.push({
              url: fu,
              filename: String(f.filename || '导出文件'),
              format: String(f.format || 'XLSX').toUpperCase(),
              rows: Number(f.row_count || 0),
            });
          }
        }
      }
    }
  }
  const reLink = /\[([^\]]+)\]\((\/api\/chat\/download\/[a-f0-9]{16,32})\)/g;
  let m: RegExpExecArray | null;
  while ((m = reLink.exec(msg.content || '')) !== null) {
    const url = m[2];
    if (!seen.has(url)) {
      seen.add(url);
      const lbl = m[1].replace(/^下载\s*/, '').trim() || '导出文件';
      const extMatch = lbl.match(/\.([a-zA-Z0-9]+)$/);
      out.push({
        url,
        filename: lbl,
        format: extMatch ? extMatch[1].toUpperCase() : 'FILE',
        rows: 0,
      });
    }
  }
  return out;
}

function groupToolCalls(toolCalls: ChatToolCallCard[]) {
  const usage = toolCalls.find((t) => t.kind === 'usage') || null;
  const jobs = toolCalls.filter((t) => t.kind === 'agent_job');
  const rawTools = toolCalls.filter((t) => (t.kind === 'tool_call' || !t.kind) && t.tool);
  const grouped: Array<{ tool: string; count: number; ok: boolean; totalMs: number }> = [];
  for (const tc of rawTools) {
    const name = String(tc.tool || '');
    const last = grouped[grouped.length - 1];
    if (last && last.tool === name) {
      last.count += 1;
      last.totalMs += Number(tc.duration_ms || 0);
      if (tc.ok === false) last.ok = false;
    } else {
      grouped.push({
        tool: name,
        count: 1,
        ok: tc.ok !== false,
        totalMs: Number(tc.duration_ms || 0),
      });
    }
  }
  return { usage, jobs, grouped, totalCount: rawTools.length };
}

function ToolCallsFold({ toolCalls }: { toolCalls: ChatToolCallCard[] }) {
  const [open, setOpen] = React.useState(false);
  const { usage, jobs, grouped, totalCount } = React.useMemo(() => groupToolCalls(toolCalls), [toolCalls]);
  if (!totalCount && !jobs.length && !usage) return null;

  const previewNames = grouped
    .slice(0, 3)
    .map((g) => getToolLabel(g.tool))
    .join(' · ');

  return (
    <div className="mt-2.5 space-y-1.5">
      {jobs.map((j, idx) => (
        <div
          key={idx}
          className="inline-flex items-center gap-2 rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-1 text-[12px] text-[var(--text-secondary)]"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-[var(--status-amber)]" />
          <span>
            已入后台队列 <code className="font-mono text-[11.5px]">{j.job_id}</code> · {j.status || 'queued'}
          </span>
        </div>
      ))}

      {totalCount > 0 && (
        <div className="rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)]/70">
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left text-[12px] text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
          >
            {open ? (
              <ChevronDown className="h-3.5 w-3.5 shrink-0 opacity-70" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-70" />
            )}
            <Wrench className="h-3 w-3 shrink-0 opacity-65" />
            <span className="font-medium tabular-nums shrink-0">已调用 {totalCount} 次工具</span>
            <span className="min-w-0 flex-1 truncate text-[var(--text-tertiary)]">
              {previewNames}
              {grouped.length > 3 ? ' …' : ''}
            </span>
          </button>
          {open && (
            <div className="border-t border-[var(--border-hairline)] px-3 py-2 space-y-1">
              {grouped.map((g, i) => (
                <div key={`${g.tool}-${i}`} className="flex items-center justify-between text-[12px]">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className={cn(
                        'h-1.5 w-1.5 rounded-full shrink-0',
                        g.ok ? 'bg-[var(--status-green)]' : 'bg-[var(--status-red)]',
                      )}
                    />
                    <span className="truncate text-[var(--text-primary)]">{getToolLabel(g.tool)}</span>
                    {g.count > 1 && (
                      <span className="rounded bg-[var(--bg-hover)] px-1 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                        ×{g.count}
                      </span>
                    )}
                  </div>
                  {g.totalMs > 0 && (
                    <span className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                      {g.totalMs >= 1000 ? `${(g.totalMs / 1000).toFixed(1)}s` : `${g.totalMs}ms`}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {usage && Number(usage.total_tokens || 0) > 0 && (
        <div className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
          用量 {Number(usage.total_tokens || 0).toLocaleString()} tok（入{' '}
          {Number(usage.input_tokens || 0).toLocaleString()} / 出{' '}
          {Number(usage.output_tokens || 0).toLocaleString()}
          {usage.cached_tokens ? ` / 缓存 ${Number(usage.cached_tokens).toLocaleString()}` : ''}）
          {usage.latency_ms ? ` · ${(Number(usage.latency_ms) / 1000).toFixed(1)}s` : ''}
        </div>
      )}
    </div>
  );
}

const MarkdownContent = React.memo(function MarkdownContent({ content }: { content: string }) {
  const html = React.useMemo(() => renderSafeMarkdown(content), [content]);
  return <div className="notion-prose" dangerouslySetInnerHTML={{ __html: html }} />;
});

export function ChatWorkspace({
  session,
  projects,
  activeThread,
  draftScope,
  messages,
  activeRun,
  loadingMessages,
  modelOptions,
  defaultModel,
  apiConfigured,
  sidebarCollapsed,
  drawerMode = false,
  drawerThreads = [],
  uiContext = '',
  onCloseDrawer,
  onSelectDrawerThread,
  onNewDrawerThread,
  onExpandSidebar,
  onOpenMobileSidebar,
  onThreadCreatedOrUpdated,
  onMessagesChanged,
  onProjectDataMutated,
  onOpenCollab,
  onOpenSettings,
}: ChatWorkspaceProps) {
  const { toast } = useToast();
  const qc = useQueryClient();

  const [input, setInput] = React.useState('');
  const [attachments, setAttachments] = React.useState<ChatAttachment[]>([]);
  const [uploading, setUploading] = React.useState(false);
  const [dragOver, setDragOver] = React.useState(false);
  const [selectedModel, setSelectedModel] = React.useState(defaultModel || '');
  const [selectedEffort, setSelectedEffort] = React.useState('balanced');

  // 顶部直观拖拽调高（null 表示自动随文字高度伸缩）
  const [manualHeight, setManualHeight] = React.useState<number | null>(() => {
    try {
      const saved = Number(localStorage.getItem(COMPOSER_HEIGHT_KEY) || 0);
      return saved >= 60 && saved <= 360 ? saved : null;
    } catch {
      return null;
    }
  });
  const [resizingComposer, setResizingComposer] = React.useState(false);

  // 流式状态
  const [streaming, setStreaming] = React.useState(false);
  const [streamingThreadId, setStreamingThreadId] = React.useState('');
  const [optimisticUserMsg, setOptimisticUserMsg] = React.useState<ChatMessage | null>(null);
  const [streamText, setStreamText] = React.useState('');
  const [liveTools, setLiveTools] = React.useState<LiveToolItem[]>([]);
  const [copiedMsgId, setCopiedMsgId] = React.useState<string>('');
  const [composerFocused, setComposerFocused] = React.useState(false);
  const [polishing, setPolishing] = React.useState(false);
  const [lastRawDraft, setLastRawDraft] = React.useState('');

  const abortRef = React.useRef<AbortController | null>(null);
  const composingRef = React.useRef(false);
  const scrollEndRef = React.useRef<HTMLDivElement | null>(null);
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const liveToolIdRef = React.useRef(1);

  React.useEffect(() => {
    if (activeThread) {
      setSelectedModel(activeThread.model || defaultModel || modelOptions[0]?.value || '');
      setSelectedEffort(activeThread.effort || 'balanced');
    } else {
      setSelectedModel((prev) => prev || defaultModel || modelOptions[0]?.value || '');
    }
  }, [activeThread, defaultModel, modelOptions]);

  React.useEffect(() => {
    setOptimisticUserMsg(null);
    setStreamText('');
    setLiveTools([]);
  }, [activeThread?.thread_id]);

  // 自动增高：未手动拉高时，随输入行数平滑伸缩（54px ~ 240px）
  React.useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    if (manualHeight !== null) {
      el.style.height = `${manualHeight}px`;
      return;
    }
    el.style.height = 'auto';
    const nextH = Math.max(54, Math.min(240, el.scrollHeight));
    el.style.height = `${nextH}px`;
  }, [input, manualHeight]);

  // 自动滚底
  React.useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: streaming ? 'auto' : 'smooth', block: 'end' });
  }, [messages.length, optimisticUserMsg, streamText, liveTools.length, streaming]);

  // 顶部拖拽把手：向上拖增高、向下拖收窄（符合底部输入盒直觉）
  const startTopResize = (e: React.MouseEvent<HTMLDivElement>) => {
    e.preventDefault();
    const startY = e.clientY;
    const startH = textareaRef.current?.offsetHeight || manualHeight || 64;
    setResizingComposer(true);
    let latestH = startH;

    const onMove = (ev: MouseEvent) => {
      const deltaY = startY - ev.clientY; // 鼠标往上移，deltaY > 0，高度增加
      latestH = Math.max(54, Math.min(360, Math.round(startH + deltaY)));
      setManualHeight(latestH);
    };
    const onUp = () => {
      setResizingComposer(false);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      try {
        localStorage.setItem(COMPOSER_HEIGHT_KEY, String(latestH));
      } catch {
        // ignore
      }
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const resetAutoHeight = () => {
    setManualHeight(null);
    try {
      localStorage.removeItem(COMPOSER_HEIGHT_KEY);
    } catch {
      // ignore
    }
  };

  const effectiveScope = activeThread ? (activeThread.scope === 'project' ? 'project' : 'ephemeral') : draftScope.scope;
  const effectiveProjectId = activeThread ? activeThread.project_id : draftScope.projectId;
  const activeProject = React.useMemo(
    () => projects.find((p) => p.id === effectiveProjectId) || null,
    [projects, effectiveProjectId],
  );

  const handleFilesSelected = async (files: FileList | File[]) => {
    const arr = Array.from(files || []);
    if (!arr.length) return;
    if (fileInputRef.current) fileInputRef.current.value = '';
    const taskId = effectiveScope === 'project' ? effectiveProjectId : '';

    // 0 延迟即时反馈：先渲染本地缩略图/占位卡片并叠加转圈，随后并发上传
    const jobs = arr.map((f, idx) => {
      const isImg = f.type.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp)$/i.test(f.name);
      const localId = `att_${Date.now()}_${idx}_${Math.random().toString(36).slice(2, 7)}`;
      const previewUrl = isImg ? URL.createObjectURL(f) : undefined;
      const placeholder: ChatAttachment = {
        local_id: localId,
        name: f.name,
        stage_path: '',
        size: f.size,
        is_image: isImg,
        preview_url: previewUrl,
        upload_status: 'uploading',
      };
      return { file: f, localId, previewUrl, placeholder };
    });

    setAttachments((prev) => [...prev, ...jobs.map((j) => j.placeholder)]);
    setUploading(true);

    let failedCount = 0;
    let firstErrMsg = '';
    try {
      await Promise.all(
        jobs.map(async ({ file, localId, previewUrl }) => {
          try {
            const staged = await uploadStageFile(file, taskId, previewUrl);
            setAttachments((prev) =>
              prev.map((item) =>
                item.local_id === localId
                  ? { ...staged, local_id: localId, upload_status: 'done' }
                  : item,
              ),
            );
          } catch (err) {
            failedCount += 1;
            const msg = err instanceof Error ? err.message : '上传失败';
            if (!firstErrMsg) firstErrMsg = msg;
            setAttachments((prev) =>
              prev.map((item) =>
                item.local_id === localId
                  ? { ...item, upload_status: 'error', upload_error: msg }
                  : item,
              ),
            );
          }
        }),
      );
      if (failedCount > 0) {
        toast(`有 ${failedCount} 个附件上传失败：${firstErrMsg}`, 'error');
      }
    } finally {
      setUploading(false);
    }
  };

  // 支持 Ctrl+V 直接粘贴截图和文件
  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const dt = e.clipboardData;
    if (!dt) return;
    const files: File[] = [];
    if (dt.items && dt.items.length > 0) {
      for (const item of Array.from(dt.items)) {
        if (item.kind === 'file') {
          const raw = item.getAsFile();
          if (raw) {
            if (!raw.name || raw.name === 'image.png') {
              const ext = (raw.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
              const now = new Date();
              const stamp = `${String(now.getHours()).padStart(2, '0')}${String(now.getMinutes()).padStart(2, '0')}${String(now.getSeconds()).padStart(2, '0')}`;
              files.push(new File([raw], `粘贴图片_${stamp}.${ext}`, { type: raw.type || 'image/png' }));
            } else {
              files.push(raw);
            }
          }
        }
      }
    } else if (dt.files && dt.files.length > 0) {
      files.push(...Array.from(dt.files));
    }
    if (files.length > 0) {
      e.preventDefault();
      handleFilesSelected(files);
    }
  };

  const removeAttachment = (idx: number) => {
    setAttachments((prev) => {
      const target = prev[idx];
      if (target?.preview_url) {
        try {
          URL.revokeObjectURL(target.preview_url);
        } catch {
          // ignore
        }
      }
      return prev.filter((_, i) => i !== idx);
    });
  };

  const handleSend = async (overrideText?: string, overrideAttachments?: ChatAttachment[]) => {
    if (streaming || activeRun?.running) return;
    const textToSend = (overrideText !== undefined ? overrideText : input).trim();
    const attToSend = overrideAttachments !== undefined ? overrideAttachments : attachments;
    if (attToSend.some((a) => a.upload_status === 'uploading')) {
      toast('附件正在上传，请稍候…', 'neutral');
      return;
    }
    if (attToSend.some((a) => a.upload_status === 'error')) {
      toast('请先移除上传失败的附件后再发送', 'error');
      return;
    }
    if (!textToSend && attToSend.length === 0) return;

    const cleanAtts = attToSend.map(({ name, stage_path, stage_id, size }) => ({
      name,
      stage_path,
      stage_id,
      size,
    }));

    const tempUser: ChatMessage = {
      msg_id: `local_${Date.now()}`,
      role: 'user',
      content: textToSend,
      attachments: attToSend,
      created_at: new Date().toISOString(),
    };

    if (overrideText === undefined) setInput('');
    if (overrideAttachments === undefined) setAttachments([]);

    setOptimisticUserMsg(tempUser);
    setStreamText('');
    setLiveTools([]);
    setStreaming(true);
    setStreamingThreadId(activeThread?.thread_id || '__new__');

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    let resolvedThreadId = activeThread?.thread_id || '';
    let hadWriteTool = false;

    try {
      await sendChatStream(
        {
          thread_id: resolvedThreadId || undefined,
          scope: effectiveScope,
          project_id: effectiveScope === 'project' ? effectiveProjectId : '',
          content: textToSend,
          ui_context: drawerMode && effectiveScope === 'project' && uiContext ? uiContext : undefined,
          attachments: cleanAtts,
          model: selectedModel || defaultModel,
          effort: selectedEffort,
        },
        {
          onMeta: (meta) => {
            if (meta.user_message?.msg_id) {
              setOptimisticUserMsg((prev) => (prev ? { ...prev, msg_id: meta.user_message!.msg_id } : prev));
            }
            if (meta.thread?.thread_id) {
              resolvedThreadId = meta.thread.thread_id;
              setStreamingThreadId(meta.thread.thread_id);
              onThreadCreatedOrUpdated(meta.thread);
            }
          },
          onDelta: (chunk) => {
            setStreamText((prev) => prev + chunk);
          },
          onToolStart: (ev) => {
            if (WRITE_TOOL_NAMES.has(ev.tool)) hadWriteTool = true;
            const id = liveToolIdRef.current++;
            setLiveTools((prev) => [...prev, { id, tool: ev.tool, status: 'running' }]);
          },
          onToolDone: (ev) => {
            if (WRITE_TOOL_NAMES.has(ev.tool)) hadWriteTool = true;
            setLiveTools((prev) => {
              const next = [...prev];
              for (let i = next.length - 1; i >= 0; i--) {
                if (next[i].tool === ev.tool && next[i].status === 'running') {
                  next[i] = {
                    ...next[i],
                    status: ev.ok === false ? 'error' : 'done',
                    duration_ms: ev.duration_ms,
                  };
                  return next;
                }
              }
              return [
                ...next,
                {
                  id: liveToolIdRef.current++,
                  tool: ev.tool,
                  status: ev.ok === false ? 'error' : 'done',
                  duration_ms: ev.duration_ms,
                },
              ];
            });
          },
          onDone: (done) => {
            if (done.thread?.thread_id) {
              resolvedThreadId = done.thread.thread_id;
              onThreadCreatedOrUpdated(done.thread);
              onMessagesChanged(done.thread.thread_id);
            }
            const tcs = done.assistant_message?.tool_calls || [];
            if (hadWriteTool || tcs.some((tc) => tc.tool && WRITE_TOOL_NAMES.has(tc.tool))) {
              const pid = done.thread?.project_id || effectiveProjectId;
              if (pid) onProjectDataMutated?.(pid);
            }
          },
          onError: (errMsg) => {
            toast(errMsg, 'error');
          },
        },
        ctrl.signal,
      );
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') {
        toast('已停止生成', 'neutral');
      } else {
        toast(err instanceof Error ? err.message : '发送失败，请重试', 'error');
      }
      if (resolvedThreadId) {
        onMessagesChanged(resolvedThreadId);
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setStreamingThreadId('');
      setOptimisticUserMsg(null);
      setStreamText('');
      setLiveTools([]);
    }
  };

  const handlePolish = async () => {
    const raw = input.trim();
    if (!raw || polishing || streaming) return;
    setPolishing(true);
    try {
      const pid = activeThread
        ? activeThread.scope === 'project'
          ? activeThread.project_id
          : ''
        : draftScope.scope === 'project'
          ? draftScope.projectId
          : '';
      const proj = pid ? projects.find((x) => x.id === pid) : null;
      const contextHint = proj ? `当前处于项目「${proj.title}」协同工作台对话` : '当前处于通用临时对话';
      const res = await optimizeChatPrompt(raw, contextHint);
      if (!res.ok || !res.optimized) {
        toast(res.error || '提示词润色失败', 'error');
        return;
      }
      setLastRawDraft(raw);
      setInput(String(res.optimized).trim());
      toast('已润色提示词，可随时点「撤回润色」还原', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : '润色请求异常', 'error');
    } finally {
      setPolishing(false);
    }
  };

  const handleUndoPolish = () => {
    if (!lastRawDraft) return;
    setInput(lastRawDraft);
    setLastRawDraft('');
    toast('已还原润色前文本', 'neutral');
  };

  const handleStop = async () => {
    const tid = activeThread?.thread_id || streamingThreadId || '';
    abortRef.current?.abort();
    setStreaming(false);
    setStreamingThreadId('');
    setOptimisticUserMsg(null);
    if (tid && tid !== '__new__') {
      stopChatThread(tid)
        .then(() => onMessagesChanged(tid))
        .catch(() => {});
    }
  };

  const handleRetry = async (msg: ChatMessage) => {
    if (!activeThread || streaming || activeRun?.running) return;
    try {
      const res = await retryRewindMessage(activeThread.thread_id, msg.msg_id);
      qc.setQueryData(
        ['chat-messages', activeThread.thread_id],
        (prev: { ok?: boolean; thread?: ChatThread; messages?: ChatMessage[]; active_run?: ActiveChatRun | null } | undefined) => {
          if (!prev || !Array.isArray(prev.messages)) return prev;
          const idx = prev.messages.findIndex((m) => m.msg_id === msg.msg_id);
          const nextMsgs = idx >= 0 ? prev.messages.slice(0, idx) : prev.messages;
          return { ...prev, messages: nextMsgs };
        },
      );
      await qc.invalidateQueries({ queryKey: ['chat-messages', activeThread.thread_id] });
      qc.invalidateQueries({ queryKey: ['chat-threads'] });
      await handleSend(res.content, res.attachments || []);
    } catch (err) {
      toast(err instanceof Error ? err.message : '重新生成失败', 'error');
    }
  };

  const handleCopy = async (msg: ChatMessage) => {
    const ok = await copyToClipboard(msg.content || '');
    if (ok) {
      setCopiedMsgId(msg.msg_id);
      toast('已复制到剪贴板', 'success');
      window.setTimeout(() => setCopiedMsgId((id) => (id === msg.msg_id ? '' : id)), 1800);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const displayedMessages = React.useMemo(() => {
    if (!optimisticUserMsg) return messages;
    const byId = optimisticUserMsg.msg_id
      ? messages.some((m) => m.msg_id === optimisticUserMsg.msg_id)
      : false;
    const lastMsg = messages[messages.length - 1];
    const byTrailingUser =
      Boolean(lastMsg) &&
      lastMsg.role === 'user' &&
      lastMsg.content === optimisticUserMsg.content;
    return byId || byTrailingUser ? messages : [...messages, optimisticUserMsg];
  }, [messages, optimisticUserMsg]);

  const starterPrompts =
    effectiveScope === 'project'
      ? [
          { title: '项目态势与缺项核查', text: '帮我汇总当前项目的人数、各部门分布以及资料缺项情况。' },
          { title: '交通时刻与余票查询', text: '帮我查一下最近几天的热门航班或 12306 动车时刻及余票。' },
          { title: '住宿与房型缺口统计', text: '统计当前所有嘉宾按日期的住宿晚数和房型需求明细。' },
        ]
      : [
          { title: '联网检索实时信息', text: '帮我联网查询下近期黑河机场冬春航季航班动态与当地天气。' },
          { title: '活动文稿撰写与润色', text: '帮我起草一份简洁得体的活动欢迎辞提纲，偏向正式但有温度。' },
          { title: '上传表格分析加工', text: '我准备上传一份 Excel 表格，请帮我做字段清洗、分类统计并输出新表。' },
        ];

  const selectModelOptions = React.useMemo(() => {
    if (modelOptions.length > 0) {
      return modelOptions.map((m) => ({ value: m.value, label: m.label }));
    }
    return defaultModel ? [{ value: defaultModel, label: defaultModel }] : [];
  }, [modelOptions, defaultModel]);

  return (
    <div
      className="relative flex min-w-0 flex-1 flex-col bg-[var(--bg-canvas)] h-full"
      onDragOver={(e) => {
        e.preventDefault();
        if (!dragOver) setDragOver(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDragOver(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        if (e.dataTransfer.files?.length) {
          handleFilesSelected(e.dataTransfer.files);
        }
      }}
    >
      {dragOver && (
        <div className="pointer-events-none absolute inset-3 z-30 flex items-center justify-center rounded-[12px] border-2 border-dashed border-[var(--accent)] bg-[var(--accent-soft)]/80 backdrop-blur-[2px]">
          <div className="flex items-center gap-2 rounded-[8px] bg-[var(--bg-elevated)] px-4 py-2.5 text-[13.5px] font-medium text-[var(--accent-text)] shadow-[var(--shadow-popover)]">
            <Paperclip className="h-4 w-4" />
            <span>松开鼠标添加到当前对话</span>
          </div>
        </div>
      )}

      {/* 顶栏：抽屉同屏模式 vs 全屏模式 */}
      {drawerMode ? (
        <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-3">
          <div className="flex min-w-0 items-center gap-1.5">
            <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent)]" />
            <span className="text-[13px] font-semibold text-[var(--text-primary)] shrink-0">AI 同屏助手</span>
            {uiContext && (
              <Tooltip content={uiContext} side="bottom">
                <span className="inline-flex h-2 w-2 shrink-0 rounded-full bg-[var(--status-green)]" />
              </Tooltip>
            )}
            {drawerThreads.length > 0 && onSelectDrawerThread && (
              <NotionSelect
                size="sm"
                value={activeThread?.thread_id || '__new__'}
                onValueChange={(val) => {
                  if (val === '__new__') {
                    onNewDrawerThread?.();
                  } else {
                    const hit = drawerThreads.find((t) => t.thread_id === val);
                    if (hit) onSelectDrawerThread(hit);
                  }
                }}
                options={[
                  { value: '__new__', label: '+ 新建项目对话' },
                  ...drawerThreads.slice(0, 15).map((t) => ({
                    value: t.thread_id,
                    label: t.title || '未命名会话',
                  })),
                ]}
                className="max-w-[175px] border-transparent bg-transparent hover:bg-[var(--bg-hover)]"
              />
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {onNewDrawerThread && (
              <Tooltip content="新建对话" side="bottom">
                <button
                  type="button"
                  onClick={onNewDrawerThread}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <Plus className="h-3.5 w-3.5" />
                </button>
              </Tooltip>
            )}
            {onCloseDrawer && (
              <Tooltip content="收起 AI 侧边栏" side="bottom">
                <button
                  type="button"
                  onClick={onCloseDrawer}
                  className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="h-4 w-4" />
                </button>
              </Tooltip>
            )}
          </div>
        </header>
      ) : (
        <header className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] px-3 md:px-4">
          <div className="flex min-w-0 items-center gap-1.5">
            <button
              type="button"
              onClick={onOpenMobileSidebar}
              aria-label="打开菜单"
              className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] md:hidden cursor-pointer"
            >
              <Menu className="h-4 w-4" />
            </button>

            {sidebarCollapsed && (
              <Tooltip content="展开侧边栏" side="bottom">
                <button
                  type="button"
                  onClick={onExpandSidebar}
                  aria-label="展开侧边栏"
                  className="hidden md:inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <PanelLeftOpen className="h-4 w-4" />
                </button>
              </Tooltip>
            )}

            <div className="flex min-w-0 items-center gap-1.5 text-[13px]">
              {effectiveScope === 'project' ? (
                <span className="inline-flex items-center gap-1 text-[var(--text-secondary)] shrink-0">
                  <FolderKanban className="h-3.5 w-3.5 opacity-75" />
                  <span className="max-w-[160px] truncate">{activeProject?.title || '项目空间'}</span>
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 text-[var(--text-secondary)] shrink-0">
                  <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" />
                  <span>临时对话</span>
                </span>
              )}
              {activeThread?.title && (
                <>
                  <span className="text-[var(--text-tertiary)]">/</span>
                  <span className="truncate font-medium text-[var(--text-primary)]">{activeThread.title}</span>
                </>
              )}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {!apiConfigured && session.is_admin && (
              <Button size="sm" variant="secondary" onClick={onOpenSettings}>
                配置模型 API
              </Button>
            )}
            {activeThread && session.is_admin && (
              <Tooltip content="导出当前会话完整运行日志 (.jsonl)" side="bottom">
                <a
                  href={downloadTraceUrl({ threadId: activeThread.thread_id })}
                  className="inline-flex h-7 items-center gap-1 rounded-[6px] px-2 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">导出日志</span>
                </a>
              </Tooltip>
            )}
          </div>
        </header>
      )}

      {/* 对话滚动画布 */}
      <main className={cn('flex-1 overflow-y-auto', drawerMode ? 'px-3.5 py-4' : 'px-4 py-6')}>
        <div className={cn('mx-auto w-full', drawerMode ? 'max-w-none' : 'max-w-[760px]')}>
          {loadingMessages && !displayedMessages.length ? (
            <div className="flex items-center justify-center py-20 text-[13px] text-[var(--text-tertiary)] gap-2">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>正在加载对话…</span>
            </div>
          ) : displayedMessages.length === 0 ? (
            <div className={cn('mx-auto', drawerMode ? 'pt-4 pb-4' : 'max-w-[640px] pt-10 pb-8')}>
              <div className="mb-3 inline-flex h-9 w-9 items-center justify-center rounded-[10px] bg-[var(--bg-subtle)] border border-[var(--border-hairline)]">
                <Sparkles className="h-4.5 w-4.5 text-[var(--accent)]" />
              </div>
              <h1 className={cn('font-semibold tracking-tight text-[var(--text-primary)]', drawerMode ? 'text-[17px]' : 'text-[22px]')}>
                {effectiveScope === 'project' && activeProject ? activeProject.title : '有什么可以帮你？'}
              </h1>
              <p className="mt-1.5 text-[13px] text-[var(--text-secondary)]">
                {drawerMode
                  ? '直接基于当前项目数据提问、核查或改表，改完后左侧表格会自动刷新。'
                  : effectiveScope === 'project'
                    ? '已接入项目总表、参考表、交通时刻、沙箱制表与联网搜索。'
                    : '无项目上下文的轻量助手，支持联网搜索、交通查询、文稿润色与上传表格分析。'}
              </p>

              <div className={cn('mt-5 grid gap-2', drawerMode ? 'grid-cols-1' : 'sm:grid-cols-3')}>
                {starterPrompts.map((item) => (
                  <button
                    key={item.title}
                    type="button"
                    onClick={() => handleSend(item.text)}
                    className="group flex flex-col items-start rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3 text-left transition-all duration-150 hover:border-[var(--border-default)] hover:bg-[var(--bg-subtle)] cursor-pointer"
                  >
                    <span className="text-[13px] font-medium text-[var(--text-primary)] group-hover:text-[var(--accent-text)] transition-colors">
                      {item.title}
                    </span>
                    <span className="mt-1 line-clamp-2 text-[12px] leading-relaxed text-[var(--text-secondary)]">
                      {item.text}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="space-y-6 pb-6">
              {(() => {
                const lastUserMsgId = [...displayedMessages].reverse().find((m) => m.role === 'user' && !m.msg_id.startsWith('local_'))?.msg_id || '';
                return displayedMessages.map((msg) => {
                if (msg.role === 'user') {
                  return (
                    <div key={msg.msg_id} className="group flex justify-end">
                      <div className="max-w-[88%] space-y-1.5">
                        {msg.attachments && msg.attachments.length > 0 && (
                          <div className="flex flex-wrap justify-end gap-1.5">
                            {msg.attachments.map((att, idx) => (
                              <span
                                key={`${att.name}-${idx}`}
                                className="inline-flex items-center gap-1.5 rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2 py-1 text-[12px] text-[var(--text-secondary)]"
                              >
                                {att.preview_url ? (
                                  <img
                                    src={att.preview_url}
                                    alt={att.name}
                                    className="h-5 w-5 rounded object-cover"
                                  />
                                ) : (
                                  <FileText className="h-3.5 w-3.5 shrink-0 opacity-70" />
                                )}
                                <span className="max-w-[180px] truncate">{att.name}</span>
                              </span>
                            ))}
                          </div>
                        )}
                        {msg.content && (
                          <div className="rounded-[12px] bg-[var(--bg-user-bubble)] px-3.5 py-2 text-[14px] leading-relaxed text-[var(--text-primary)] whitespace-pre-wrap break-words">
                            {msg.content}
                          </div>
                        )}
                        {activeThread && !streaming && msg.msg_id === lastUserMsgId && (
                          <div className="mt-1 flex justify-end opacity-0 group-hover:opacity-100 transition-opacity">
                            <button
                              type="button"
                              onClick={() => handleRetry(msg)}
                              className="inline-flex h-6 items-center gap-1 rounded-[5px] px-1.5 text-[11.5px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                            >
                              <RotateCcw className="h-3 w-3" />
                              <span>重试</span>
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                }

                const downloads = extractDownloads(msg);
                const isError = msg.status === 'error';

                return (
                  <div key={msg.msg_id} className="group">
                    <div className="mb-1.5 flex items-center gap-2">
                      <span className="inline-flex h-5 w-5 items-center justify-center rounded-[5px] bg-[var(--bg-subtle)] border border-[var(--border-hairline)]">
                        <Sparkles className="h-3 w-3 text-[var(--accent)]" />
                      </span>
                      <span className="text-[12.5px] font-medium text-[var(--text-secondary)]">AI 助手</span>
                      {isError && <Badge tone="red">异常</Badge>}
                    </div>

                    <div className={drawerMode ? 'pl-1' : 'pl-7'}>
                      <MarkdownContent content={msg.content || ''} />

                      {downloads.length > 0 && (
                        <div className="mt-3 flex flex-wrap gap-2">
                          {downloads.map((f) => (
                            <a
                              key={f.url}
                              href={f.url}
                              download={f.filename}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="flex items-center gap-2.5 rounded-[8px] border border-[var(--border-default)] bg-[var(--bg-elevated)] px-3 py-2 transition-colors hover:bg-[var(--bg-hover)]"
                            >
                              <FileSpreadsheet className="h-4 w-4 shrink-0 text-[var(--status-green)]" />
                              <div className="min-w-0">
                                <div className="max-w-[220px] truncate text-[13px] font-medium text-[var(--text-primary)]">
                                  {f.filename}
                                </div>
                                <div className="text-[11.5px] text-[var(--text-tertiary)] tabular-nums">
                                  {f.format}
                                  {f.rows > 0 ? ` · ${f.rows} 行` : ''} · 点击下载
                                </div>
                              </div>
                              <Download className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
                            </a>
                          ))}
                        </div>
                      )}

                      {msg.tool_calls && msg.tool_calls.length > 0 && (() => {
                        const { primaryCards, foldedTools } = splitChatToolCards(msg.tool_calls);
                        const effPid =
                          activeThread?.scope === 'project'
                            ? activeThread.project_id
                            : draftScope.scope === 'project'
                              ? draftScope.projectId
                              : '';
                        const receiptStatuses: Record<string, string> = {};
                        for (const m of messages) {
                          const txt = String(m.content || '');
                          if (!txt.includes('[系统回执]')) continue;
                          const matches = txt.match(/bp_[a-zA-Z0-9_]+/g);
                          if (!matches) continue;
                          const stVal = /撤销|回滚/.test(txt)
                            ? 'rolled_back'
                            : /驳回/.test(txt)
                              ? 'rejected'
                              : /确认|执行|落库/.test(txt)
                                ? 'applied'
                                : '';
                          if (stVal) {
                            for (const id of matches) receiptStatuses[id] = stVal;
                          }
                        }
                        return (
                          <>
                            <ChatPlanCards
                              cards={primaryCards}
                              projectId={effPid}
                              threadId={activeThread?.thread_id || ''}
                              resolvedPlanStatuses={receiptStatuses}
                              onOpenCollab={onOpenCollab}
                              onProjectDataMutated={onProjectDataMutated}
                              onMessagesChanged={onMessagesChanged}
                            />
                            {foldedTools.length > 0 && <ToolCallsFold toolCalls={foldedTools} />}
                          </>
                        );
                      })()}

                      <div className="mt-2 flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--text-tertiary)]">
                        {msg.model && <span className="font-mono max-w-[160px] truncate">{msg.model}</span>}
                        {msg.effort && <span>{getEffortLabel(msg.effort)}</span>}
                        {msg.created_at && <span className="tabular-nums">{formatShortTime(msg.created_at)}</span>}

                        <div className="flex items-center gap-0.5 ml-1">
                          <button
                            type="button"
                            onClick={() => handleCopy(msg)}
                            className="inline-flex h-6 items-center gap-1 rounded-[5px] px-1.5 text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                          >
                            {copiedMsgId === msg.msg_id ? (
                              <Check className="h-3 w-3 text-[var(--status-green)]" />
                            ) : (
                              <Copy className="h-3 w-3" />
                            )}
                            <span>{copiedMsgId === msg.msg_id ? '已复制' : '复制'}</span>
                          </button>

                          {session.is_admin && activeThread && !msg.msg_id.startsWith('local_') && (
                            <a
                              href={downloadTraceUrl({ threadId: activeThread.thread_id, msgId: msg.msg_id })}
                              className="inline-flex h-6 items-center gap-1 rounded-[5px] px-1.5 text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
                              title="导出仅包含本轮问答与工具调用的 .jsonl 日志"
                            >
                              <Download className="h-3 w-3" />
                              <span>本轮日志</span>
                            </a>
                          )}

                        </div>
                      </div>
                    </div>
                  </div>
                );
              });
              })()}

              {streaming && (!streamingThreadId || streamingThreadId === (activeThread?.thread_id || '__new__')) && (
                <div>
                  <div className="mb-1.5 flex items-center gap-2">
                    <span className="inline-flex h-5 w-5 items-center justify-center rounded-[5px] bg-[var(--accent-soft)]">
                      <Loader2 className="h-3 w-3 animate-spin text-[var(--accent)]" />
                    </span>
                    <span className="text-[12.5px] font-medium text-[var(--text-secondary)]">正在思考与执行…</span>
                  </div>
                  <div className={cn('space-y-2.5', drawerMode ? 'pl-1' : 'pl-7')}>
                    {liveTools.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {liveTools.map((lt) => (
                          <span
                            key={lt.id}
                            className="inline-flex items-center gap-1.5 rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-1 text-[12px] text-[var(--text-secondary)]"
                          >
                            {lt.status === 'running' ? (
                              <Loader2 className="h-3 w-3 animate-spin text-[var(--accent)]" />
                            ) : (
                              <span
                                className={cn(
                                  'h-1.5 w-1.5 rounded-full',
                                  lt.status === 'error' ? 'bg-[var(--status-red)]' : 'bg-[var(--status-green)]',
                                )}


                              />
                            )}
                            <span>{getToolLabel(lt.tool)}</span>
                            {lt.duration_ms ? (
                              <span className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                                {(lt.duration_ms / 1000).toFixed(1)}s
                              </span>
                            ) : null}
                          </span>
                        ))}
                      </div>
                    )}
                    {streamText ? (
                      <MarkdownContent content={streamText} />
                    ) : (
                      <div className="text-[13px] text-[var(--text-tertiary)]">正在组织回复…</div>
                    )}
                  </div>
                </div>
              )}

              {!streaming && activeRun?.running && (
                <div>
                  <div className="mb-1.5 flex items-center gap-2">
                    <span className="inline-flex h-5 w-5 items-center justify-center rounded-[5px] bg-[var(--accent-soft)]">
                      <Loader2 className="h-3 w-3 animate-spin text-[var(--accent)]" />
                    </span>
                    <span className="text-[12.5px] font-medium text-[var(--text-secondary)]">后台仍在生成中，已自动续接…</span>
                  </div>
                  <div className={cn('space-y-2.5', drawerMode ? 'pl-1' : 'pl-7')}>
                    {(activeRun.live_tools || []).length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {activeRun.live_tools.map((lt, i) => (
                          <span
                            key={`${lt.tool}-${i}`}
                            className={cn(
                              'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px]',
                              lt.status === 'running'
                                ? 'border-[var(--accent)]/40 bg-[var(--accent-soft)] text-[var(--accent)]'
                                : 'border-[var(--border-subtle)] bg-[var(--bg-subtle)] text-[var(--text-tertiary)]',
                            )}
                          >
                            {lt.status === 'running' ? (
                              <Loader2 className="h-2.5 w-2.5 animate-spin" />
                            ) : (
                              <Check className="h-2.5 w-2.5 text-emerald-500" />
                            )}
                            <span>{getToolLabel(lt.tool)}</span>
                          </span>
                        ))}
                      </div>
                    )}
                    {activeRun.partial_text && (
                      <div className="prose-chat text-[13.5px] text-[var(--text-primary)]">
                        <MarkdownContent content={activeRun.partial_text} />
                      </div>
                    )}
                  </div>
                </div>
              )}

              {!streaming && !activeRun?.running && displayedMessages.length > 0 && displayedMessages[displayedMessages.length - 1]?.role === 'user' && (
                <div className="rounded-[8px] border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-600 dark:text-amber-300">
                  上次回复已中断，可点击上方重试按钮重新生成
                </div>
              )}

              <div ref={scrollEndRef} />
            </div>
          )}
        </div>
      </main>

      {/* 底部 Notion 悬浮输入盒（顶部中央向上拖拽调高 + 支持 Ctrl+V 贴图） */}
      <footer className={cn('shrink-0 pt-1', drawerMode ? 'px-3 pb-3' : 'px-4 pb-4')}>
        <div className={cn('mx-auto w-full', drawerMode ? 'max-w-none' : 'max-w-[760px]')}>
          <div
            className="relative rounded-[12px] bg-[var(--bg-elevated)] transition-shadow duration-150"
            style={{
              boxShadow: composerFocused || resizingComposer ? 'var(--shadow-composer-focus)' : 'var(--shadow-composer)',
            }}
          >
            {/* 顶部中央向上拖拽调高微把手（双击恢复自动高度） */}
            <div
              onMouseDown={startTopResize}
              onDoubleClick={resetAutoHeight}
              title="按住向上拖动调高输入框，双击恢复自动高度"
              className="group/drag flex h-3 w-full cursor-ns-resize items-center justify-center rounded-t-[12px] select-none"
            >
              <span
                className={cn(
                  'h-[3px] w-8 rounded-full transition-colors duration-150',
                  resizingComposer
                    ? 'bg-[var(--accent)]'
                    : 'bg-transparent group-hover/drag:bg-[var(--border-strong)]',
                )}
              />
            </div>

            {/* 已上传附件列表（图片支持缩略图预览） */}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-2 px-3.5 pb-1.5">
                {attachments.map((att, idx) =>
                  att.is_image && att.preview_url ? (
                    <div
                      key={att.local_id || `${att.stage_path}-${idx}`}
                      title={att.upload_status === 'error' ? (att.upload_error || '上传失败') : att.name}
                      className={cn(
                        'group/att relative flex items-center gap-2 rounded-[8px] border bg-[var(--bg-subtle)] p-1 pr-2 transition-colors',
                        att.upload_status === 'error'
                          ? 'border-[var(--status-red)]/60 bg-[var(--status-red-soft)]/30'
                          : 'border-[var(--border-hairline)]',
                      )}
                    >
                      <div className="relative h-10 w-10 shrink-0 overflow-hidden rounded-[5px] border border-[var(--border-hairline)]">
                        <img
                          src={att.preview_url}
                          alt={att.name}
                          className={cn(
                            'h-full w-full object-cover transition-opacity',
                            att.upload_status === 'uploading' && 'opacity-55',
                          )}
                        />
                        {att.upload_status === 'uploading' && (
                          <div className="absolute inset-0 flex items-center justify-center bg-black/35">
                            <Loader2 className="h-4 w-4 animate-spin text-white" />
                          </div>
                        )}
                      </div>
                      <div className="flex min-w-0 flex-col">
                        <span className="max-w-[120px] truncate text-[12px] text-[var(--text-primary)]">
                          {att.name}
                        </span>
                        {att.upload_status === 'uploading' && (
                          <span className="text-[10.5px] text-[var(--text-tertiary)]">上传中…</span>
                        )}
                        {att.upload_status === 'error' && (
                          <span className="max-w-[120px] truncate text-[10.5px] text-[var(--status-red)]">
                            {att.upload_error || '上传失败'}
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={() => removeAttachment(idx)}
                        aria-label="移除图片"
                        className="rounded p-0.5 text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </div>
                  ) : (
                    <span
                      key={att.local_id || `${att.stage_path}-${idx}`}
                      title={att.upload_status === 'error' ? (att.upload_error || '上传失败') : att.name}
                      className={cn(
                        'inline-flex items-center gap-1.5 rounded-[6px] border px-2 py-1 text-[12px]',
                        att.upload_status === 'error'
                          ? 'border-[var(--status-red)]/60 bg-[var(--status-red-soft)]/30 text-[var(--status-red)]'
                          : 'border-[var(--border-hairline)] bg-[var(--bg-subtle)] text-[var(--text-primary)]',
                      )}
                    >
                      {att.upload_status === 'uploading' ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--accent)]" />
                      ) : (
                        <FileText className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
                      )}
                      <span className="max-w-[160px] truncate">{att.name}</span>
                      {att.upload_status === 'uploading' && (
                        <span className="text-[10.5px] text-[var(--text-tertiary)]">上传中…</span>
                      )}
                      <button
                        type="button"
                        onClick={() => removeAttachment(idx)}
                        aria-label="移除附件"
                        className="rounded p-0.5 text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  ),
                )}
              </div>
            )}

            <textarea
              ref={textareaRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onFocus={() => setComposerFocused(true)}
              onBlur={() => setComposerFocused(false)}
              onPaste={handlePaste}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
              }}
              onKeyDown={handleKeyDown}
              placeholder={
                effectiveScope === 'project'
                  ? '输入指令，或直接 Ctrl+V 粘贴截图 / 拖拽 Excel 分析…'
                  : '问任何问题、粘贴截图，或拖拽文件处理…'
              }
              rows={2}
              className="block min-h-[54px] max-h-[360px] w-full resize-none overflow-y-auto bg-transparent px-3.5 pt-0.5 pb-1.5 text-[14px] leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none"
            />

            {/* 输入盒底部工具条（严格单行不折行） */}
            <div className="flex items-center justify-between gap-2 px-2.5 pb-2.5 pt-1">
              <div className="flex min-w-0 flex-1 items-center gap-1">
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  className="hidden"
                  onChange={(e) => e.target.files && handleFilesSelected(e.target.files)}
                />
                <Tooltip content="上传附件，或直接 Ctrl+V 粘贴图片" side="top">
                  <button
                    type="button"
                    disabled={uploading}
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex h-7 shrink-0 items-center gap-1 rounded-[6px] px-2 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer disabled:opacity-45"
                  >
                    {uploading ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Paperclip className="h-3.5 w-3.5" />
                    )}
                    {!drawerMode && <span>附件</span>}
                  </button>
                </Tooltip>

                {selectModelOptions.length > 0 && (
                  <NotionSelect
                    size="sm"
                    value={selectedModel}
                    onValueChange={setSelectedModel}
                    options={selectModelOptions}
                    className={cn(
                      'border-transparent bg-transparent hover:bg-[var(--bg-hover)] min-w-0',
                      drawerMode ? 'max-w-[140px]' : 'max-w-[200px]',
                    )}
                  />
                )}

                <NotionSelect
                  size="sm"
                  value={selectedEffort}
                  onValueChange={setSelectedEffort}
                  options={EFFORT_OPTIONS}
                  className="border-transparent bg-transparent hover:bg-[var(--bg-hover)] shrink-0"
                />
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
                {!streaming && lastRawDraft && (
                  <Tooltip content="还原润色前的原始文本" side="top">
                    <button
                      type="button"
                      onClick={handleUndoPolish}
                      className="inline-flex h-7 items-center gap-1 rounded-[6px] px-2 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                    >
                      <Undo2 className="h-3.5 w-3.5" />
                      {!drawerMode && <span>撤回润色</span>}
                    </button>
                  </Tooltip>
                )}
                {!streaming && input.trim().length > 0 && (
                  <Tooltip content="AI 润色当前输入提示词" side="top">
                    <button
                      type="button"
                      disabled={polishing}
                      onClick={handlePolish}
                      className="inline-flex h-7 items-center gap-1 rounded-[6px] px-2 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer disabled:opacity-45"
                    >
                      {polishing ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Wand2 className="h-3.5 w-3.5" />
                      )}
                      {!drawerMode && <span>{polishing ? '润色中…' : '润色'}</span>}
                    </button>
                  </Tooltip>
                )}
                {(streaming || activeRun?.running) ? (
                  <button
                    type="button"
                    onClick={() => void handleStop()}
                    className="inline-flex h-7 items-center gap-1.5 rounded-[6px] bg-[var(--status-red-soft)] px-2.5 text-[12px] font-medium text-[var(--status-red)] hover:bg-[var(--status-red)] hover:text-white transition-colors cursor-pointer"
                  >
                    <Square className="h-3 w-3 fill-current" />
                    <span>停止生成</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={Boolean(activeRun?.running) || attachments.some((a) => a.upload_status === 'uploading') || (!input.trim() && attachments.length === 0)}
                    onClick={() => handleSend()}
                    aria-label="发送消息"
                    className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] transition-all duration-150 active:scale-95 hover:bg-[var(--btn-primary-hover)] disabled:opacity-30 disabled:pointer-events-none cursor-pointer"
                  >
                    <ArrowUp className="h-4 w-4" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </footer>
    </div>
  );
}
