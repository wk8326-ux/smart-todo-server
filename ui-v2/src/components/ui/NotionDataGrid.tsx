import * as React from 'react';
import {
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type ColumnFiltersState,
  type FilterFn,
  type SortingState,
} from '@tanstack/react-table';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  Filter,
  Pencil,
  Search,
  X,
} from 'lucide-react';
import { cn } from '../../lib/utils';
import { Button, Popover, PopoverContent, PopoverTrigger } from './primitives';

export interface GridColumnMeta<TData> {
  key: string;
  label: string;
  width?: number;
  minWidth?: number;
  stickyLeft?: boolean;
  tabular?: boolean;
  multiline?: boolean;
  editable?: boolean;
  editOptions?: string[];
  getValue: (row: TData) => string;
  renderCell?: (row: TData, value: string) => React.ReactNode;
  onCommitEdit?: (row: TData, nextValue: string) => Promise<void> | void;
}

export interface NotionDataGridProps<TData> {
  data: TData[];
  columns: GridColumnMeta<TData>[];
  getRowId: (row: TData) => string;
  renderRowActions?: (row: TData) => React.ReactNode;
  emptyText?: string;
  globalSearch?: string;
  canEdit?: boolean;
  onVisibleCountChange?: (count: number) => void;
  onVisibleStateChange?: (info: { visibleRows: TData[]; activeFilters: string[] }) => void;
}

interface MultiFilterValue {
  mode: 'values' | 'non_empty' | 'empty';
  values?: string[];
}

const zhCollator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' });

const multiValueFilterFn: FilterFn<unknown> = (row, columnId, filterValue: MultiFilterValue | undefined) => {
  if (!filterValue) return true;
  const raw = String(row.getValue(columnId) ?? '').trim();
  if (filterValue.mode === 'non_empty') return raw.length > 0;
  if (filterValue.mode === 'empty') return raw.length === 0;
  if (filterValue.mode === 'values' && Array.isArray(filterValue.values)) {
    return filterValue.values.includes(raw);
  }
  return true;
};

