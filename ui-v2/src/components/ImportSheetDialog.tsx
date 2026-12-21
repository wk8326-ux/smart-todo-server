import * as React from 'react';
import { AlertTriangle, Check, Download, FileSpreadsheet, Loader2, Upload } from 'lucide-react';
import {
  commitModuleImport,
  exportModuleSheetUrl,
  previewModuleImport,
  uploadProjectFile,
  type ModuleImportPreview,
} from '../lib/api';
import { Badge, Button, Dialog, DialogContent, useToast } from './ui/primitives';

export type ImportModuleKey = 'master' | 'trips' | 'rooms' | 'transfers' | 'meals';

const MODULE_LABELS: Record<ImportModuleKey, string> = {
  master: '人员总表',
  trips: '行程航班',
  rooms: '住宿排房',
  transfers: '接送排车',
  meals: '餐食排桌',
};

interface ImportSheetDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  module: ImportModuleKey;
  onImported: (needsReview?: boolean) => void;
}

export function ImportSheetDialog({
  open,
  onOpenChange,
  projectId,
  module,
  onImported,
}: ImportSheetDialogProps) {
  const { toast } = useToast();
  const fileRef = React.useRef<HTMLInputElement>(null);
  const masterRawRef = React.useRef<HTMLInputElement>(null);

  const [loading, setLoading] = React.useState(false);
  const [committing, setCommitting] = React.useState(false);
  const [uploadingRaw, setUploadingRaw] = React.useState(false);
  const [error, setError] = React.useState('');
  const [filename, setFilename] = React.useState('');
  const [preview, setPreview] = React.useState<ModuleImportPreview | null>(null);

  React.useEffect(() => {
    if (!open) {
      setLoading(false);
      setCommitting(false);
      setUploadingRaw(false);
      setError('');
      setFilename('');
      setPreview(null);
    }
  }, [open]);

  const handlePickFile = async (file?: File) => {
    if (!file || !projectId) return;
    setLoading(true);
    setError('');
    setFilename(file.name);
    setPreview(null);
    try {
      const res = await previewModuleImport({ project_id: projectId, module, file });
      if (!res.ok) {
        setError(res.error || '解析或校验表格失败');
      } else {
        setPreview(res);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '上传解析失败');
    } finally {
      setLoading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const handleCommit = async () => {
    if (!preview?.can_commit || committing) return;
    setCommitting(true);
    setError('');
    try {
      const res = await commitModuleImport({
        project_id: projectId,
        module,
        rows: preview.normalized_rows || [],
      });
      if (!res.ok) {
        setError(res.error || '导入写入失败');
        return;
      }
      const addC = Number(res.added || 0);
      const updC = Number(res.updated || 0);
      toast(
        res.needs_review
          ? '导入差异已提交总表负责人，审核后生效'
          : `导入成功：新增 ${addC} 人，更新 ${updC} 人（已同步全模块）`,
        'success',
      );
      onOpenChange(false);
      onImported(Boolean(res.needs_review));
    } catch (err) {
      setError(err instanceof Error ? err.message : '网络异常');
    } finally {
      setCommitting(false);
    }
  };

  const handleRawMasterUpload = async (file?: File) => {
    if (!file || !projectId) return;
    setUploadingRaw(true);
    setError('');
    try {
      await uploadProjectFile(file, 'master', { task_id: projectId });
      toast('已上传/替换项目原始总表文件', 'success');
      onOpenChange(false);
      onImported(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '上传原表失败');
    } finally {
      setUploadingRaw(false);
      if (masterRawRef.current) masterRawRef.current.value = '';
    }
  };

  const previewRows = (preview?.preview_rows || preview?.normalized_rows || []).slice(0, 15);
  const previewCols = previewRows.length > 0 ? Object.keys(previewRows[0]).slice(0, 6) : [];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title={`导入 Excel · ${MODULE_LABELS[module]}`}
        description="上传 .xlsx / .xls / .csv 表格，先校验差异预览，确认后再写入落库。"
        className="w-[min(94vw,680px)]"
      >
        <div className="p-5 space-y-4 max-h-[76vh] overflow-y-auto">
          <input
            ref={fileRef}
            type="file"
            accept=".xlsx,.xls,.csv"
            className="hidden"
            onChange={(e) => handlePickFile(e.target.files?.[0])}
          />
          {module === 'master' && (
            <input
              ref={masterRawRef}
              type="file"
              accept=".xlsx,.xls,.csv"
              className="hidden"
              onChange={(e) => handleRawMasterUpload(e.target.files?.[0])}
            />
          )}

          {/* 选择文件区域 */}
          <div className="flex flex-col items-center justify-center gap-2.5 rounded-[10px] border border-dashed border-[var(--border-default)] bg-[var(--bg-subtle)] px-4 py-6 text-center">
            <FileSpreadsheet className="h-7 w-7 text-[var(--text-tertiary)]" />
            <div className="text-[13px] text-[var(--text-primary)]">
              {filename ? `已选择：${filename}` : `选择要导入到「${MODULE_LABELS[module]}」的表格文件`}
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2">
              <Button size="sm" variant="primary" disabled={loading} onClick={() => fileRef.current?.click()}>
                {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                <span>{loading ? '正在解析校验…' : filename ? '重新选择文件' : '选择 Excel / CSV'}</span>
              </Button>
              {module === 'master' && (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={uploadingRaw}
                  onClick={() => masterRawRef.current?.click()}
                >
                  {uploadingRaw ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
                  <span>直接替换项目原表文件</span>
                </Button>
              )}
            </div>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-[8px] border border-[var(--status-red)]/35 bg-[var(--status-red-soft)] px-3 py-2 text-[12.5px] text-[var(--status-red)]">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* 预览结果 */}
          {preview && (
            <div className="space-y-3">
              {(() => {
                const addCnt = preview.to_add_count ?? preview.added_count;
                const updCnt = preview.to_update_count ?? preview.updated_count;
                const errCnt = preview.error_count ?? (Array.isArray(preview.errors) ? preview.errors.length : 0);
                const warnCnt = preview.warning_count ?? (Array.isArray(preview.warnings) ? preview.warnings.length : 0);
                const fmtIssue = (item: unknown): string => {
                  if (typeof item === 'string') return item;
                  if (!item || typeof item !== 'object') return String(item ?? '');
                  const o = item as { row?: number; name?: string; dept?: string; reasons?: string[]; msg?: string };
                  const head = [o.row ? `第 ${o.row} 行` : '', o.name || '', o.dept ? `(${o.dept})` : ''].filter(Boolean).join(' ');
                  const detail = Array.isArray(o.reasons) ? o.reasons.join('；') : o.msg || JSON.stringify(o);
                  return head ? `${head}：${detail}` : detail;
                };
                const fmtCell = (val: unknown): string => {
                  if (val === null || val === undefined) return '';
                  if (typeof val === 'object') {
                    try { return JSON.stringify(val); } catch { return ''; }
                  }
                  return String(val);
                };
                const updates = Array.isArray(preview.to_update) ? preview.to_update : [];
                return (
                  <>
                    <div className="flex flex-wrap items-center gap-2 text-[12px]">
                      <Badge tone={preview.can_commit ? 'green' : 'red'}>
                        {preview.can_commit ? '校验通过，可写入' : '校验未通过'}
                      </Badge>
                      {typeof preview.total_rows === 'number' && (
                        <span className="text-[var(--text-secondary)] tabular-nums">共 {preview.total_rows} 行</span>
                      )}
                      {typeof addCnt === 'number' && <Badge tone="green">新增 {addCnt}</Badge>}
                      {typeof updCnt === 'number' && <Badge tone="amber">更新 {updCnt}</Badge>}
                      {typeof preview.unchanged_count === 'number' && (
                        <Badge tone="neutral">无变化 {preview.unchanged_count}</Badge>
                      )}
                      {errCnt > 0 && <Badge tone="red">错误 {errCnt}</Badge>}
                      {warnCnt > 0 && <Badge tone="amber">提示 {warnCnt}</Badge>}
                    </div>

                    {Array.isArray(preview.errors) && preview.errors.length > 0 && (
                      <div className="max-h-[160px] overflow-y-auto rounded-[8px] border border-[var(--status-red)]/35 bg-[var(--status-red-soft)] p-2.5 text-[12px] text-[var(--status-red)] space-y-1">
                        {preview.errors.slice(0, 12).map((er, i) => (
                          <div key={i}>• {fmtIssue(er)}</div>
                        ))}
                        {preview.errors.length > 12 && (
                          <div className="opacity-75">… 另有 {preview.errors.length - 12} 条错误</div>
                        )}
                      </div>
                    )}

                    {Array.isArray(preview.warnings) && preview.warnings.length > 0 && (
                      <div className="max-h-[120px] overflow-y-auto rounded-[8px] border border-[var(--status-amber)]/35 bg-[var(--status-amber-soft)] p-2.5 text-[12px] text-[var(--status-amber)] space-y-1">
                        {preview.warnings.slice(0, 8).map((w, i) => (
                          <div key={i}>• {fmtIssue(w)}</div>
                        ))}
                      </div>
                    )}

                    {updates.length > 0 && (
                      <div className="max-h-[140px] overflow-y-auto rounded-[8px] border border-[var(--border-hairline)] bg-[var(--bg-subtle)] p-2.5 text-[11.5px] space-y-1">
                        <div className="font-medium text-[var(--text-secondary)]">字段变更明细（前 {Math.min(updates.length, 10)} 条）</div>
                        {updates.slice(0, 10).map((u, idx) => {
                          const chText = Array.isArray(u.changes)
                            ? u.changes
                                .map((c) =>
                                  typeof c === 'string'
                                    ? c
                                    : `${c?.field || ''}: ${c?.before ?? '空'} → ${c?.after ?? '空'}`,
                                )
                                .join('；')
                            : u.changes && typeof u.changes === 'object'
                              ? Object.entries(u.changes).map(([k, v]) => `${k}: ${fmtCell(v)}`).join('；')
                              : '';
                          return (
                            <div key={idx} className="text-[var(--text-secondary)] truncate" title={chText}>
                              <span className="font-medium text-[var(--text-primary)]">{u.name || '未知'}</span>
                              {u.dept ? <span className="text-[var(--text-tertiary)]">（{u.dept}）</span> : null}
                              {chText ? `：${chText}` : ''}
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {previewRows.length > 0 && previewCols.length > 0 && (
                      <div className="max-h-[220px] overflow-auto rounded-[8px] border border-[var(--border-default)]">
                        <table className="w-full border-collapse text-left text-[11.5px]">
                          <thead className="sticky top-0 bg-[var(--bg-subtle)] text-[var(--text-tertiary)]">
                            <tr className="border-b border-[var(--border-hairline)]">
                              {previewCols.map((col) => (
                                <th key={col} className="px-2.5 py-1.5 font-medium whitespace-nowrap">
                                  {col}
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-[var(--border-hairline)]">
                            {previewRows.map((row, idx) => (
                              <tr key={idx}>
                                {previewCols.map((col) => (
                                  <td key={col} className="px-2.5 py-1.5 text-[var(--text-secondary)] max-w-[160px] truncate">
                                    {fmtCell(row[col])}
                                  </td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </>
                );
              })()}
            </div>
          )}

          {/* 底部按钮 */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--border-hairline)]">
            <a
              href={exportModuleSheetUrl(projectId, module)}
              className="inline-flex h-7 items-center gap-1 rounded-full border border-[var(--border-default)] bg-[var(--bg-elevated)] px-2.5 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
            >
              <Download className="h-3.5 w-3.5" />
              <span>下载当前标准表 (.xlsx)</span>
            </a>
            <div className="flex items-center gap-2">
            <Button variant="ghost" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              disabled={!preview?.can_commit || committing}
              onClick={handleCommit}
            >
              {committing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
              <span>{committing ? '正在写入…' : '确认导入落库'}</span>
            </Button>
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
