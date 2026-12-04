import React from 'react';
import type { LucideIcon } from 'lucide-react';

export type StatusTone = 'neutral' | 'accent' | 'success' | 'warning' | 'danger';

const TONE_CLASSES: Record<StatusTone, string> = {
  neutral: 'border-slate-700/70 bg-slate-900/70 text-slate-300',
  accent: 'border-sky-500/30 bg-sky-500/10 text-sky-300',
  success: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300',
  warning: 'border-amber-500/30 bg-amber-500/10 text-amber-200',
  danger: 'border-rose-500/30 bg-rose-500/10 text-rose-300',
};

export const StatusPill: React.FC<{
  tone?: StatusTone;
  children: React.ReactNode;
  className?: string;
}> = ({ tone = 'neutral', children, className = '' }) => (
  <span
    className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium whitespace-nowrap ${TONE_CLASSES[tone]} ${className}`}
  >
    {children}
  </span>
);

export const PanelSurface: React.FC<{
  children: React.ReactNode;
  className?: string;
}> = ({ children, className = '' }) => (
  <div className={`rounded-xl border border-slate-800/80 bg-[#0b111a] ${className}`}>
    {children}
  </div>
);

export const ToolbarRow: React.FC<{
  children: React.ReactNode;
  className?: string;
}> = ({ children, className = '' }) => (
  <div
    className={`flex min-h-10 items-center justify-between gap-2 border-b border-slate-800/80 bg-[#0b111a] px-3 py-1.5 shrink-0 ${className}`}
  >
    {children}
  </div>
);

export type ActionButtonVariant = 'secondary' | 'primary' | 'danger' | 'ghost';

const ACTION_BUTTON_CLASSES: Record<ActionButtonVariant, string> = {
  secondary:
    'border-slate-700/80 bg-[#0f1722] text-slate-200 hover:border-slate-600 hover:bg-[#141e2e] hover:text-white',
  primary:
    'border-sky-400/40 bg-sky-500/15 text-sky-100 hover:border-sky-400/60 hover:bg-sky-500/25',
  danger:
    'border-rose-500/35 bg-rose-500/12 text-rose-200 hover:border-rose-500/55 hover:bg-rose-500/22',
  ghost:
    'border-transparent bg-transparent text-slate-300 hover:bg-slate-800/60 hover:text-white',
};

export const ActionButton: React.FC<
  React.ButtonHTMLAttributes<HTMLButtonElement> & {
    variant?: ActionButtonVariant;
  }
> = ({ variant = 'secondary', className = '', type = 'button', children, ...rest }) => (
  <button
    type={type}
    className={`inline-flex h-7.5 items-center justify-center gap-1.5 rounded-md border px-2.5 text-xs font-medium whitespace-nowrap transition disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer ${ACTION_BUTTON_CLASSES[variant]} ${className}`}
    {...rest}
  >
    {children}
  </button>
);

export interface SegmentedTabItem<T extends string = string> {
  id: T;
  label: string;
  badge?: string | number;
  icon?: LucideIcon;
  idAttr?: string;
  testId?: string;
}

export function SegmentedTabs<T extends string>({
  items,
  activeId,
  onChange,
  className = '',
}: {
  items: readonly SegmentedTabItem<T>[];
  activeId: T;
  onChange: (id: T) => void;
  className?: string;
}) {
  return (
    <div className={`inline-flex items-center gap-1 rounded-lg border border-slate-800 bg-[#080c12] p-0.5 ${className}`}>
      {items.map((item) => {
        const Icon = item.icon;
        const active = item.id === activeId;
        return (
          <button
            key={item.id}
            id={item.idAttr}
            type="button"
            data-testid={item.testId}
            onClick={() => onChange(item.id)}
            className={`inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium whitespace-nowrap transition cursor-pointer ${
              active
                ? 'bg-[#0f1722] text-slate-100 border border-slate-700/80 shadow-sm'
                : 'border border-transparent text-slate-300 hover:text-white'
            }`}
          >
            {Icon && <Icon className={`h-3.5 w-3.5 ${active ? 'text-sky-400' : 'text-slate-400'}`} />}
            <span>{item.label}</span>
            {item.badge !== undefined && item.badge !== null && (
              <span className="rounded bg-slate-800 px-1.5 text-[11px] font-mono text-slate-200">
                {item.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export const PanelEmptyState: React.FC<{
  icon: LucideIcon;
  title: string;
  description?: string;
  action?: React.ReactNode;
}> = ({ icon: Icon, title, description, action }) => (
  <div className="flex h-full flex-col items-center justify-center px-6 py-12 text-center">
    <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-xl border border-slate-800 bg-[#0f1722] text-slate-400">
      <Icon className="h-5 w-5" />
    </div>
    <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
    {description && <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-400">{description}</p>}
    {action && <div className="mt-4">{action}</div>}
  </div>
);
