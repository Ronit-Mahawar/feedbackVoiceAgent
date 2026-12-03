// Small shared pieces: the same labels, severity marks and sentiment chips as the Jinja pages.
import type { ReactNode } from 'react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { cn } from '@/lib/utils'
import { label } from '@/lib/format'
import type { Sentiment } from '@/lib/types'

export function SeverityMark({ level }: { level: string }) {
  const high = level === 'high' || level === 'urgent'
  const mid = level === 'medium' || level === 'normal'
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"
        className={high ? 'text-critical' : mid ? 'text-serious' : 'text-muted-foreground'}>
        {high ? <path d="M6 1 11 10H1Z" fill="currentColor" />
          : mid ? <rect x="2" y="2" width="8" height="8" rx="1" fill="currentColor" />
          : <circle cx="6" cy="6" r="3.5" fill="currentColor" />}
      </svg>
      {label(level)}
    </span>
  )
}

const dot: Record<string, string> = { positive: 'bg-pos', negative: 'bg-neg', mixed: 'bg-mid', neutral: 'bg-mid' }

export function SentimentChip({ s }: { s: Sentiment }) {
  if (!s) return <span className="text-muted-foreground">-</span>
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs whitespace-nowrap">
      <span className={cn('size-2 rounded-full', dot[s] ?? 'bg-mid')} />
      {label(s)}
    </span>
  )
}

export function Panel({ title, sub, className, children, action }: {
  title: string; sub?: ReactNode; className?: string; children: ReactNode; action?: ReactNode
}) {
  return (
    <Card className={className}>
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div className="space-y-1">
          <CardTitle className="font-heading text-lg font-normal">{title}</CardTitle>
          {sub && <CardDescription>{sub}</CardDescription>}
        </div>
        {action}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

export const Empty = ({ children }: { children: ReactNode }) => (
  <div className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">{children}</div>
)

export const SectionTitle = ({ children }: { children: ReactNode }) => (
  <div className="mt-6 mb-2 font-mono text-[11px] tracking-wider text-muted-foreground uppercase">{children}</div>
)

export function Quote({ children }: { children: ReactNode }) {
  return <blockquote className="mt-1 border-l-2 border-brand/60 pl-3 text-sm text-muted-foreground italic">“{children}”</blockquote>
}

/** Horizontal bar used for issue categories and call outcomes. */
export function HBar({ name, value, max, note }: { name: string; value: number; max: number; note?: ReactNode }) {
  return (
    <div className="grid grid-cols-[9rem_1fr] items-center gap-3 py-1 text-sm">
      <span className="truncate" title={name}>{name}</span>
      <div className="flex items-center gap-2">
        <div className="h-3 rounded-sm bg-pos" style={{ width: `${(85 * value) / (max || 1)}%` }}
          role="img" aria-label={`${name}: ${value}`} />
        <span className="tabular-nums">{value}{note}</span>
      </div>
    </div>
  )
}
