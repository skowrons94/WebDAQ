'use client'

import { useEffect, useRef, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import type { SlowDevice, SlowScheme, SlowSchemeItem } from '@/lib/api'
import { commandsBlocked, schemeActions, schemeState, type SchemeTone } from '@/lib/slow-control'
import { cn } from '@/lib/utils'
import { ActionButton } from './action-button'

// Colours by tone, from the theme (light and dark): the same as the status badges.
const FILL: Record<SchemeTone, string> = {
  on: 'fill-success', off: 'fill-muted-foreground/40', neutral: 'fill-primary/30', moving: 'fill-warning',
  error: 'fill-destructive', unknown: 'fill-background', quiet: 'fill-muted', missing: 'fill-background',
}
const STROKE: Record<SchemeTone, string> = {
  on: 'stroke-success', off: 'stroke-muted-foreground', neutral: 'stroke-primary', moving: 'stroke-warning',
  error: 'stroke-destructive', unknown: 'stroke-muted-foreground', quiet: 'stroke-muted-foreground', missing: 'stroke-destructive',
}
const DASHED: SchemeTone[] = ['unknown', 'missing']

/**
 * The setup as drawn in its scheme, with the devices' live readings. A click
 * on a valve, pump or relay shows its commands, the same buttons (with their
 * confirmations and interlocks) as on its device card.
 */
export function SchemeView({ scheme, devices, canAct, onChanged }: {
  scheme: SlowScheme
  devices: SlowDevice[]
  canAct: boolean
  onChanged: () => void
}) {
  const [selected, setSelected] = useState<number | null>(null)
  const panel = useRef<HTMLDivElement>(null)
  // The chosen item's commands come into view (below a tall drawing).
  useEffect(() => {
    if (selected !== null) panel.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [selected])
  const [w, h] = scheme.size
  const chosen = selected !== null ? scheme.items[selected] : null
  const chosenState = chosen ? schemeState(chosen, devices) : null

  return (
    <div className="grid gap-3">
      <Card className="min-w-0 overflow-hidden">
        {/* Readable on a phone: at least ~700 px wide, scrolled inside its frame. */}
        <CardContent className="overflow-x-auto p-2">
          <svg viewBox={`0 0 ${w} ${h}`} className="h-auto w-full select-none" style={{ minWidth: Math.min(w, 700) }}
               role="img" aria-label="Scheme of the setup"
               onClick={() => setSelected(null)}>
            {scheme.background && (
              <image href={scheme.background} x={0} y={0} width={w} height={h} preserveAspectRatio="xMidYMid meet" opacity={0.85} />
            )}
            {scheme.items.map((item, i) => item.type === 'pipe' ? <Pipe key={i} item={item} /> : null)}
            {scheme.items.map((item, i) => item.type === 'box' ? <Box key={i} item={item} /> : null)}
            {scheme.items.map((item, i) => {
              if (item.type === 'pipe' || item.type === 'box') return null
              if (item.type === 'text') return <Label key={i} item={item} />
              const state = schemeState(item, devices)
              return (
                <g key={i} role="button" tabIndex={0} aria-label={`${item.label || state.reading?.label || item.reading}: ${state.text}`}
                   className={cn('cursor-pointer outline-none [&:focus-visible_.halo]:opacity-100',
                                 state.tone === 'quiet' && 'opacity-50')}
                   onClick={(e) => { e.stopPropagation(); setSelected(i) }}
                   onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSelected(i) } }}>
                  <Live item={item} tone={state.tone} text={state.text} chosen={selected === i}
                        label={item.label || state.reading?.label || item.reading || ''} />
                </g>
              )
            })}
          </svg>
        </CardContent>
      </Card>

      {chosen && chosenState && (
        <Card ref={panel} className="min-w-0">
          <CardContent className="flex flex-wrap items-center gap-x-4 gap-y-2 p-4 text-sm">
            <div className="min-w-0">
              <p className="font-medium">{chosen.label || chosenState.reading?.label || chosen.reading}</p>
              <p className="text-xs text-muted-foreground">{chosen.device}</p>
            </div>
            <span className="font-mono tabular-nums">{chosenState.text}</span>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              {canAct && chosenState.device && ['valve', 'pump', 'relay'].includes(chosen.type) &&
                schemeActions(chosen, chosenState.device).length === 0 && (
                <span className="text-xs text-muted-foreground">
                  {chosenState.device.driver === 'ni_cdaq' && !chosenState.device.actions.length ? 'Read only: no commands.' : 'No commands.'}
                </span>
              )}
              {canAct && chosenState.device && schemeActions(chosen, chosenState.device).map((a) => (
                <ActionButton key={a.id} device={chosenState.device!} action={a} onDone={onChanged}
                              blocked={commandsBlocked(chosenState.device!)} />
              ))}
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  )
}

export function Pipe({ item }: { item: SlowSchemeItem }) {
  return (
    <polyline points={(item.points ?? []).map((p) => p.join(',')).join(' ')} fill="none"
              className="stroke-muted-foreground/60" strokeWidth={item.width ?? 6} strokeLinecap="round" strokeLinejoin="round" />
  )
}

export function Box({ item }: { item: SlowSchemeItem }) {
  const [x, y] = item.at ?? [0, 0]
  const [bw, bh] = Array.isArray(item.size) ? item.size : [100, 60]
  return (
    <g>
      <rect x={x} y={y} width={bw} height={bh} rx={10} className="fill-card stroke-border" strokeWidth={3} />
      {item.label && <text x={x + 12} y={y + 24} className="fill-muted-foreground" fontSize={15}>{item.label}</text>}
    </g>
  )
}

export function Label({ item }: { item: SlowSchemeItem }) {
  const [x, y] = item.at ?? [0, 0]
  return <text x={x} y={y} className="fill-foreground" fontSize={typeof item.size === 'number' ? item.size : 15}>{item.text}</text>
}

/** A valve, pump, relay, gauge or value: its symbol, its name and its state. */
export function Live({ item, tone, text, label, chosen }: { item: SlowSchemeItem; tone: SchemeTone; text: string; label: string; chosen: boolean }) {
  const [x, y] = item.at ?? [0, 0]
  const fill = FILL[tone]
  const stroke = STROKE[tone]
  const dash = DASHED.includes(tone) ? '5 4' : undefined
  const boxed = item.type === 'gauge' || item.type === 'value'
  // Name and state beside a vertical symbol, under a horizontal one.
  const side = !boxed && (item.rotate === 90 || item.rotate === 270)
  const tx = side ? x + 34 : x
  const ty = side ? y - 4 : y + 44
  const anchor = side ? 'start' : 'middle'
  return (
    <g>
      <circle className={cn('halo fill-primary/10 stroke-primary', chosen ? 'opacity-100' : 'opacity-0')}
              cx={x} cy={y} r={boxed ? 0 : 32} strokeWidth={2} />
      {item.type === 'valve' && (
        <g transform={`translate(${x} ${y}) rotate(${item.rotate ?? 0})`}>
          <path d="M -22 -14 L 22 14 L 22 -14 L -22 14 Z" className={cn(fill, stroke)} strokeWidth={3}
                strokeLinejoin="round" strokeDasharray={dash} />
        </g>
      )}
      {item.type === 'pump' && (
        <g>
          <circle cx={x} cy={y} r={22} className={cn(fill, stroke)} strokeWidth={3} strokeDasharray={dash} />
          <path d={`M ${x - 9} ${y - 12} L ${x + 13} ${y} L ${x - 9} ${y + 12} Z`} className="fill-background/90" />
        </g>
      )}
      {item.type === 'relay' && (
        <g>
          <rect x={x - 22} y={y - 14} width={44} height={28} rx={5} className={cn(fill, stroke)} strokeWidth={3} strokeDasharray={dash} />
          <path d={`M ${x - 12} ${y + 5} L ${x + 2} ${y + 5} L ${x + 12} ${tone === 'on' ? y + 5 : y - 6}`}
                className="fill-none stroke-background" strokeWidth={3} strokeLinecap="round" />
        </g>
      )}
      {boxed && (
        <g>
          <rect x={x - 70} y={y - 24} width={140} height={48} rx={8}
                className={cn('fill-card', tone === 'error' || tone === 'missing' || tone === 'moving' ? stroke : 'stroke-border')}
                strokeWidth={tone === 'error' || tone === 'missing' ? 2.5 : 1.5} strokeDasharray={dash} />
          <text x={x} y={y - 6} textAnchor="middle" className="fill-muted-foreground" fontSize={13}>{label}</text>
          <text x={x} y={y + 15} textAnchor="middle" fontSize={text.length > 12 ? 12 : 16}
                className={cn('font-mono', tone === 'error' || tone === 'missing' ? 'fill-destructive' : 'fill-foreground')}>
            {text}
          </text>
        </g>
      )}
      {!boxed && (
        <g>
          <text x={tx} y={ty} textAnchor={anchor} className="fill-foreground" fontSize={15}>{label}</text>
          <text x={tx} y={ty + 18} textAnchor={anchor} fontSize={13}
                className={cn('font-mono', tone === 'error' || tone === 'missing' ? 'fill-destructive' :
                              tone === 'moving' ? 'fill-warning' : 'fill-muted-foreground')}>
            {text}
          </text>
        </g>
      )}
    </g>
  )
}
