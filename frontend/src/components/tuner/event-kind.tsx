'use client'

import { useEffect, useState } from 'react'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import type { WaveformKind } from '@/lib/api'

export const KIND_LABELS: Record<WaveformKind, string> = {
  any: 'Latest', good: 'Clean', pileup: 'Pile-up', saturated: 'Saturated',
}
const KEY = 'waveform-event-kind'

/** Which event's trace to show, the same on the Waveforms page and the Tuner (this browser only). */
export function useEventKind(): [WaveformKind, (k: WaveformKind) => void] {
  const [kind, setKind] = useState<WaveformKind>(() => {
    try {
      const v = typeof window !== 'undefined' ? window.localStorage.getItem(KEY) : null
      return (v && v in KIND_LABELS ? v : 'any') as WaveformKind
    } catch { return 'any' }
  })
  useEffect(() => {
    try { window.localStorage.setItem(KEY, kind) } catch { /* private mode */ }
  }, [kind])
  return [kind, setKind]
}

/** Latest, or the latest clean, piled-up or saturated event. Trace 2 and the probes exist for Latest only. */
export function EventKindPicker({ value, onChange }: { value: WaveformKind; onChange: (k: WaveformKind) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span className="text-sm text-muted-foreground">Show</span>
      <ToggleGroup type="single" value={value} size="sm" onValueChange={(v) => v && onChange(v as WaveformKind)} aria-label="Event kind">
        {(Object.keys(KIND_LABELS) as WaveformKind[]).map((k) => (
          <ToggleGroupItem key={k} value={k} className="px-3 text-xs"
                           title={k === 'any' ? 'Latest event' : `Latest ${KIND_LABELS[k].toLowerCase()} event`}>
            {KIND_LABELS[k]}
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
      {value !== 'any' && <span className="text-xs text-muted-foreground">Trace 2 and probes: Latest only</span>}
    </div>
  )
}
