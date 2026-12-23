import * as React from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Loader2, RefreshCw, Wifi } from 'lucide-react';
import {
  getLogisticsBoard,
  saveFlightWorkerConfig,
  syncTripsAllSteps,
  testFlightWorker,
  type ProjectItem,
} from '../../lib/api';
import { Badge, Button, Input, NotionSelect, useToast } from '../ui/primitives';

interface TripsConfigSettingsTabProps {
  projects: ProjectItem[];
  activeProjectId: string;
  isServerMode: boolean;
}

export function TripsConfigSettingsTab({
  projects,
  activeProjectId,
  isServerMode,
}: TripsConfigSettingsTabProps) {
  const { toast } = useToast();
  const qc = useQueryClient();

  const [selectedPid, setSelectedPid] = React.useState(
    () => activeProjectId || projects[0]?.id || '',
  );

  React.useEffect(() => {
    if (!selectedPid && projects.length > 0) {
      setSelectedPid(activeProjectId || projects[0].id);
    }
  }, [activeProjectId, projects, selectedPid]);

  const boardQuery = useQuery({
    queryKey: ['logistics-board', selectedPid],
    queryFn: () => getLogisticsBoard(selectedPid),
    enabled: Boolean(selectedPid),
    staleTime: 10_000,
  });

  const workerCfg = (boardQuery.data as unknown as Record<string, unknown>)?.worker_config as
    | {
        worker_url?: string;
        has_token?: boolean;
        configured?: boolean;
        train_worker_url?: string;
        train_has_token?: boolean;
        proxy_url?: string;
        enable_12306?: boolean;
        insecure_ssl?: boolean;
        cache_count?: number;
      }
    | undefined;

  const savedColMap = ((boardQuery.data as unknown as Record<string, unknown>)?.trip_column_map || {}) as Record<
    string,
    string
  >;

  const [workerUrl, setWorkerUrl] = React.useState('');
  const [workerToken, setWorkerToken] = React.useState('');
  const [trainWorkerUrl, setTrainWorkerUrl] = React.useState('');
  const [trainWorkerToken, setTrainWorkerToken] = React.useState('');
  const [proxyUrl, setProxyUrl] = React.useState('');
  const [insecureSsl, setInsecureSsl] = React.useState(false);

  const [colMap, setColMap] = React.useState<Record<string, string>>({
    arr_time_col: '',
    arr_no_col: '',
    dep_time_col: '',
    dep_no_col: '',
    remark_col: '',
  });

  const [saving, setSaving] = React.useState(false);
  const [testing, setTesting] = React.useState<'' | 'flight' | 'train'>('');
  const [syncing, setSyncing] = React.useState(false);

  React.useEffect(() => {
    if (!workerCfg) return;
    setWorkerUrl(workerCfg.worker_url || '');
    setWorkerToken('');
    setTrainWorkerUrl(workerCfg.train_worker_url || '');
    setTrainWorkerToken('');
    setProxyUrl(workerCfg.proxy_url ?? '');
    setInsecureSsl(Boolean(workerCfg.insecure_ssl));
  }, [workerCfg]);

  React.useEffect(() => {
    setColMap({
      arr_time_col: savedColMap.arr_time_col || '',
      arr_no_col: savedColMap.arr_no_col || '',
      dep_time_col: savedColMap.dep_time_col || '',
      dep_no_col: savedColMap.dep_no_col || '',
      remark_col: savedColMap.remark_col || '',
    });
  }, [savedColMap.arr_time_col, savedColMap.arr_no_col, savedColMap.dep_time_col, savedColMap.dep_no_col, savedColMap.remark_col]);

  const handleSaveWorker = async () => {
    setSaving(true);
    try {
      await saveFlightWorkerConfig({
        task_id: selectedPid,
        worker_url: workerUrl.trim(),
        worker_token: workerToken.trim() ? workerToken.trim() : '__KEEP__',
        train_worker_url: trainWorkerUrl.trim(),
        train_worker_token: trainWorkerToken.trim() ? trainWorkerToken.trim() : '__KEEP__',
        proxy_url: proxyUrl.trim(),
        enable_12306: Boolean(trainWorkerUrl.trim()),
        insecure_ssl: insecureSsl,
      });
      setWorkerToken('');
      setTrainWorkerToken('');
      toast(isServerMode ? '航班 / 12306 接口配置已保存至服务器' : '航班 / 12306 接口配置已保存到本机', 'success');
      if (selectedPid) qc.invalidateQueries({ queryKey: ['logistics-board', selectedPid] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存接口配置失败', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (kind: 'flight' | 'train') => {
    const isTrain = kind === 'train';
    setTesting(kind);
    try {
      const res = await testFlightWorker({
        worker_url: (isTrain ? trainWorkerUrl : workerUrl).trim(),
        worker_token: (isTrain ? trainWorkerToken : workerToken).trim() || '__KEEP__',
        proxy_url: proxyUrl.trim(),
        insecure_ssl: insecureSsl,
        kind,
      });
      const h = (res.health || {}) as Record<string, unknown>;
      const tags = isTrain
        ? [
            h.vps_ok === false ? 'VPS 不可达' : 'VPS 正常',
            h.auth_enabled ? (h.auth_verified ? '密钥校验通过' : '密钥未验') : '无密钥模式',
          ]
        : [
            h.kv_bound ? 'KV 已绑定' : '未绑 KV',
            h.auth_enabled ? (h.auth_verified ? '密钥校验通过' : '密钥未验') : '无密钥模式',
          ];
      if (isTrain && (h.vps_ok === false || h.ok === false)) {
        toast(`12306 Worker 异常：上游 VPS 代理不可达（${tags.join(' · ')}），请检查代理服务或 Tunnel`, 'error');
      } else {
        toast(`${isTrain ? '12306 Worker' : '航班 Worker'} 连接正常（${tags.join(' · ')}）`, 'success');
      }
    } catch (err) {
      toast(err instanceof Error ? err.message : `${isTrain ? '12306 Worker' : '航班 Worker'} 测试失败`, 'error');
    } finally {
      setTesting('');
    }
  };

  const handleSyncAll = async () => {
    if (!selectedPid || syncing) return;
    setSyncing(true);
    try {
      const res = await syncTripsAllSteps(selectedPid, colMap);
      if (res.workerError) {
        toast(`同步完成（${res.summary}），Worker 异常：${res.workerError}`, 'error');
      } else {
        toast(`同步完成：${res.summary}`, 'success');
      }
      qc.invalidateQueries({ queryKey: ['logistics-board', selectedPid] });
      qc.invalidateQueries({ queryKey: ['project-dashboard', selectedPid] });
    } catch (err) {
      toast(err instanceof Error ? err.message : '一键同步失败', 'error');
    } finally {
      setSyncing(false);
    }
  };

  const currentProject = projects.find((p) => p.id === selectedPid);

  return (
    <div className="space-y-5">
      {/* Worker 配置 */}
      <section className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[13px] font-semibold text-[var(--text-primary)]">
            航班 / 12306 查询接口 (Worker)
          </span>
          <Badge tone={workerCfg?.configured ? 'green' : 'amber'}>
            {workerCfg?.configured ? `已就绪 · 缓存 ${workerCfg.cache_count || 0} 条` : '未配置'}
          </Badge>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="space-y-1">
            <span className="text-[11.5px] text-[var(--text-secondary)]">航班 Worker 地址</span>
            <Input
              value={workerUrl}
              onChange={(e) => setWorkerUrl(e.target.value)}
              placeholder="https://flight-lookup.xxx.workers.dev"
              className="font-mono text-[12px]"
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11.5px] text-[var(--text-secondary)]">
              航班密钥（AUTH_TOKEN，{isServerMode ? '仅存服务器' : '仅存本机'}）
            </span>
            <Input
              type="password"
              autoComplete="new-password"
              value={workerToken}
              onChange={(e) => setWorkerToken(e.target.value)}
              placeholder={workerCfg?.has_token ? '已保存（留空保持不变）' : '填写 AUTH_TOKEN'}
              className="font-mono text-[12px]"
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11.5px] text-[var(--text-secondary)]">12306 火车 Worker 地址</span>
            <Input
              value={trainWorkerUrl}
              onChange={(e) => setTrainWorkerUrl(e.target.value)}
              placeholder="填写火车查询服务地址"
              className="font-mono text-[12px]"
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11.5px] text-[var(--text-secondary)]">12306 密钥（选填，留空保持不变）</span>
            <Input
              type="password"
              autoComplete="new-password"
              value={trainWorkerToken}
              onChange={(e) => setTrainWorkerToken(e.target.value)}
              placeholder={workerCfg?.train_has_token ? '已保存（留空保持不变）' : '若 Worker 配了 AUTH_TOKEN 则填写'}
              className="font-mono text-[12px]"
            />
          </label>
          <label className="space-y-1 sm:col-span-2">
            <span className="text-[11.5px] text-[var(--text-secondary)]">
              {isServerMode ? '服务端代理' : '本地代理'}（留空直连）
            </span>
            <Input
              value={proxyUrl}
              onChange={(e) => setProxyUrl(e.target.value)}
              placeholder="http://127.0.0.1:10808"
              className="font-mono text-[12px]"
            />
          </label>
          <label className="flex items-center gap-2 sm:col-span-2 cursor-pointer text-[12.5px] text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={insecureSsl}
              onChange={(e) => setInsecureSsl(e.target.checked)}
              className="rounded border-[var(--border-default)]"
            />
            <span>兼容代理（跳过 SSL 证书校验）</span>
          </label>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button size="sm" variant="secondary" disabled={testing !== ''} onClick={() => handleTest('flight')}>
            {testing === 'flight' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5" />}
            <span>测航班</span>
          </Button>
          <Button size="sm" variant="secondary" disabled={testing !== ''} onClick={() => handleTest('train')}>
            {testing === 'train' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5" />}
            <span>测 12306</span>
          </Button>
          <Button size="sm" variant="primary" disabled={saving} onClick={handleSaveWorker}>
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
            <span>保存接口</span>
          </Button>
        </div>
      </section>

      {/* 原表列映射 */}
      <section className="pt-4 border-t border-[var(--border-default)] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-[13px] font-semibold text-[var(--text-primary)]">
              原表列映射{currentProject ? ` · ${currentProject.title}` : ''}
            </div>
            <div className="text-[11.5px] text-[var(--text-tertiary)]">只读原表，留空则按表头自动识别</div>
          </div>
          {projects.length > 1 && (
            <NotionSelect
              size="sm"
              value={selectedPid}
              onValueChange={setSelectedPid}
              options={projects.map((p) => ({ value: p.id, label: p.title }))}
              className="w-[180px]"
            />
          )}
        </div>

        {currentProject ? (
          <>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
              {(
                [
                  ['arr_time_col', '去程时间列', '如 T'],
                  ['arr_no_col', '去程航班列', '如 U'],
                  ['dep_time_col', '返程时间列', '如 V'],
                  ['dep_no_col', '返程航班列', '如 W'],
                  ['remark_col', '备注列', '如 Y'],
                ] as const
              ).map(([key, label, ph]) => (
                <label key={key} className="space-y-1">
                  <span className="text-[11.5px] text-[var(--text-secondary)]">{label}</span>
                  <Input
                    maxLength={3}
                    value={colMap[key] || ''}
                    onChange={(e) => setColMap((prev) => ({ ...prev, [key]: e.target.value.toUpperCase() }))}
                    placeholder={ph}
                    className="font-mono text-center uppercase"
                  />
                </label>
              ))}
            </div>
            <div className="flex justify-end pt-1">
              <Button size="sm" variant="primary" disabled={syncing} onClick={handleSyncAll}>
                <RefreshCw className={`h-3.5 w-3.5 ${syncing ? 'animate-spin' : ''}`} />
                <span>{syncing ? '同步中…' : '保存并同步行程'}</span>
              </Button>
            </div>
          </>
        ) : (
          <div className="text-[12px] text-[var(--text-tertiary)]">暂无活跃项目，创建项目后可配置原表列映射。</div>
        )}
      </section>
    </div>
  );
}
