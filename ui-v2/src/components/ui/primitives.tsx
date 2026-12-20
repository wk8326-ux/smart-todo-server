import * as React from 'react';
import * as DialogPrimitive from '@radix-ui/react-dialog';
import * as DropdownPrimitive from '@radix-ui/react-dropdown-menu';
import * as PopoverPrimitive from '@radix-ui/react-popover';
import * as SelectPrimitive from '@radix-ui/react-select';
import * as TooltipPrimitive from '@radix-ui/react-tooltip';
import { Check, ChevronDown, Search, X } from 'lucide-react';
import { Separator, type SeparatorProps } from 'react-resizable-panels';
import { Toaster, toast as sonnerToast } from 'sonner';
import { cn } from '../../lib/utils';

/* ========== Button ========== */
export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger';
  size?: 'sm' | 'md' | 'icon';
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant = 'secondary', size = 'md', type = 'button', ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(
          'inline-flex items-center justify-center gap-1.5 rounded-full font-medium whitespace-nowrap select-none transition-all duration-150 active:scale-[0.97] cursor-pointer disabled:opacity-40 disabled:pointer-events-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--border-strong)]',
          size === 'sm' && 'h-7 px-3 text-[12.5px]',
          size === 'md' && 'h-8 px-3.5 text-[13px]',
          size === 'icon' && 'h-7 w-7 p-0',
          variant === 'primary' &&
            'bg-[var(--btn-primary-bg)] text-[var(--btn-primary-text)] hover:bg-[var(--btn-primary-hover)] shadow-[var(--shadow-sm)]',
          variant === 'secondary' &&
            'bg-[var(--bg-elevated)] text-[var(--text-primary)] border border-[var(--border-default)] hover:bg-[var(--bg-hover)]',
          variant === 'ghost' &&
            'bg-transparent text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
          variant === 'danger' &&
            'bg-[var(--status-red-soft)] text-[var(--status-red)] hover:bg-[var(--status-red)] hover:text-white',
          className,
        )}
        {...props}
      />
    );
  },
);
Button.displayName = 'Button';

/* ========== Input ========== */
export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => {
    return (
      <input
        ref={ref}
        className={cn(
          'h-8 w-full rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] px-2.5 text-[13px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] transition-colors duration-150 focus:outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[var(--accent)]/15 disabled:opacity-50',
          className,
        )}
        {...props}
      />
    );
  },
);
Input.displayName = 'Input';

/* ========== Badge ========== */
export function Badge({
  children,
  tone = 'neutral',
  className,
}: {
  children: React.ReactNode;
  tone?: 'neutral' | 'green' | 'amber' | 'red' | 'blue';
  className?: string;
}) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-[5px] px-2 py-0.5 text-[11.5px] font-medium whitespace-nowrap leading-4',
        tone === 'neutral' && 'bg-[var(--bg-hover)] text-[var(--text-secondary)]',
        tone === 'green' && 'bg-[var(--status-green-soft)] text-[var(--status-green)]',
        tone === 'amber' && 'bg-[var(--status-amber-soft)] text-[var(--status-amber)]',
        tone === 'red' && 'bg-[var(--status-red-soft)] text-[var(--status-red)]',
        tone === 'blue' && 'bg-[var(--accent-soft)] text-[var(--accent-text)]',
        className,
      )}
    >
      {children}
    </span>
  );
}

/* ========== Select (Radix UI — 完整展示文本、绝不截断、防出屏) ========== */
export interface SelectOption {
  value: string;
  label: string;
  description?: string;
}