/* ========== 表头多选筛选气泡（Radix Popover + 原生中文 IME 安全） ========== */
function ColumnFilterPopover({
  label,
  allValues,
  currentFilter,
  sortDir,
  onSetSort,
  onSetFilter,
}: {
  label: string;
  allValues: Array<{ value: string; count: number }>;
  currentFilter?: MultiFilterValue;
  sortDir: false | 'asc' | 'desc';
  onSetSort: (dir: false | 'asc' | 'desc') => void;
  onSetFilter: (val: MultiFilterValue | undefined) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState('');

  const filteredOptions = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return allValues;
    return allValues.filter((it) => (it.value || '(空白)').toLowerCase().includes(q));
  }, [allValues, search]);

  const selectedSet = React.useMemo(() => {
    if (!currentFilter) return null;
    if (currentFilter.mode === 'values') return new Set(currentFilter.values || []);
    return null;
  }, [currentFilter]);

  const isFiltered = Boolean(currentFilter);

  const toggleValue = (val: string) => {
    const base = selectedSet ? new Set(selectedSet) : new Set(allValues.map((a) => a.value));
    if (base.has(val)) base.delete(val);
    else base.add(val);
    if (base.size === allValues.length) {
      onSetFilter(undefined);
    } else {
      onSetFilter({ mode: 'values', values: Array.from(base) });
    }
  };

  const isOptionChecked = (val: string) => {
    if (currentFilter?.mode === 'non_empty') return val.length > 0;
    if (currentFilter?.mode === 'empty') return val.length === 0;
    return selectedSet ? selectedSet.has(val) : true;
  };

  const checkedVisibleCount = React.useMemo(
    () => filteredOptions.reduce((n, o) => n + (isOptionChecked(o.value) ? 1 : 0), 0),
    [filteredOptions, currentFilter, selectedSet],
  );
  const allVisibleChecked = filteredOptions.length > 0 && checkedVisibleCount === filteredOptions.length;
  const someVisibleChecked = checkedVisibleCount > 0 && checkedVisibleCount < filteredOptions.length;

  const toggleAllVisible = () => {
    if (allVisibleChecked) {
      if (!search.trim()) {
        onSetFilter({ mode: 'values', values: [] });
        return;
      }
      const base = selectedSet ? new Set(selectedSet) : new Set(allValues.map((a) => a.value));
      for (const o of filteredOptions) base.delete(o.value);
      onSetFilter({ mode: 'values', values: Array.from(base) });
    } else {
      if (!search.trim()) {
        onSetFilter(undefined);
        return;
      }
      const base = selectedSet ? new Set(selectedSet) : new Set<string>();
      for (const o of filteredOptions) base.add(o.value);
      if (base.size === allValues.length) onSetFilter(undefined);
      else onSetFilter({ mode: 'values', values: Array.from(base) });
    }
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setSearch('');
      }}
    >
      <PopoverTrigger asChild>
        <button
          type="button"
          onClick={(e) => e.stopPropagation()}
          aria-label={`筛选「${label}」`}
          className={cn(
            'inline-flex h-5 shrink-0 items-center gap-0.5 rounded-[4px] px-1 transition-colors cursor-pointer',
            isFiltered
              ? 'bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
              : 'text-[var(--text-tertiary)] opacity-0 group-hover/th:opacity-100 data-[state=open]:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
          )}
        >
          <Filter className="h-3 w-3" />
          {isFiltered && currentFilter?.mode === 'values' && (
            <span className="text-[10.5px] tabular-nums">{currentFilter.values?.length || 0}</span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[248px] p-2">
        {/* 排序快捷区 */}
        <div className="space-y-0.5 pb-1.5 border-b border-[var(--border-hairline)]">
          <button
            type="button"
            onClick={() => {
              onSetSort(sortDir === 'asc' ? false : 'asc');
              setOpen(false);
            }}
            className={cn(
              'flex w-full items-center justify-between rounded-[5px] px-2 py-1.5 text-[12.5px] cursor-pointer transition-colors',
              sortDir === 'asc'
                ? 'bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
                : 'text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
            )}
          >
            <span className="inline-flex items-center gap-1.5">
              <ArrowUp className="h-3.5 w-3.5" />
              <span>升序排列</span>
            </span>
            <span className="text-[11px] opacity-65">A → Z</span>
          </button>
          <button
            type="button"
            onClick={() => {
              onSetSort(sortDir === 'desc' ? false : 'desc');
              setOpen(false);
            }}
            className={cn(
              'flex w-full items-center justify-between rounded-[5px] px-2 py-1.5 text-[12.5px] cursor-pointer transition-colors',
              sortDir === 'desc'
                ? 'bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
                : 'text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
            )}
          >
            <span className="inline-flex items-center gap-1.5">
              <ArrowDown className="h-3.5 w-3.5" />
              <span>降序排列</span>
            </span>
            <span className="text-[11px] opacity-65">Z → A</span>
          </button>
        </div>

        {/* 筛选搜索与快捷操作 */}
        <div className="pt-2 space-y-2">
          <div className="flex items-center justify-between text-[11.5px] text-[var(--text-tertiary)] px-0.5">
            <span>按「{label}」筛选</span>
            <span className="tabular-nums">{allValues.length} 项</span>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-tertiary)]" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索选项…"
              className="h-7 w-full rounded-[5px] border border-[var(--border-default)] bg-[var(--bg-input)] pl-7 pr-6 text-[12.5px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] focus:outline-none focus:border-[var(--accent)]"
            />
            {search && (
              <button
                type="button"
                onClick={() => setSearch('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {/* WPS 风格：三态全选/清空复选框 + 仅非空/仅空白 */}
          <div className="flex items-center justify-between gap-1.5 border-b border-[var(--border-hairline)] pb-1.5">
            <button
              type="button"
              onClick={toggleAllVisible}
              className="flex items-center gap-2 rounded-[5px] px-1.5 py-1 text-[12px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer"
            >
              <span
                className={cn(
                  'flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border transition-colors',
                  allVisibleChecked || someVisibleChecked
                    ? 'border-[var(--accent)] bg-[var(--accent)] text-white'
                    : 'border-[var(--border-strong)] bg-transparent',
                )}
              >
                {allVisibleChecked ? (
                  <Check className="h-2.5 w-2.5 stroke-[3]" />
                ) : someVisibleChecked ? (
                  <span className="h-0.5 w-2 rounded-full bg-white" />
                ) : null}
              </span>
              <span>全选</span>
              <span className="text-[11px] font-normal text-[var(--text-tertiary)] tabular-nums">
                ({filteredOptions.length})
              </span>
            </button>

            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => onSetFilter(currentFilter?.mode === 'non_empty' ? undefined : { mode: 'non_empty' })}
                className={cn(
                  'rounded-[4px] border px-1.5 py-0.5 text-[10.5px] cursor-pointer transition-colors',
                  currentFilter?.mode === 'non_empty'
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
                    : 'border-[var(--border-hairline)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                非空
              </button>
              <button
                type="button"
                onClick={() => onSetFilter(currentFilter?.mode === 'empty' ? undefined : { mode: 'empty' })}
                className={cn(
                  'rounded-[4px] border px-1.5 py-0.5 text-[10.5px] cursor-pointer transition-colors',
                  currentFilter?.mode === 'empty'
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-medium'
                    : 'border-[var(--border-hairline)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]',
                )}
              >
                空白
              </button>
            </div>
          </div>

          {/* 复选列表（悬停显示「仅筛选此项」） */}
          <div className="max-h-52 overflow-y-auto space-y-0.5 pr-0.5">
            {filteredOptions.length === 0 ? (
              <div className="py-4 text-center text-[12px] text-[var(--text-tertiary)]">无匹配项</div>
            ) : (
              filteredOptions.map((opt) => {
                const checked = isOptionChecked(opt.value);
                return (
                  <div
                    key={opt.value || '__empty__'}
                    onClick={() => toggleValue(opt.value)}
                    className="group/opt flex w-full items-center justify-between gap-1.5 rounded-[5px] px-1.5 py-1 text-left text-[12.5px] hover:bg-[var(--bg-hover)] cursor-pointer"
                  >
                    <span className="flex min-w-0 flex-1 items-center gap-2">
                      <span
                        className={cn(
                          'flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border transition-colors',
                          checked
                            ? 'border-[var(--accent)] bg-[var(--accent)] text-white'
                            : 'border-[var(--border-strong)] bg-transparent',
                        )}
                      >
                        {checked && <Check className="h-2.5 w-2.5 stroke-[3]" />}
                      </span>
                      <span
                        className={cn(
                          'truncate',
                          opt.value ? 'text-[var(--text-primary)]' : 'text-[var(--text-tertiary)] italic',
                        )}
                      >
                        {opt.value || '(空白)'}
                      </span>
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onSetFilter({ mode: 'values', values: [opt.value] });
                      }}
                      className="hidden group-hover/opt:inline-flex shrink-0 rounded bg-[var(--accent)] px-1.5 py-0.5 text-[10px] font-medium text-white hover:brightness-110 cursor-pointer"
                    >
                      仅看
                    </button>
                    <span className="group-hover/opt:hidden shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {opt.count}
                    </span>
                  </div>
                );
              })
            )}
          </div>

          {isFiltered && (
            <div className="pt-1.5 border-t border-[var(--border-hairline)] flex justify-end">
              <Button size="sm" variant="ghost" onClick={() => onSetFilter(undefined)}>
                重置此列筛选
              </Button>
            </div>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/* ========== 行内编辑单元格（原生中文 IME 安全） ========== */
function InlineEditableCell<TData>({
  row,
  value,
  meta,
  canEdit,
}: {
  row: TData;
  value: string;
  meta: GridColumnMeta<TData>;
  canEdit: boolean;
}) {
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState(value);
  const [saving, setSaving] = React.useState(false);
  const composingRef = React.useRef(false);

  React.useEffect(() => {
    if (!editing) setDraft(value);
  }, [value, editing]);

  const commit = async (nextVal?: string) => {
    const finalVal = (nextVal !== undefined ? nextVal : draft).trim();
    setEditing(false);
    if (finalVal === value.trim() || !meta.onCommitEdit) return;
    setSaving(true);
    try {
      await meta.onCommitEdit(row, finalVal);
    } finally {
      setSaving(false);
    }
  };

  if (!canEdit || !meta.editable || !meta.onCommitEdit) {
    return (
      <div className={cn(!meta.multiline && 'truncate', meta.tabular && 'tabular-nums')}>
        {meta.renderCell ? meta.renderCell(row, value) : value || <span className="text-[var(--text-tertiary)]">—</span>}
      </div>
    );
  }

  if (editing) {
    if (meta.editOptions && meta.editOptions.length > 0) {
      return (
        <select
          autoFocus
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
            commit(e.target.value);
          }}
          onBlur={() => setEditing(false)}
          className="h-6 w-full rounded-[4px] border border-[var(--accent)] bg-[var(--bg-input)] px-1 text-[12.5px] text-[var(--text-primary)] focus:outline-none"
        >
          <option value="">—</option>
          {meta.editOptions.map((opt) => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </select>
      );
    }

    return (
      <input
        autoFocus
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onCompositionStart={() => {
          composingRef.current = true;
        }}
        onCompositionEnd={() => {
          composingRef.current = false;
        }}
        onBlur={() => {
          if (composingRef.current) return;
          commit();
        }}
        onKeyDown={(e) => {
          if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            setDraft(value);
            setEditing(false);
          }
        }}
        className="h-6 w-full rounded-[4px] border border-[var(--accent)] bg-[var(--bg-input)] px-1.5 text-[12.5px] text-[var(--text-primary)] focus:outline-none"
      />
    );
  }

  return (
    <div
      onDoubleClick={() => setEditing(true)}
      title="双击直接编辑"
      className={cn(
        'group/cell -mx-1.5 flex min-h-[24px] items-center rounded-[4px] px-1.5 transition-colors cursor-text hover:bg-[var(--bg-hover)]',
        saving && 'opacity-50',
        meta.tabular && 'tabular-nums',
      )}
    >
      <div className={cn("min-w-0 flex-1", !meta.multiline && "truncate")}>
        {meta.renderCell ? meta.renderCell(row, value) : value || <span className="text-[var(--text-tertiary)]">—</span>}
      </div>
    </div>
  );
}

/* ========== 主表格组件 ========== */
export function NotionDataGrid<TData>({
  data,
  columns,
  getRowId,
  renderRowActions,
  emptyText = '暂无记录',
  globalSearch = '',
  canEdit = false,
  onVisibleCountChange,
  onVisibleStateChange,
}: NotionDataGridProps<TData>) {
  const [sorting, setSorting] = React.useState<SortingState>([]);
  const [columnFilters, setColumnFilters] = React.useState<ColumnFiltersState>([]);

  // 计算每列的唯一值及频次供筛选气泡展示
  const columnDistinctValues = React.useMemo(() => {
    const map = new Map<string, Array<{ value: string; count: number }>>();
    for (const col of columns) {
      const counter = new Map<string, number>();
      for (const r of data) {
        const v = String(col.getValue(r) ?? '').trim();
        counter.set(v, (counter.get(v) || 0) + 1);
      }
      const list = Array.from(counter.entries())
        .map(([value, count]) => ({ value, count }))
        .sort((a, b) => {
          if (!a.value && b.value) return 1;
          if (a.value && !b.value) return -1;
          return zhCollator.compare(a.value, b.value);
        });
      map.set(col.key, list);
    }
    return map;
  }, [data, columns]);

  const tableColumns = React.useMemo<ColumnDef<TData, string>[]>(() => {
    const cols: ColumnDef<TData, string>[] = columns.map((meta) => ({
      id: meta.key,
      accessorFn: (row) => meta.getValue(row),
      size: meta.width || 130,
      minSize: meta.minWidth || 72,
      maxSize: 520,
      filterFn: multiValueFilterFn as FilterFn<TData>,
      sortingFn: (rowA, rowB, colId) =>
        zhCollator.compare(String(rowA.getValue(colId) || ''), String(rowB.getValue(colId) || '')),
      meta,
      cell: ({ row, getValue }) => (
        <InlineEditableCell row={row.original} value={getValue()} meta={meta} canEdit={canEdit} />
      ),
    }));

    if (renderRowActions) {
      cols.push({
        id: '__actions__',
        size: 46,
        minSize: 42,
        enableResizing: false,
        enableSorting: false,
        enableColumnFilter: false,
        header: () => null,
        cell: ({ row }) => renderRowActions(row.original),
      });
    }
    return cols;
  }, [columns, canEdit, renderRowActions]);

  const table = useReactTable({
    data,
    columns: tableColumns,
    getRowId,
    state: {
      sorting,
      columnFilters,
      globalFilter: globalSearch.trim(),
    },
    onSortingChange: setSorting,
    onColumnFiltersChange: setColumnFilters,
    globalFilterFn: (row, _colId, filterValue) => {
      const q = String(filterValue || '').trim().toLowerCase();
      if (!q) return true;
      for (const col of columns) {
        if (String(col.getValue(row.original) || '').toLowerCase().includes(q)) {
          return true;
        }
      }
      return false;
    },
    columnResizeMode: 'onChange',
    getCoreRowModel: getCoreRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const rows = table.getRowModel().rows;
  React.useEffect(() => {
    onVisibleCountChange?.(rows.length);
  }, [rows.length, onVisibleCountChange]);

  React.useEffect(() => {
    if (!onVisibleStateChange) return;
    const filterDesc = columnFilters.map((cf) => {
      const colLabel = columns.find((c) => c.key === cf.id)?.label || cf.id;
      const val = cf.value as MultiFilterValue | undefined;
      if (val?.mode === 'empty') return `${colLabel}=空白`;
      if (val?.mode === 'non_empty') return `${colLabel}=非空`;
      if (val?.mode === 'values') {
        const list = val.values || [];
        return `${colLabel}∈[${list.slice(0, 4).map((x) => x || '空白').join(',')}${list.length > 4 ? '…' : ''}]`;
      }
      return colLabel;
    });
    onVisibleStateChange({
      visibleRows: rows.map((r) => r.original),
      activeFilters: filterDesc,
    });
  }, [rows, columnFilters, columns, onVisibleStateChange]);

  const activeFilterCount = columnFilters.length;

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {/* 单一滚动画布：原生 sticky 表头 + 冻结列，天然同帧零错位 */}
      <div className="flex-1 overflow-auto">
        <table
          className="border-separate border-spacing-0 text-[13px]"
          style={{ width: table.getTotalSize(), minWidth: '100%' }}
        >
          <thead>
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((header) => {
                  const meta = header.column.columnDef.meta as GridColumnMeta<TData> | undefined;
                  const isStickyLeft = Boolean(meta?.stickyLeft);
                  const isActions = header.id === '__actions__';
                  const sortDir = header.column.getIsSorted();
                  const curFilter = header.column.getFilterValue() as MultiFilterValue | undefined;

                  return (
                    <th
                      key={header.id}
                      style={{ width: header.getSize(), minWidth: header.getSize() }}
                      className={cn(
                        'group/th sticky top-0 select-none border-b border-r border-[var(--border-hairline)] bg-[var(--bg-subtle)] px-3 py-2 text-left font-medium text-[var(--text-secondary)] last:border-r-0',
                        isStickyLeft && 'left-0 z-30 shadow-[2px_0_6px_rgba(0,0,0,0.08)] dark:shadow-[2px_0_8px_rgba(0,0,0,0.65)]',
                        isActions && 'right-0 z-30 border-l border-r-0 text-center px-1',
                        !isStickyLeft && !isActions && 'z-20',
                      )}
                    >
                      {isActions ? null : meta ? (
                        <div className="flex items-center justify-between gap-1 min-w-0">
                          <button
                            type="button"
                            onClick={header.column.getToggleSortingHandler()}
                            className="flex min-w-0 flex-1 items-center gap-1 text-left cursor-pointer hover:text-[var(--text-primary)]"
                          >
                            <span className="truncate">{meta.label}</span>
                            {canEdit && meta.editable && (
                              <Pencil
                                className="h-2.5 w-2.5 shrink-0 text-[var(--text-tertiary)] opacity-75"
                                aria-label="可编辑列"
                              />
                            )}
                            {sortDir === 'asc' ? (
                              <ArrowUp className="h-3 w-3 shrink-0 text-[var(--accent)]" />
                            ) : sortDir === 'desc' ? (
                              <ArrowDown className="h-3 w-3 shrink-0 text-[var(--accent)]" />
                            ) : (
                              <ArrowUpDown className="h-2.5 w-2.5 shrink-0 opacity-0 group-hover/th:opacity-45" />
                            )}
                          </button>

                          <ColumnFilterPopover
                            label={meta.label}
                            allValues={columnDistinctValues.get(meta.key) || []}
                            currentFilter={curFilter}
                            sortDir={sortDir}
                            onSetSort={(dir) => {
                              if (!dir) header.column.clearSorting();
                              else header.column.toggleSorting(dir === 'desc');
                            }}
                            onSetFilter={(val) => header.column.setFilterValue(val)}
                          />
                        </div>
                      ) : null}

                      {/* 自由列宽拖拽手柄 */}
                      {header.column.getCanResize() && (
                        <div
                          onMouseDown={header.getResizeHandler()}
                          onTouchStart={header.getResizeHandler()}
                          onClick={(e) => e.stopPropagation()}
                          className={cn(
                            'absolute right-0 top-0 h-full w-1.5 cursor-col-resize select-none touch-none transition-colors',
                            header.column.getIsResizing()
                              ? 'bg-[var(--accent)]'
                              : 'hover:bg-[var(--accent)]/60',
                          )}
                        />
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>

          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td
                  colSpan={tableColumns.length}
                  className="py-16 text-center text-[13px] text-[var(--text-tertiary)]"
                >
                  {emptyText}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr
                  key={row.id}
                  className="group/tr transition-colors hover:bg-[var(--bg-hover)]"
                >
                  {row.getVisibleCells().map((cell) => {
                    const meta = cell.column.columnDef.meta as GridColumnMeta<TData> | undefined;
                    const isStickyLeft = Boolean(meta?.stickyLeft);
                    const isActions = cell.column.id === '__actions__';
                    return (
                      <td
                        key={cell.id}
                        style={{ width: cell.column.getSize(), maxWidth: cell.column.getSize() }}
                        className={cn(
                          'border-b border-r border-[var(--border-hairline)] px-3 py-1.5 text-[var(--text-primary)] last:border-r-0',
                          isStickyLeft &&
                            'sticky left-0 z-10 bg-[var(--bg-canvas)] group-hover/tr:bg-[var(--bg-subtle)] font-medium shadow-[2px_0_6px_rgba(0,0,0,0.08)] dark:shadow-[2px_0_8px_rgba(0,0,0,0.65)]',
                          isActions &&
                            'sticky right-0 z-10 bg-[var(--bg-canvas)] group-hover/tr:bg-[var(--bg-subtle)] border-l border-r-0 px-1 text-center',
                        )}
                      >
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </td>
                    );
                  })}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* 底部极简状态汇总条 */}
      <div className="flex h-8 shrink-0 items-center justify-between border-t border-[var(--border-hairline)] bg-[var(--bg-subtle)]/60 px-3 text-[12px] text-[var(--text-secondary)]">
        <div className="flex items-center gap-2 tabular-nums">
          <span>
            显示 <strong className="font-medium text-[var(--text-primary)]">{rows.length}</strong> / {data.length} 条
          </span>
          {activeFilterCount > 0 && (
            <button
              type="button"
              onClick={() => setColumnFilters([])}
              className="inline-flex items-center gap-1 rounded-[4px] bg-[var(--accent-soft)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--accent-text)] hover:opacity-85 cursor-pointer"
            >
              <span>清除 {activeFilterCount} 项列筛选</span>
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
        {canEdit && (
          <span className="hidden sm:inline text-[11.5px] text-[var(--text-tertiary)]">
            带铅笔标记的列支持点击行内编辑
          </span>
        )}
      </div>
    </div>
  );
}
