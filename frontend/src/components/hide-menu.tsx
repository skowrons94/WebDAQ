'use client'

import { EyeOff } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useToast } from '@/components/ui/use-toast'
import { HIDE_CHOICES, useSnoozeStore } from '@/store/snooze-store'

/**
 * "Hide for 1 hour / 8 hours / a day / a week": this warning, for this person
 * only. It comes back when the time is up (services/snoozes.py).
 */
export function HideMenu({ keys, what, compact = false }: { keys: string[]; what: string; compact?: boolean }) {
  const hide = useSnoozeStore((s) => s.hide)
  const { toast } = useToast()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size={compact ? 'icon' : 'sm'} aria-label={`Hide ${what} for a while`}
                className={compact ? 'h-8 w-8 shrink-0' : 'h-8 shrink-0 gap-1.5 px-2 text-xs'}
                onClick={(e) => { e.stopPropagation(); e.preventDefault() }}>
          <EyeOff className="h-4 w-4" aria-hidden="true" />
          {!compact && 'Hide'}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Hide for me, for</DropdownMenuLabel>
        {HIDE_CHOICES.map((c) => (
          <DropdownMenuItem key={c.minutes} onSelect={() => {
            hide(keys, c.minutes).catch(() => toast({ title: 'Not hidden', description: 'The server did not keep it.', variant: 'destructive' }))
          }}>{c.label}</DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