export function NotionSelect({
  value,
  onValueChange,
  options,
  placeholder = '请选择',
  className,
  size = 'md',
  disabled,
}: {
  value: string;
  onValueChange: (val: string) => void;
  options: SelectOption[];
  placeholder?: string;
  className?: string;
  size?: 'sm' | 'md';
  disabled?: boolean;
}) {
  const currentLabel = React.useMemo(
    () => options.find((o) => o.value === value)?.label || placeholder,
    [options, value, placeholder],
  );
  return (
    <SelectPrimitive.Root value={value} onValueChange={onValueChange} disabled={disabled}>
      <SelectPrimitive.Trigger
        title={currentLabel}
        className={cn(
          'inline-flex items-center justify-between gap-1.5 rounded-[6px] border border-[var(--border-default)] bg-[var(--bg-input)] text-[var(--text-primary)] whitespace-nowrap overflow-hidden transition-colors duration-150 cursor-pointer hover:bg-[var(--bg-hover)] focus:outline-none focus:border-[var(--accent)] focus:ring-2 focus:ring-[var(--accent)]/15 disabled:opacity-50',
          size === 'sm' ? 'h-7 px-2 text-[12px]' : 'h-8 px-2.5 text-[13px]',
          className,
        )}
      >
        <span className="min-w-0 flex-1 truncate text-left">
          <SelectPrimitive.Value placeholder={placeholder} />
        </span>
        <SelectPrimitive.Icon asChild>
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content
          position="popper"
          sideOffset={4}
          className="animate-pop-in z-50 min-w-[var(--radix-select-trigger-width)] max-w-[380px] overflow-hidden rounded-[8px] bg-[var(--bg-elevated)] p-1 shadow-[var(--shadow-popover)]"
        >
          <SelectPrimitive.Viewport className="max-h-72">
            {options.map((opt) => (
              <SelectPrimitive.Item
                key={opt.value}
                value={opt.value}
                className="relative flex cursor-pointer select-none items-center gap-2 rounded-[5px] py-1.5 pl-7 pr-3 text-[13px] text-[var(--text-primary)] outline-none data-[highlighted]:bg-[var(--bg-hover)]"
              >
                <SelectPrimitive.ItemIndicator className="absolute left-2 inline-flex items-center justify-center">
                  <Check className="h-3.5 w-3.5 text-[var(--accent)]" />
                </SelectPrimitive.ItemIndicator>
                <div className="min-w-0">
                  <SelectPrimitive.ItemText>{opt.label}</SelectPrimitive.ItemText>
                  {opt.description && (
                    <div className="text-[11.5px] text-[var(--text-tertiary)] leading-snug mt-0.5">
                      {opt.description}
                    </div>
                  )}
                </div>
              </SelectPrimitive.Item>
            ))}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}

/* ========== Popover (Radix UI — 筛选气泡原生防出屏) ========== */
export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;
export const PopoverAnchor = PopoverPrimitive.Anchor;

export function PopoverContent({
  children,
  className,
  align = 'start',
  sideOffset = 6,
}: {
  children: React.ReactNode;
  className?: string;
  align?: 'start' | 'center' | 'end';
  sideOffset?: number;
}) {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Content
        align={align}
        sideOffset={sideOffset}
        collisionPadding={12}
        className={cn(
          'animate-pop-in z-50 rounded-[10px] bg-[var(--bg-elevated)] text-[var(--text-primary)] shadow-[var(--shadow-popover)] focus:outline-none',
          className,
        )}
      >
        {children}
      </PopoverPrimitive.Content>
    </PopoverPrimitive.Portal>
  );
}

/* ========== Dialog (Radix UI) ========== */
export const Dialog = DialogPrimitive.Root;
export const DialogTrigger = DialogPrimitive.Trigger;
export const DialogClose = DialogPrimitive.Close;

