import * as React from 'react';
import {
  Activity,
  CheckCircle2,
  Cpu,
  ExternalLink,
  FolderKanban,
  Globe,
  Loader2,
  Moon,
  Palette,
  Plane,
  Radio,
  RotateCcw,
  Sun,
  Users,
  X,
  XCircle,
} from 'lucide-react';
import type { AppSnapshot, OptimizerConfig, ProjectItem } from '../lib/api';
import { callAppTool, probeLlmFailover } from '../lib/api';
import { cn } from '../lib/utils';
import { AccountsSettingsTab } from './settings/AccountsSettingsTab';
import { OpsAuditSettingsTab } from './settings/OpsAuditSettingsTab';
import { ProjectsSettingsTab } from './settings/ProjectsSettingsTab';
import { TripsConfigSettingsTab } from './settings/TripsConfigSettingsTab';
import { Badge, Button, Dialog, DialogContent, Input, NotionSelect, useToast } from './ui/primitives';

type SettingsTab = 'models' | 'web_search' | 'projects' | 'trips' | 'accounts' | 'ops' | 'appearance';

interface SettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  config?: OptimizerConfig;
  snapshot?: AppSnapshot;
  projects?: ProjectItem[];
  activeProjectId?: string;
  isServerMode?: boolean;
  theme: 'light' | 'dark';
  onSetTheme: (theme: 'light' | 'dark') => void;
  onSaved: () => void;
}

const WEB_SEARCH_MODE_OPTIONS = [
  {
    value: 'auto',
    label: '自动（Tavily 优先，失败切 SearXNG）',
    description: '兼顾搜索质量与零中断兜底（推荐）',
  },
  {
    value: 'tavily',
    label: '仅 Tavily',
    description: '只使用 Tavily AI 搜索接口',
  },
  {
    value: 'searxng',
    label: '仅自建 SearXNG',
    description: '只走本机部署的聚合搜索引擎',
  },
  {
    value: 'off',
    label: '关闭联网搜索',
    description: '不向 Agent 暴露联网搜索工具',
  },
];

function SettingRow({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="grid grid-cols-1 gap-1.5 py-3 border-b border-[var(--border-hairline)] last:border-b-0 sm:grid-cols-[150px_1fr] sm:items-start sm:gap-4">
      <div className="pt-1">
        <div className="text-[13px] font-medium text-[var(--text-primary)]">{label}</div>
        {hint && <div className="mt-0.5 text-[11.5px] leading-snug text-[var(--text-tertiary)]">{hint}</div>}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  );
}

