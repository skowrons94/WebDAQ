'use client'

import { useEffect, useState } from 'react'
import { getSlowHistory } from '@/lib/api'
import { sparkPoints } from '@/lib/slow-control'

/** The last hour of one reading, as a line; re-read every 20 s. */
export function Sparkline({ device, reading, log, className }: {
  device: string
  reading: string
  log: boolean
  className?: string
}) {
  const [values, setValues] = useState<number[]>([])
  useEffect(() => {
    let alive = true
    const load = () => getSlowHistory(device, reading, 60)
      .then((h) => { if (alive) setValues((Array.isArray(h) ? h : []).map((p) => Number(p.v)).filter(Number.isFinite)) })
      .catch(() => {})
    void load()
    const id = setInterval(load, 20000)
    return () => { alive = false; clearInterval(id) }
  }, [device, reading])

  const points = sparkPoints(values, 80, 20, log)
  if (!points) return <span className={className} aria-hidden="true" />
  return (
    <svg viewBox="0 0 80 20" className={className} aria-hidden="true" preserveAspectRatio="none">
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.2" vectorEffect="non-scaling-stroke" />
    </svg>
  )
}