export function DialogContent({
  children,
  className,
  title,
  description,
  hideHeader,
}: {
  children: React.ReactNode;
  className?: string;
  title?: string;
  description?: string;
  hideHeader?: boolean;
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="animate-overlay-in fixed inset-0 z-50 bg-black/35 backdrop-blur-[1px]" />
      <DialogPrimitive.Content
        className={cn(
          'animate-dialog-in fixed left-1/2 top-1/2 z-50 w-[min(92vw,760px)] max-h-[86vh] -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-[12px] bg-[var(--bg-elevated)] text-[var(--text-primary)] shadow-[var(--shadow-dialog)] focus:outline-none',
          className,
        )}
      >
        {hideHeader ? (
          <>
            <DialogPrimitive.Title className="sr-only">{title || '对话框'}</DialogPrimitive.Title>
            {description && <DialogPrimitive.Description className="sr-only">{description}</DialogPrimitive.Description>}
          </>
        ) : (
          <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-5 py-3.5">
            <div>
              <DialogPrimitive.Title className="text-[15px] font-semibold tracking-tight">
                {title}
              </DialogPrimitive.Title>
              {description && (
                <DialogPrimitive.Description className="text-[12px] text-[var(--text-secondary)] mt-0.5">
                  {description}
                </DialogPrimitive.Description>
              )}
            </div>
            <DialogPrimitive.Close asChild>
              <button
                type="button"
                aria-label="关闭"
                className="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </DialogPrimitive.Close>
          </div>
        )}
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

/* ========== Dropdown Menu (Radix UI) ========== */
export const DropdownMenu = DropdownPrimitive.Root;
export const DropdownMenuTrigger = DropdownPrimitive.Trigger;

export function DropdownMenuContent({
  children,
  className,
  align = 'end',
  sideOffset = 4,
}: {
  children: React.ReactNode;
  className?: string;
  align?: 'start' | 'center' | 'end';
  sideOffset?: number;
}) {
  return (
    <DropdownPrimitive.Portal>
      <DropdownPrimitive.Content
        align={align}
        sideOffset={sideOffset}
        className={cn(
          'animate-pop-in z-50 min-w-[168px] overflow-hidden rounded-[8px] bg-[var(--bg-elevated)] p-1 shadow-[var(--shadow-popover)]',
          className,
        )}
      >
        {children}
      </DropdownPrimitive.Content>
    </DropdownPrimitive.Portal>
  );
}

export function DropdownMenuItem({
  children,
  onSelect,
  danger,
  disabled,
  className,
}: {
  children: React.ReactNode;
  onSelect?: (event: Event) => void;
  danger?: boolean;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <DropdownPrimitive.Item
      disabled={disabled}
      onSelect={onSelect}
      className={cn(
        'flex cursor-pointer select-none items-center gap-2 rounded-[5px] px-2.5 py-1.5 text-[13px] outline-none transition-colors data-[disabled]:opacity-40 data-[disabled]:pointer-events-none',
        danger
          ? 'text-[var(--status-red)] data-[highlighted]:bg-[var(--status-red-soft)]'
          : 'text-[var(--text-primary)] data-[highlighted]:bg-[var(--bg-hover)]',
        className,
      )}
    >
      {children}
    </DropdownPrimitive.Item>
  );
}

export function DropdownMenuSeparator() {
  return <DropdownPrimitive.Separator className="my-1 h-px bg-[var(--border-hairline)]" />;
}

/* ========== Tooltip (Radix UI) ========== */
export const TooltipProvider = TooltipPrimitive.Provider;

export function Tooltip({
  content,
  children,
  side = 'top',
}: {
  content: string;
  children: React.ReactNode;
  side?: 'top' | 'bottom' | 'left' | 'right';
}) {
  return (
    <TooltipPrimitive.Root delayDuration={320}>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          side={side}
          sideOffset={6}
          className="z-50 rounded-[6px] bg-[#2f2e2a] px-2 py-1 text-[11.5px] font-medium text-white shadow-md dark:bg-[#3a3a3a]"
        >
          {content}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}

/* ========== GPT 风格无框药丸分段切换 ========== */
export function UnderlineTabs<T extends string>({
  value,
  onChange,
  items,
  className,
}: {
  value: T;
  onChange: (next: T) => void;
  items: Array<{ id: T; label: string; count?: number; icon?: React.ReactNode }>;
  className?: string;
}) {
  return (
    <div className={cn('inline-flex items-center gap-4', className)} role="tablist">
      {items.map((it) => {
        const active = it.id === value;
        return (
          <button
            key={it.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(it.id)}
            className={cn(
              'relative inline-flex items-center gap-1.5 py-1 text-[13px] transition-colors cursor-pointer select-none',
              active
                ? 'font-semibold text-[var(--text-primary)] after:absolute after:inset-x-0 after:-bottom-[5px] after:h-[2px] after:rounded-full after:bg-[var(--text-primary)]'
                : 'text-[var(--text-tertiary)] hover:text-[var(--text-secondary)]',
            )}
          >
            {it.icon}
            <span>{it.label}</span>
            {typeof it.count === 'number' && (
              <span className={cn('text-[11px] tabular-nums', active ? 'opacity-80' : 'opacity-60')}>
                {it.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export function SegmentedPills<T extends string>({
  value,
  onChange,
  items,
  className,
}: {
  value: T;
  onChange: (val: T) => void;
  items: Array<{ id: T; label: string; count?: number }>;
  className?: string;
}) {
  return (
    <div className={cn('inline-flex items-center gap-0.5', className)}>
      {items.map((item) => {
        const active = item.id === value;
        return (
          <button
            key={item.id}
            type="button"
            onClick={() => onChange(item.id)}
            className={cn(
              'inline-flex h-7 items-center gap-1.5 rounded-full px-3 text-[12.5px] transition-all duration-150 active:scale-[0.97] cursor-pointer whitespace-nowrap',
              active
                ? 'bg-[var(--bg-active)] font-medium text-[var(--text-primary)]'
                : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]',
            )}
          >
            <span>{item.label}</span>
            {item.count !== undefined && (
              <span className="text-[11px] opacity-65 tabular-nums">{item.count}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

/* ========== GPT 风格胶囊搜索框 ========== */
export function PillSearchInput({
  value,
  onChange,
  placeholder = '搜索…',
  className,
}: {
  value: string;
  onChange: (val: string) => void;
  placeholder?: string;
  className?: string;
}) {
  return (
    <div className={cn('relative', className)}>
      <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-tertiary)]" />
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="h-7 w-full rounded-full border border-[var(--border-default)] bg-[var(--bg-input)] pl-8 pr-7 text-[12.5px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] transition-colors focus:outline-none focus:border-[var(--border-strong)]"
      />
      {value && (
        <button
          type="button"
          onClick={() => onChange('')}
          aria-label="清空搜索"
          className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
        >
          <X className="h-3 w-3" />
        </button>
      )}
    </div>
  );
}

/* ========== Resizable Separator（react-resizable-panels 统一样式句柄，双击复原） ========== */
export function ResizeSeparator({ className, ...props }: SeparatorProps) {
  return (
    <Separator
      title="拖拽调整宽度（双击复原）"
      className={cn(
        'group relative w-[5px] shrink-0 cursor-col-resize bg-transparent focus:outline-none select-none',
        className,
      )}
      {...props}
    >
      <div className="pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-[var(--border-hairline)] transition-all duration-150 group-hover:w-[2px] group-hover:bg-[var(--border-strong)] group-data-[separator=active]:w-[2px] group-data-[separator=active]:bg-[var(--accent)]" />
    </Separator>
  );
}

/* ========== Toast（基于 Sonner，支持带「撤回」按钮的高级交互） ========== */
export interface ToastOptions {
  description?: string;
  duration?: number;
  action?: {
    label: string;
    onClick: () => void;
  };
}

interface ToastCtxValue {
  toast: (message: string, tone?: 'neutral' | 'success' | 'error', options?: ToastOptions) => void;
}

const ToastContext = React.createContext<ToastCtxValue>({ toast: () => {} });

export function useToast() {
  return React.useContext(ToastContext);
}

export function ToastProvider({ children, theme = 'light' }: { children: React.ReactNode; theme?: 'light' | 'dark' }) {
  const toast = React.useCallback(
    (message: string, tone: 'neutral' | 'success' | 'error' = 'neutral', options?: ToastOptions) => {
      const opts = {
        description: options?.description,
        duration: options?.duration ?? (options?.action ? 4500 : 2800),
        action: options?.action
          ? {
              label: options.action.label,
              onClick: options.action.onClick,
            }
          : undefined,
      };
      if (tone === 'error') {
        sonnerToast.error(message, opts);
      } else if (tone === 'success') {
        sonnerToast.success(message, opts);
      } else {
        sonnerToast(message, opts);
      }
    },
    [],
  );

  return (
    <ToastContext.Provider value={{ toast }}>
      {children}
      <Toaster
        position="bottom-right"
        theme={theme}
        richColors={false}
        closeButton={false}
        toastOptions={{
          classNames: {
            toast:
              '!rounded-[10px] !border !border-[var(--border-default)] !bg-[var(--bg-elevated)] !text-[var(--text-primary)] !shadow-[var(--shadow-popover)] !text-[13px] !py-2.5 !px-3.5',
            description: '!text-[12px] !text-[var(--text-secondary)]',
            actionButton:
              '!rounded-full !bg-[var(--btn-primary-bg)] !text-[var(--btn-primary-text)] !text-[11.5px] !font-medium !px-2.5 !h-6 hover:!opacity-90 !cursor-pointer',
          },
        }}
      />
    </ToastContext.Provider>
  );
}