export function SettingsDialog({
  open,
  onOpenChange,
  config,
  snapshot,
  projects = [],
  activeProjectId = '',
  isServerMode = true,
  theme,
  onSetTheme,
  onSaved,
}: SettingsDialogProps) {
  const { toast } = useToast();
  const [tab, setTab] = React.useState<SettingsTab>('models');
  const contentScrollRef = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (contentScrollRef.current) contentScrollRef.current.scrollTop = 0;
  }, [tab, open]);

  // 模型表单状态
  const [baseUrl, setBaseUrl] = React.useState('');
  const [apiKey, setApiKey] = React.useState('');
  const [clearApiKey, setClearApiKey] = React.useState(false);
  const [model, setModel] = React.useState('');
  const [fastModel, setFastModel] = React.useState('');
  const [maxToolSteps, setMaxToolSteps] = React.useState('30');

  // 备用线路状态
  const [fbEnabled, setFbEnabled] = React.useState(false);
  const [fbBaseUrl, setFbBaseUrl] = React.useState('');
  const [fbApiKey, setFbApiKey] = React.useState('');
  const [clearFbKey, setClearFbKey] = React.useState(false);
  const [fbModel, setFbModel] = React.useState('');
  const [fbFastModel, setFbFastModel] = React.useState('');
  const [cooldownMin, setCooldownMin] = React.useState('5');

  // 联网搜索状态
  const [wsMode, setWsMode] = React.useState<'auto' | 'tavily' | 'searxng' | 'off'>('auto');
  const [tavilyKey, setTavilyKey] = React.useState('');
  const [clearTavilyKey, setClearTavilyKey] = React.useState(false);
  const [searxngUrl, setSearxngUrl] = React.useState('http://127.0.0.1:8888');

  // 操作反馈状态
  const [saving, setSaving] = React.useState(false);
  const [testingSlot, setTestingSlot] = React.useState<'' | 'primary' | 'fallback' | 'web_search'>('');
  const [primaryTestRes, setPrimaryTestRes] = React.useState<{ ok: boolean; text: string } | null>(null);
  const [fallbackTestRes, setFallbackTestRes] = React.useState<{ ok: boolean; text: string } | null>(null);
  const [wsTestRes, setWsTestRes] = React.useState<{ ok: boolean; text: string } | null>(null);
  const [probingSlot, setProbingSlot] = React.useState<'' | 'primary' | 'fallback'>('');

  const handleProbeFailover = async (slot: 'primary' | 'fallback') => {
    setProbingSlot(slot);
    try {
      const res = await probeLlmFailover(slot);
      const pr = res?.probe || {};
      if (pr.ok) {
        toast(`${slot === 'primary' ? '主线路' : '备用线路'}探测通过，已恢复正常`, 'success');
      } else {
        toast(`探测仍未通过：${pr.error || '上游异常'}，继续沿用备用线路`, 'error');
      }
      onSaved();
    } catch (err) {
      toast(err instanceof Error ? err.message : '探测失败', 'error');
    } finally {
      setProbingSlot('');
    }
  };

  React.useEffect(() => {
    if (!open || !config) return;
    setBaseUrl(config.base_url || '');
    setApiKey('');
    setClearApiKey(false);
    setModel(config.model || '');
    setFastModel(config.fast_model || '');
    setMaxToolSteps(String(config.max_tool_steps || 30));

    setFbEnabled(Boolean(config.fallback_enabled));
    setFbBaseUrl(config.fallback_base_url || '');
    setFbApiKey('');
    setClearFbKey(false);
    setFbModel(config.fallback_model || '');
    setFbFastModel(config.fallback_fast_model || '');
    setCooldownMin(String(config.failover_cooldown_minutes || 5));

    setWsMode(config.web_search_mode || 'auto');
    setTavilyKey('');
    setClearTavilyKey(false);
    setSearxngUrl(config.searxng_url || 'http://127.0.0.1:8888');

    setPrimaryTestRes(null);
    setFallbackTestRes(null);
    setWsTestRes(null);
  }, [open, config]);

  const handleTestLlm = async (slot: 'primary' | 'fallback') => {
    setTestingSlot(slot);
    if (slot === 'primary') setPrimaryTestRes(null);
    else setFallbackTestRes(null);
    try {
      const res = await callAppTool<{ ok?: boolean; message?: string; error?: string; latency_ms?: number }>(
        'app_test_optimizer_connection',
        slot === 'primary'
          ? {
              slot: 'primary',
              base_url: baseUrl.trim(),
              api_key: apiKey.trim() || (clearApiKey ? '' : '__KEEP__'),
              model: model.trim(),
            }
          : {
              slot: 'fallback',
              base_url: fbBaseUrl.trim(),
              api_key: fbApiKey.trim() || (clearFbKey ? '' : '__KEEP__'),
              model: fbModel.trim(),
            },
      );
      const ok = Boolean(res.ok);
      const text = ok
        ? `${res.message || '连通正常'}${res.latency_ms ? ` (${res.latency_ms}ms)` : ''}`
        : String(res.error || res.message || '连接失败');
      if (slot === 'primary') setPrimaryTestRes({ ok, text });
      else setFallbackTestRes({ ok, text });
    } catch (err) {
      const text = err instanceof Error ? err.message : '测试失败';
      if (slot === 'primary') setPrimaryTestRes({ ok: false, text });
      else setFallbackTestRes({ ok: false, text });
    } finally {
      setTestingSlot('');
    }
  };

  const handleTestWebSearch = async () => {
    setTestingSlot('web_search');
    setWsTestRes(null);
    try {
      const res = await callAppTool<{
        ok?: boolean;
        summary?: string;
        error?: string;
        tavily?: { ok?: boolean; latency_ms?: number; count?: number; error?: string };
        searxng?: { ok?: boolean; latency_ms?: number; count?: number; error?: string };
      }>('app_test_web_search', {
        mode: wsMode,
        tavily_api_key: tavilyKey.trim() || (clearTavilyKey ? '' : '__KEEP__'),
        searxng_url: searxngUrl.trim(),
      });
      const det = (res as unknown as {
        details?: {
          tavily?: { ok?: boolean; latency_ms?: number; count?: number; error?: string };
          searxng?: { ok?: boolean; latency_ms?: number; count?: number; error?: string };
        };
      }).details;
      const tav = det?.tavily || res.tavily;
      const sx = det?.searxng || res.searxng;
      const parts: string[] = [];
      if (tav) {
        parts.push(
          tav.ok
            ? `Tavily OK (${tav.latency_ms || 0}ms / ${tav.count || 0}条)`
            : `Tavily 失败: ${tav.error || '异常'}`,
        );
      }
      if (sx) {
        parts.push(
          sx.ok
            ? `SearXNG OK (${sx.latency_ms || 0}ms / ${sx.count || 0}条)`
            : `SearXNG 失败: ${sx.error || '异常'}`,
        );
      }
      const text = parts.length ? parts.join('  |  ') : String(res.summary || res.error || (res.ok ? '连通正常' : '测试失败'));
      setWsTestRes({ ok: Boolean(res.ok), text });
    } catch (err) {
      setWsTestRes({ ok: false, text: err instanceof Error ? err.message : '联网测试失败' });
    } finally {
      setTestingSlot('');
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const stepsNum = Math.max(1, Math.min(100, Number(maxToolSteps) || 30));
      const cdNum = Math.max(1, Math.min(1440, Number(cooldownMin) || 5));
      await callAppTool('app_save_optimizer_settings', {
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        clear_api_key: clearApiKey && !apiKey.trim(),
        model: model.trim(),
        fast_model: fastModel.trim(),
        max_tool_steps: stepsNum,
        fallback_enabled: fbEnabled,
        fallback_base_url: fbBaseUrl.trim(),
        fallback_api_key: fbApiKey.trim(),
        clear_fallback_api_key: clearFbKey && !fbApiKey.trim(),
        fallback_model: fbModel.trim(),
        fallback_fast_model: fbFastModel.trim(),
        failover_cooldown_minutes: cdNum,
        web_search_mode: wsMode,
        tavily_api_key: tavilyKey.trim(),
        clear_tavily_api_key: clearTavilyKey && !tavilyKey.trim(),
        searxng_url: searxngUrl.trim(),
      });
      toast('设置已保存并生效', 'success');
      onSaved();
      onOpenChange(false);
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const wsBadge = React.useMemo(() => {
    if (wsMode === 'off') return { label: '已关闭', tone: 'neutral' as const };
    const hasTavily = Boolean((!clearTavilyKey && config?.has_tavily_api_key) || tavilyKey.trim());
    const hasSearx = Boolean(searxngUrl.trim());
    if (wsMode === 'auto' && hasTavily && hasSearx) return { label: 'Tavily + SearXNG', tone: 'green' as const };
    if ((wsMode === 'auto' || wsMode === 'tavily') && hasTavily) return { label: 'Tavily 就绪', tone: 'green' as const };
    if ((wsMode === 'auto' || wsMode === 'searxng') && hasSearx) return { label: 'SearXNG 就绪', tone: 'green' as const };
    return { label: '未配置', tone: 'amber' as const };
  }, [wsMode, config?.has_tavily_api_key, tavilyKey, clearTavilyKey, searxngUrl]);

  const navItems: Array<{ id: SettingsTab; label: string; icon: React.ReactNode }> = [
    { id: 'models', label: '模型线路', icon: <Cpu className="h-3.5 w-3.5" /> },
    { id: 'web_search', label: '联网搜索', icon: <Globe className="h-3.5 w-3.5" /> },
    { id: 'projects', label: '项目管理', icon: <FolderKanban className="h-3.5 w-3.5" /> },
    { id: 'trips', label: '行程接口', icon: <Plane className="h-3.5 w-3.5" /> },
    { id: 'accounts', label: '账号与权限', icon: <Users className="h-3.5 w-3.5" /> },
    { id: 'ops', label: '运行与审计', icon: <Activity className="h-3.5 w-3.5" /> },
    { id: 'appearance', label: '外观偏好', icon: <Palette className="h-3.5 w-3.5" /> },
  ];

  const primaryCircuit = ((config?.circuit_status as Record<string, Record<string, unknown>> | undefined)?.primary || {}) as {
    state?: string;
    remaining_seconds?: number;
    remaining_minutes?: number;
  };
  const primaryCircuitOpen = primaryCircuit.state === 'open' && Number(primaryCircuit.remaining_seconds || 0) > 0;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title="工作台设置"
        hideHeader
        className="w-[min(96vw,920px)] h-[min(86vh,680px)] flex flex-col"
      >
        <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
          {/* Notion 风格左侧设置导航栏 */}
          <nav className="flex shrink-0 flex-row gap-1 overflow-x-auto border-b border-[var(--border-hairline)] bg-[var(--bg-sidebar)] p-2.5 sm:w-[186px] sm:flex-col sm:overflow-x-visible sm:border-b-0 sm:border-r">
            <div className="hidden sm:block px-2.5 pt-1 pb-2 text-[11.5px] font-medium text-[var(--text-tertiary)]">
              工作台设置
            </div>
            {navItems.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={cn(
                  'flex items-center gap-2 rounded-[6px] px-2.5 py-1.5 text-[13px] transition-colors cursor-pointer whitespace-nowrap',
                  tab === item.id
                    ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                    : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
                )}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            ))}
          </nav>

          {/* 右侧主内容区 + 底部固定保存条 */}
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {/* 右栏顶部标题与关闭 */}
            <div className="flex h-12 shrink-0 items-center justify-between border-b border-[var(--border-hairline)] px-5">
              <div className="flex items-center gap-2">
                <h2 className="text-[14.5px] font-semibold text-[var(--text-primary)]">
                  {navItems.find((n) => n.id === tab)?.label}
                </h2>
                {tab === 'web_search' && <Badge tone={wsBadge.tone}>{wsBadge.label}</Badge>}
              </div>
              <button
                type="button"
                onClick={() => onOpenChange(false)}
                aria-label="关闭设置"
                className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* 表单滚动区 */}
            <div ref={contentScrollRef} className="flex-1 overflow-y-auto px-5 py-3">
              {tab === 'models' && (
                <div className="space-y-5">
                  <section>
                    <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[12px] font-semibold text-[var(--text-secondary)]">主模型线路</span>
                      <div className="flex items-center gap-2">
                        {primaryCircuitOpen ? (
                          <>
                            <Badge tone="amber">
                              熔断中 · 剩余 {primaryCircuit.remaining_minutes || 1} 分钟（已切备用）
                            </Badge>
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={probingSlot !== ''}
                              onClick={() => handleProbeFailover('primary')}
                            >
                              {probingSlot === 'primary' ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <RotateCcw className="h-3 w-3" />
                              )}
                              <span>立即探测恢复</span>
                            </Button>
                          </>
                        ) : (
                          config?.has_api_key && !clearApiKey && <Badge tone="green">已配置密钥</Badge>
                        )}
                      </div>
                    </div>

                    <SettingRow label="Base URL" hint="OpenAI 兼容接口根地址">
                      <Input
                        value={baseUrl}
                        onChange={(e) => setBaseUrl(e.target.value)}
                        placeholder="https://api.deepseek.com/v1"
                      />
                    </SettingRow>

                    <SettingRow label="API Key" hint="留空表示保留当前密钥">
                      <div className="flex items-center gap-2">
                        <Input
                          type="password"
                          value={apiKey}
                          onChange={(e) => {
                            setApiKey(e.target.value);
                            if (e.target.value) setClearApiKey(false);
                          }}
                          placeholder={
                            clearApiKey
                              ? '将在保存后清空'
                              : config?.has_api_key
                                ? `已保存 (${config.masked_api_key})`
                                : 'sk-...'
                          }
                        />
                        {config?.has_api_key && !clearApiKey && (
                          <Button size="sm" variant="ghost" onClick={() => setClearApiKey(true)}>
                            清除
                          </Button>
                        )}
                      </div>
                    </SettingRow>

                    <SettingRow label="主模型">
                      <Input
                        value={model}
                        onChange={(e) => setModel(e.target.value)}
                        placeholder="例如 deepseek-chat / gpt-4o"
                      />
                    </SettingRow>

                    <SettingRow label="轻量模型" hint="用于极速档或润色">
                      <Input
                        value={fastModel}
                        onChange={(e) => setFastModel(e.target.value)}
                        placeholder="可选，留空同主模型"
                      />
                    </SettingRow>

                    <SettingRow label="单轮最大步数" hint="防止工具调用死循环">
                      <Input
                        type="number"
                        min={1}
                        max={100}
                        value={maxToolSteps}
                        onChange={(e) => setMaxToolSteps(e.target.value)}
                        className="w-28 tabular-nums"
                      />
                    </SettingRow>

                    <SettingRow label="线路检测">
                      <div className="space-y-2">
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={testingSlot === 'primary'}
                          onClick={() => handleTestLlm('primary')}
                        >
                          {testingSlot === 'primary' ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Radio className="h-3.5 w-3.5" />
                          )}
                          <span>测试主线路</span>
                        </Button>
                        {primaryTestRes && (
                          <div
                            className={cn(
                              'flex items-center gap-1.5 text-[12px]',
                              primaryTestRes.ok ? 'text-[var(--status-green)]' : 'text-[var(--status-red)]',
                            )}
                          >
                            {primaryTestRes.ok ? (
                              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                            ) : (
                              <XCircle className="h-3.5 w-3.5 shrink-0" />
                            )}
                            <span>{primaryTestRes.text}</span>
                          </div>
                        )}
                      </div>
                    </SettingRow>
                  </section>

                  <section className="pt-2 border-t border-[var(--border-default)]">
                    <div className="flex items-center justify-between py-2">
                      <div>
                        <div className="text-[13px] font-semibold text-[var(--text-primary)]">备用容灾线路</div>
                        <div className="text-[11.5px] text-[var(--text-tertiary)]">
                          主线路限流或超时后自动熔断切换
                        </div>
                      </div>
                      <label className="inline-flex items-center gap-2 text-[12.5px] cursor-pointer select-none">
                        <input
                          type="checkbox"
                          checked={fbEnabled}
                          onChange={(e) => setFbEnabled(e.target.checked)}
                          className="h-4 w-4 accent-[var(--accent)] rounded cursor-pointer"
                        />
                        <span>启用备用</span>
                      </label>
                    </div>

                    {fbEnabled && (
                      <div className="mt-1">
                        <SettingRow label="备用 Base URL">
                          <Input
                            value={fbBaseUrl}
                            onChange={(e) => setFbBaseUrl(e.target.value)}
                            placeholder="https://api.siliconflow.cn/v1"
                          />
                        </SettingRow>
                        <SettingRow label="备用 API Key">
                          <div className="flex items-center gap-2">
                            <Input
                              type="password"
                              value={fbApiKey}
                              onChange={(e) => {
                                setFbApiKey(e.target.value);
                                if (e.target.value) setClearFbKey(false);
                              }}
                              placeholder={
                                clearFbKey
                                  ? '将在保存后清空'
                                  : config?.has_fallback_api_key
                                    ? `已保存 (${config.masked_fallback_api_key})`
                                    : 'sk-...'
                              }
                            />
                            {config?.has_fallback_api_key && !clearFbKey && (
                              <Button size="sm" variant="ghost" onClick={() => setClearFbKey(true)}>
                                清除
                              </Button>
                            )}
                          </div>
                        </SettingRow>
                        <SettingRow label="备用主模型">
                          <Input value={fbModel} onChange={(e) => setFbModel(e.target.value)} />
                        </SettingRow>
                        <SettingRow label="备用轻量模型">
                          <Input value={fbFastModel} onChange={(e) => setFbFastModel(e.target.value)} />
                        </SettingRow>
                        <SettingRow label="熔断冷却 (分钟)">
                          <Input
                            type="number"
                            min={1}
                            max={1440}
                            value={cooldownMin}
                            onChange={(e) => setCooldownMin(e.target.value)}
                            className="w-28 tabular-nums"
                          />
                        </SettingRow>
                        <SettingRow label="备用检测">
                          <div className="space-y-2">
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={testingSlot === 'fallback'}
                              onClick={() => handleTestLlm('fallback')}
                            >
                              {testingSlot === 'fallback' ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <Radio className="h-3.5 w-3.5" />
                              )}
                              <span>测试备用线路</span>
                            </Button>
                            {fallbackTestRes && (
                              <div
                                className={cn(
                                  'flex items-center gap-1.5 text-[12px]',
                                  fallbackTestRes.ok ? 'text-[var(--status-green)]' : 'text-[var(--status-red)]',
                                )}
                              >
                                {fallbackTestRes.ok ? (
                                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                                ) : (
                                  <XCircle className="h-3.5 w-3.5 shrink-0" />
                                )}
                                <span>{fallbackTestRes.text}</span>
                              </div>
                            )}
                          </div>
                        </SettingRow>
                      </div>
                    )}
                  </section>
                </div>
              )}

              {tab === 'web_search' && (
                <div>
                  <SettingRow label="搜索模式" hint="决定联网引擎优先级">
                    <NotionSelect
                      value={wsMode}
                      onValueChange={(v) => setWsMode(v as 'auto' | 'tavily' | 'searxng' | 'off')}
                      options={WEB_SEARCH_MODE_OPTIONS}
                      className="w-full"
                    />
                  </SettingRow>

                  <SettingRow label="Tavily API Key" hint="每月免费 1000 次">
                    <div className="flex flex-wrap items-center gap-2">
                      <Input
                        type="password"
                        value={tavilyKey}
                        onChange={(e) => {
                          setTavilyKey(e.target.value);
                          if (e.target.value) setClearTavilyKey(false);
                        }}
                        placeholder={
                          clearTavilyKey
                            ? '将在保存后清空'
                            : config?.has_tavily_api_key
                              ? `已保存 (${config.masked_tavily_api_key})`
                              : 'tvly-...'
                        }
                        className="min-w-[200px] flex-1"
                      />
                      {config?.has_tavily_api_key && !clearTavilyKey && (
                        <Button size="sm" variant="ghost" onClick={() => setClearTavilyKey(true)}>
                          清除
                        </Button>
                      )}
                      <a
                        href="https://app.tavily.com/"
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex h-8 items-center gap-1 rounded-[6px] px-2.5 text-[12.5px] text-[var(--accent-text)] hover:bg-[var(--accent-soft)] transition-colors whitespace-nowrap"
                      >
                        <span>申请 Key</span>
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    </div>
                  </SettingRow>

                  <SettingRow label="SearXNG 地址" hint="服务器内网自建容器">
                    <Input
                      value={searxngUrl}
                      onChange={(e) => setSearxngUrl(e.target.value)}
                      placeholder="http://127.0.0.1:8888"
                      className="font-mono text-[12.5px]"
                    />
                  </SettingRow>

                  <SettingRow label="连通性检测">
                    <div className="space-y-2">
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={testingSlot === 'web_search'}
                        onClick={handleTestWebSearch}
                      >
                        {testingSlot === 'web_search' ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Radio className="h-3.5 w-3.5" />
                        )}
                        <span>测试联网搜索</span>
                      </Button>
                      {wsTestRes && (
                        <div
                          className={cn(
                            'flex items-start gap-1.5 rounded-[6px] px-2.5 py-2 text-[12px] tabular-nums',
                            wsTestRes.ok
                              ? 'bg-[var(--status-green-soft)] text-[var(--status-green)]'
                              : 'bg-[var(--status-red-soft)] text-[var(--status-red)]',
                          )}
                        >
                          {wsTestRes.ok ? (
                            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          ) : (
                            <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          )}
                          <span>{wsTestRes.text}</span>
                        </div>
                      )}
                    </div>
                  </SettingRow>
                </div>
              )}

              {tab === 'projects' && (
                <ProjectsSettingsTab
                  tasks={snapshot?.tasks || []}
                  isServerMode={isServerMode}
                  onMutated={onSaved}
                />
              )}

              {tab === 'trips' && (
                <TripsConfigSettingsTab
                  projects={projects}
                  activeProjectId={activeProjectId}
                  isServerMode={isServerMode}
                />
              )}

              {tab === 'accounts' && (
                <AccountsSettingsTab
                  accounts={snapshot?.lan_access?.accounts || []}
                  projects={projects}
                  projectHotels={snapshot?.project_hotels || {}}
                  isServerMode={isServerMode}
                  onSaved={onSaved}
                />
              )}

              {tab === 'ops' && <OpsAuditSettingsTab />}

              {tab === 'appearance' && (
                <div className="py-2">
                  <div className="mb-3 text-[13px] font-medium text-[var(--text-primary)]">主题外观</div>
                  <div className="grid grid-cols-2 gap-3 max-w-[420px]">
                    <button
                      type="button"
                      onClick={() => onSetTheme('light')}
                      className={cn(
                        'flex flex-col items-start rounded-[10px] border p-3.5 text-left transition-all cursor-pointer',
                        theme === 'light'
                          ? 'border-[var(--accent)] ring-2 ring-[var(--accent)]/15'
                          : 'border-[var(--border-default)] hover:bg-[var(--bg-hover)]',
                      )}
                    >
                      <div className="mb-3 flex h-14 w-full overflow-hidden rounded-[6px] border border-black/10 bg-white">
                        <div className="w-1/3 bg-[#f7f7f5] border-r border-black/8" />
                        <div className="flex-1 p-2 space-y-1.5">
                          <div className="h-1.5 w-2/3 rounded bg-[#37352f]/30" />
                          <div className="h-1.5 w-1/2 rounded bg-[#37352f]/15" />
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 text-[13px] font-medium">
                        <Sun className="h-3.5 w-3.5" />
                        <span>浅色纸感</span>
                      </div>
                    </button>

                    <button
                      type="button"
                      onClick={() => onSetTheme('dark')}
                      className={cn(
                        'flex flex-col items-start rounded-[10px] border p-3.5 text-left transition-all cursor-pointer',
                        theme === 'dark'
                          ? 'border-[var(--accent)] ring-2 ring-[var(--accent)]/15'
                          : 'border-[var(--border-default)] hover:bg-[var(--bg-hover)]',
                      )}
                    >
                      <div className="mb-3 flex h-14 w-full overflow-hidden rounded-[6px] border border-white/10 bg-[#191919]">
                        <div className="w-1/3 bg-[#202020] border-r border-white/8" />
                        <div className="flex-1 p-2 space-y-1.5">
                          <div className="h-1.5 w-2/3 rounded bg-white/30" />
                          <div className="h-1.5 w-1/2 rounded bg-white/15" />
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 text-[13px] font-medium">
                        <Moon className="h-3.5 w-3.5" />
                        <span>深色炭灰</span>
                      </div>
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* 底部固定操作条（仅在配置页展示保存） */}
            <div className="flex h-13 shrink-0 items-center justify-end gap-2 border-t border-[var(--border-hairline)] bg-[var(--bg-subtle)]/50 px-5">
              <Button variant="ghost" onClick={() => onOpenChange(false)}>
                关闭
              </Button>
              {(tab === 'models' || tab === 'web_search') && (
                <Button variant="primary" disabled={saving} onClick={handleSave}>
                  {saving ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>保存中…</span>
                    </>
                  ) : (
                    <span>保存更改</span>
                  )}
                </Button>
              )}
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
