'use client'

// What the run page says about the boards' drivers before and during a run:
// that boards of different drivers share no clock (their time stamps cannot
// be compared), and why Start would be refused as far as the drivers go (a
// board whose driver is missing, drivers that cannot run together).
import { useEffect, useState } from 'react'
import Link from 'next/link'
import { getDaqBoards } from '@/lib/api'
import { useRunStatus } from '@/hooks/use-run-status'

export function DriverNotices() {
  const [notice, setNotice] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  // Asked again when a run starts or stops: boards are added and removed between runs.
  const isRunning = useRunStatus((st) => st.isRunning)

  useEffect(() => {
    let cancelled = false
    getDaqBoards()
      .then((res) => {
        if (cancelled) return
        setNotice(res.mixed_drivers_notice ?? null)
        setProblem(res.problem ?? null)
      })
      .catch(() => { /* an older server, or it is away: nothing to say */ })
    return () => { cancelled = true }
  }, [isRunning])

  if (!notice && !problem) return null
  return (
    <div className="grid gap-2">
      {problem && (
        <p className="rounded-md border border-destructive/50 bg-destructive/5 px-3 py-2 text-sm" role="alert">
          <span className="font-medium">A run cannot start.</span> {problem}{' '}
          <Link href="/board" className="underline underline-offset-2">Boards</Link>
        </p>
      )}
      {notice && (
        <p className="rounded-md border border-warning/50 bg-warning/5 px-3 py-2 text-sm" role="note">
          <span className="font-medium">Boards are not time-synchronised.</span> {notice}
        </p>
      )}
    </div>
  )
}
