import * as React from 'react';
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
  RotateCcw,
  Sparkles,
  Square,
  Wrench,
  X,
} from 'lucide-react';
import type {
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
  retryRewindMessage,
  sendChatStream,
  uploadStageFile,
} from '../lib/api';
import { renderSafeMarkdown } from '../lib/markdown';
import { cn, copyToClipboard, formatShortTime, getEffortLabel, getToolLabel } from '../lib/utils';
import { Badge, Button, NotionSelect, Tooltip, useToast } from './ui/primitives';

interface ChatWorkspaceProps {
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
  onExpandSidebar: () => void;
  onOpenMobileSidebar: () => void;
  onThreadCreatedOrUpdated: (thread: ChatThread) => void;
  onMessagesChanged: (threadId: string) => void;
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

const COMPOSER_HEIGHT_KEY = 'zywoo_v2_composer_height';
const EFFORT_OPTIONS = [
  { value: 'fast', label: '极速' },
  { value: 'balanced', label: '均衡' },
  { value: 'deep', label: '深度' },
];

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
      // run_data_script 可能返回 files 列表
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
  const rawTools = toolCalls.filter((t) => !t.kind && t.tool);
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
            <span className="font-medium tabular-nums">已调用 {totalCount} 次工具</span>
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
  loadingMessages,
  modelOptions,
  defaultModel,
  apiConfigured,
  sidebarCollapsed,
  onExpandSidebar,
  onOpenMobileSidebar,
  onThreadCreatedOrUpdated,
  onMessagesChanged,
  onOpenSettings,
}: ChatWorkspaceProps) {
  const { toast } = useToast();

  const [input, setInput] = React.useState('');
  const [attachments, setAttachments] = React.useState<ChatAttachment[]>([]);
  const [uploading, setUploading] = React.useState(false);
  const [dragOver, setDragOver] = React.useState(false);
  const [selectedModel, setSelectedModel] = React.useState(defaultModel || '');
  const [selectedEffort, setSelectedEffort] = React.useState('balanced');

  // 流式状态
  const [streaming, setStreaming] = React.useState(false);
  const [optimisticUserMsg, setOptimisticUserMsg] = React.useState<ChatMessage | null>(null);
  const [streamText, setStreamText] = React.useState('');
  const [liveTools, setLiveTools] = React.useState<LiveToolItem[]>([]);
  const [copiedMsgId, setCopiedMsgId] = React.useState<string>('');
  const [composerFocused, setComposerFocused] = React.useState(false);

  const abortRef = React.useRef<AbortController | null>(null);
  const composingRef = React.useRef(false);
  const scrollEndRef = React.useRef<HTMLDivElement | null>(null);
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  const liveToolIdRef = React.useRef(1);

  // 同步当前会话的模型与思考深度
  React.useEffect(() => {
    if (activeThread) {
      setSelectedModel(activeThread.model || defaultModel || modelOptions[0]?.value || '');
      setSelectedEffort(activeThread.effort || 'balanced');
    } else {
      setSelectedModel((prev) => prev || defaultModel || modelOptions[0]?.value || '');
    }
  }, [activeThread, defaultModel, modelOptions]);

  // 切换会话时重置草稿流式显示
  React.useEffect(() => {
    setOptimisticUserMsg(null);
    setStreamText('');
    setLiveTools([]);
  }, [activeThread?.thread_id]);

  // 恢复输入框记忆高度
  React.useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    try {
      const savedH = Number(localStorage.getItem(COMPOSER_HEIGHT_KEY) || 0);
      if (savedH >= 48 && savedH <= 320) {
        el.style.height = `${savedH}px`;
      }
    } catch {
      // ignore
    }
  }, []);

  // 自动滚动到底部
  React.useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: streaming ? 'auto' : 'smooth', block: 'end' });
  }, [messages.length, optimisticUserMsg, streamText, liveTools.length, streaming]);

  const effectiveScope = activeThread ? (activeThread.scope === 'project' ? 'project' : 'ephemeral') : draftScope.scope;
  const effectiveProjectId = activeThread ? activeThread.project_id : draftScope.projectId;
  const activeProject = React.useMemo(
    () => projects.find((p) => p.id === effectiveProjectId) || null,
    [projects, effectiveProjectId],
  );

  const handleFilesSelected = async (files: FileList | File[]) => {
    const arr = Array.from(files || []);
    if (!arr.length) return;
    setUploading(true);
    try {
      for (const f of arr) {
        const staged = await uploadStageFile(f, effectiveScope === 'project' ? effectiveProjectId : '');
        setAttachments((prev) => [...prev, staged]);
      }
      toast(`已添加 ${arr.length} 个附件`, 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : '附件上传失败', 'error');
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleSend = async (overrideText?: string, overrideAttachments?: ChatAttachment[]) => {
    if (streaming) return;
    const textToSend = (overrideText !== undefined ? overrideText : input).trim();
    const attToSend = overrideAttachments !== undefined ? overrideAttachments : attachments;
    if (!textToSend && attToSend.length === 0) return;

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

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    let resolvedThreadId = activeThread?.thread_id || '';

    try {
      await sendChatStream(
        {
          thread_id: resolvedThreadId || undefined,
          scope: effectiveScope,
          project_id: effectiveScope === 'project' ? effectiveProjectId : '',
          content: textToSend,
          attachments: attToSend,
          model: selectedModel || defaultModel,
          effort: selectedEffort,
        },
        {
          onMeta: (meta) => {
            if (meta.thread?.thread_id) {
              resolvedThreadId = meta.thread.thread_id;
              onThreadCreatedOrUpdated(meta.thread);
            }
          },
          onDelta: (chunk) => {
            setStreamText((prev) => prev + chunk);
          },
          onToolStart: (ev) => {
            const id = liveToolIdRef.current++;
            setLiveTools((prev) => [...prev, { id, tool: ev.tool, status: 'running' }]);
          },
          onToolDone: (ev) => {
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
      setOptimisticUserMsg(null);
      setStreamText('');
      setLiveTools([]);
    }
  };

  const handleStop = () => {
    abortRef.current?.abort();
  };

  const handleRetry = async (msg: ChatMessage) => {
    if (!activeThread || streaming) return;
    try {
      const res = await retryRewindMessage(activeThread.thread_id, msg.msg_id);
      onMessagesChanged(activeThread.thread_id);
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
    // 中文输入法选字回车保护
    if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) {
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleTextareaMouseUp = () => {
    const el = textareaRef.current;
    if (!el) return;
    const h = el.offsetHeight;
    if (h >= 48 && h <= 360) {
      try {
        localStorage.setItem(COMPOSER_HEIGHT_KEY, String(h));
      } catch {
        // ignore
      }
    }
  };

  const displayedMessages = React.useMemo(() => {
    if (!optimisticUserMsg) return messages;
    const exists = messages.some(
      (m) => m.role === 'user' && m.content === optimisticUserMsg.content && m.msg_id === optimisticUserMsg.msg_id,
    );
    return exists ? messages : [...messages, optimisticUserMsg];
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
      className="relative flex min-w-0 flex-1 flex-col bg-[var(--bg-canvas)]"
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
      {/* 拖拽上传柔和遮罩 */}
      {dragOver && (
        <div className="pointer-events-none absolute inset-3 z-30 flex items-center justify-center rounded-[12px] border-2 border-dashed border-[var(--accent)] bg-[var(--accent-soft)]/80 backdrop-blur-[2px]">
          <div className="flex items-center gap-2 rounded-[8px] bg-[var(--bg-elevated)] px-4 py-2.5 text-[13.5px] font-medium text-[var(--accent-text)] shadow-[var(--shadow-popover)]">
            <Paperclip className="h-4 w-4" />
            <span>松开鼠标添加到当前对话</span>
          </div>
        </div>
      )}

      {/* 顶部 Notion 极简面包屑栏 */}
      <header className="flex h-11 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] px-3 md:px-4">
        <div className="flex min-w-0 items-center gap-1.5">
          {/* 移动端菜单按钮 */}
          <button
            type="button"
            onClick={onOpenMobileSidebar}
            aria-label="打开菜单"
            className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] md:hidden cursor-pointer"
          >
            <Menu className="h-4 w-4" />
          </button>

          {/* 桌面端折叠时展开侧栏按钮 */}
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

          {/* 面包屑 */}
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

      {/* 对话滚动画布 */}
      <main className="flex-1 overflow-y-auto px-4 py-6">
        <div className="mx-auto w-full max-w-[760px]">
          {loadingMessages && !displayedMessages.length ? (
            <div className="flex items-center justify-center py-24 text-[13px] text-[var(--text-tertiary)] gap-2">
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>正在加载对话…</span>
            </div>
          ) : displayedMessages.length === 0 ? (
            /* Notion 极简空态 */
            <div className="mx-auto max-w-[640px] pt-10 pb-8">
              <div className="mb-3 inline-flex h-9 w-9 items-center justify-center rounded-[10px] bg-[var(--bg-subtle)] border border-[var(--border-hairline)]">
                <Sparkles className="h-4.5 w-4.5 text-[var(--accent)]" />
              </div>
              <h1 className="text-[22px] font-semibold tracking-tight text-[var(--text-primary)]">
                {effectiveScope === 'project' && activeProject
                  ? `${activeProject.title}`
                  : '有什么可以帮你？'}
              </h1>
              <p className="mt-1.5 text-[13.5px] text-[var(--text-secondary)]">
                {effectiveScope === 'project'
                  ? '已接入项目总表、参考表、交通时刻、沙箱制表与联网搜索。'
                  : '无项目上下文的轻量助手，支持联网搜索、交通查询、文稿润色与上传表格分析。'}
              </p>

              <div className="mt-6 grid gap-2.5 sm:grid-cols-3">
                {starterPrompts.map((item) => (
                  <button
                    key={item.title}
                    type="button"
                    onClick={() => handleSend(item.text)}
                    className="group flex flex-col items-start rounded-[10px] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-left transition-all duration-150 hover:border-[var(--border-default)] hover:bg-[var(--bg-subtle)] cursor-pointer"
                  >
                    <span className="text-[13px] font-medium text-[var(--text-primary)] group-hover:text-[var(--accent-text)] transition-colors">
                      {item.title}
                    </span>
                    <span className="mt-1.5 line-clamp-2 text-[12px] leading-relaxed text-[var(--text-secondary)]">
                      {item.text}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="space-y-7 pb-6">
              {displayedMessages.map((msg) => {
                if (msg.role === 'user') {
                  return (
                    <div key={msg.msg_id} className="flex justify-end">
                      <div className="max-w-[82%] space-y-1.5">
                        {msg.attachments && msg.attachments.length > 0 && (
                          <div className="flex flex-wrap justify-end gap-1.5">
                            {msg.attachments.map((att, idx) => (
                              <span
                                key={`${att.name}-${idx}`}
                                className="inline-flex items-center gap-1.5 rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2.5 py-1 text-[12px] text-[var(--text-secondary)]"
                              >
                                <FileText className="h-3.5 w-3.5 shrink-0 opacity-70" />
                                <span className="max-w-[200px] truncate">{att.name}</span>
                              </span>
                            ))}
                          </div>
                        )}
                        {msg.content && (
                          <div className="rounded-[12px] bg-[var(--bg-user-bubble)] px-4 py-2.5 text-[14.5px] leading-relaxed text-[var(--text-primary)] whitespace-pre-wrap break-words">
                            {msg.content}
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

                    <div className="pl-7">
                      <MarkdownContent content={msg.content || ''} />

                      {/* 下载文件卡片 */}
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
                                <div className="max-w-[240px] truncate text-[13px] font-medium text-[var(--text-primary)]">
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

                      {/* 工具调用折叠与用量 */}
                      {msg.tool_calls && msg.tool_calls.length > 0 && (
                        <ToolCallsFold toolCalls={msg.tool_calls} />
                      )}

                      {/* 回复底部克制操作条 */}
                      <div className="mt-2.5 flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--text-tertiary)]">
                        {msg.model && <span className="font-mono">{msg.model}</span>}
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

                          {activeThread && !streaming && !msg.msg_id.startsWith('local_') && (
                            <button
                              type="button"
                              onClick={() => handleRetry(msg)}
                              className="inline-flex h-6 items-center gap-1 rounded-[5px] px-1.5 text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                            >
                              <RotateCcw className="h-3 w-3" />
                              <span>重试</span>
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}

              {/* 流式生成实时块 */}
              {streaming && (
                <div>
                  <div className="mb-1.5 flex items-center gap-2">
                    <span className="inline-flex h-5 w-5 items-center justify-center rounded-[5px] bg-[var(--accent-soft)]">
                      <Loader2 className="h-3 w-3 animate-spin text-[var(--accent)]" />
                    </span>
                    <span className="text-[12.5px] font-medium text-[var(--text-secondary)]">正在思考与执行…</span>
                  </div>
                  <div className="pl-7 space-y-2.5">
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

              <div ref={scrollEndRef} />
            </div>
          )}
        </div>
      </main>

      {/* 底部 Notion 悬浮输入盒 */}
      <footer className="shrink-0 px-4 pb-4 pt-2">
        <div className="mx-auto w-full max-w-[760px]">
          <div
            className="rounded-[12px] bg-[var(--bg-elevated)] transition-shadow duration-150"
            style={{
              boxShadow: composerFocused ? 'var(--shadow-composer-focus)' : 'var(--shadow-composer)',
            }}
          >
            {/* 已上传附件列表 */}
            {attachments.length > 0 && (
              <div className="flex flex-wrap gap-1.5 px-3.5 pt-3">
                {attachments.map((att, idx) => (
                  <span
                    key={`${att.stage_path}-${idx}`}
                    className="inline-flex items-center gap-1.5 rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-2 py-1 text-[12px] text-[var(--text-primary)]"
                  >
                    <FileText className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
                    <span className="max-w-[180px] truncate">{att.name}</span>
                    <button
                      type="button"
                      onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                      aria-label="移除附件"
                      className="rounded p-0.5 text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}

            <textarea
              ref={textareaRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onFocus={() => setComposerFocused(true)}
              onBlur={() => setComposerFocused(false)}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
              }}
              onKeyDown={handleKeyDown}
              onMouseUp={handleTextareaMouseUp}
              placeholder={
                effectiveScope === 'project'
                  ? '输入指令，或拖拽 Excel / 文档到此分析（Enter 发送，Shift + Enter 换行）'
                  : '问任何问题、联网查询，或上传文件处理…'
              }
              rows={2}
              className="block min-h-[52px] max-h-[320px] w-full resize-y bg-transparent px-3.5 pt-3 pb-1.5 text-[14px] leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none"
            />

            {/* 输入盒底部工具条 */}
            <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 pb-2.5 pt-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  className="hidden"
                  onChange={(e) => e.target.files && handleFilesSelected(e.target.files)}
                />
                <Tooltip content="上传附件（Excel / CSV / Word / PDF 等）" side="top">
                  <button
                    type="button"
                    disabled={uploading}
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex h-7 items-center gap-1 rounded-[6px] px-2 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer disabled:opacity-45"
                  >
                    {uploading ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Paperclip className="h-3.5 w-3.5" />
                    )}
                    <span>附件</span>
                  </button>
                </Tooltip>

                {selectModelOptions.length > 0 && (
                  <NotionSelect
                    size="sm"
                    value={selectedModel}
                    onValueChange={setSelectedModel}
                    options={selectModelOptions}
                    className="border-transparent bg-transparent hover:bg-[var(--bg-hover)] max-w-[210px]"
                  />
                )}

                <NotionSelect
                  size="sm"
                  value={selectedEffort}
                  onValueChange={setSelectedEffort}
                  options={EFFORT_OPTIONS}
                  className="border-transparent bg-transparent hover:bg-[var(--bg-hover)]"
                />
              </div>

              <div className="flex items-center gap-1.5">
                {streaming ? (
                  <button
                    type="button"
                    onClick={handleStop}
                    className="inline-flex h-7 items-center gap-1.5 rounded-[6px] bg-[var(--status-red-soft)] px-2.5 text-[12px] font-medium text-[var(--status-red)] hover:bg-[var(--status-red)] hover:text-white transition-colors cursor-pointer"
                  >
                    <Square className="h-3 w-3 fill-current" />
                    <span>停止</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={!input.trim() && attachments.length === 0}
                    onClick={() => handleSend()}
                    aria-label="发送消息"
                    className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] bg-[var(--accent)] text-white transition-colors hover:bg-[var(--accent-hover)] disabled:opacity-35 disabled:pointer-events-none cursor-pointer"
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
