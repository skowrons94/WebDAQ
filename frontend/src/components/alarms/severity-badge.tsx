import { AlertOctagon, AlertTriangle, CheckCircle2, Info } from 'lucide-react'

import { cn } from '@/lib/utils'
import { SEVERITY_LABELS, type Severity } from '@/lib/alarm-rules'

const STYLES: Record<Severity, { cls: string; Icon: React.ElementType }> = {
  critical: { cls: 'border-transparent bg-destructive text-destructive-foreground', Icon: AlertOctagon },
  warning: { cls: 'border-transparent bg-warning text-warning-foreground', Icon: AlertTriangle },
  info: { cls: 'border-border bg-muted text-foreground', Icon: Info },
}

/**
 * A severity as colour, icon and word together, so that it reads in a dim
 * control room and in greyscale. `quiet` for an alarm someone has taken or
 * that is over: the same word, no longer shouting.
 */
export function SeverityBadge({ severity, quiet = false, className }: {
  severity: Severity
  quiet?: boolean
  className?: string
}) {
  const { cls, Icon } = STYLES[severity] ?? STYLES.info
  return (
    <span className={cn(
      'inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-0.5 text-xs font-semibold',
      quiet ? 'border-border bg-transparent text-muted-foreground' : cls, className)}>
      {quiet ? <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" /> : <Icon className="h-3.5 w-3.5" aria-hidden="true" />}
      {SEVERITY_LABELS[severity] ?? severity}
    </span>
  )
}
