'use client'

import { useEffect, useRef, useState } from 'react'
import { Upload } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { getElogImport, getElogSettings, startElogImport, type ElogImportState } from '@/lib/api'
import { notifyLogbookChanged, serverMessage } from '@/lib/logbook'

/**
 * Brings an ELOG logbook into this one: its folder as a .zip (the .log files
 * and attachments), .log files alone, or the ELOG server of Settings → ELOG.
 * Administrators only; an import can be repeated, entries already here are
 * skipped.
 */
export function ElogImport() {
  const { toast } = useToast()
  const { role } = useAccount()
  const input = useRef<HTMLInputElement>(null)
  const [state, setState] = useState<ElogImportState | null>(null)
  const [server, setServer] = useState(false)
  const [sending, setSending] = useState(false)
  const running = state?.state === 'running'

  useEffect(() => {
    getElogImport().then(setState).catch(() => {})
    getElogSettings().then((s) => setServer(!!s.url && s.available !== false)).catch(() => {})
  }, [])

  // While it runs: follow it, and tell the logbook to re-read when it ends.
  useEffect(() => {
    if (!running) return
    const id = setInterval(() => {
      getElogImport().then((next) => {
        setState(next)
        if (next.state === 'done') {
          notifyLogbookChanged()
          toast({ title: 'ELOG imported', description: next.message })
        } else if (next.state === 'failed') {
          toast({ title: 'ELOG not imported', description: next.message, variant: 'destructive' })
        }
      }).catch(() => {})
    }, 1000)
    return () => clearInterval(id)
  }, [running, toast])

  if (role !== 'admin') return null

  const start = async (what: File[] | 'server') => {
    setSending(true)
    // A new attempt replaces what the last one said.
    setState(null)
    try {
      setState(await startElogImport(what))
    } catch (error) {
      const message = serverMessage(error, 'The server did not take it.')
      setState({ state: 'failed', message })
      toast({ title: 'ELOG not imported', description: message, variant: 'destructive' })
    } finally {
      setSending(false)
      if (input.current) input.current.value = ''
    }
  }

  const percent = state?.total ? Math.round(100 * (state.done ?? 0) / state.total) : 0
  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        <div>
          <h3 className="text-sm font-semibold">Import from ELOG</h3>
          <p className="text-sm text-muted-foreground">
            The logbook folder as a .zip, or its .log files. Entries already here are skipped.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <input ref={input} type="file" accept=".zip,.log" multiple className="hidden"
                 onChange={(e) => { const files = Array.from(e.target.files ?? []); if (files.length) void start(files) }} />
          <Button size="sm" variant="outline" disabled={running || sending} onClick={() => input.current?.click()}>
            <Upload className="mr-1.5 h-4 w-4" />
            {sending ? 'Sending…' : 'Choose files'}
          </Button>
          {server && (
            <Button size="sm" variant="outline" disabled={running || sending} onClick={() => void start('server')}>
              From the ELOG server
            </Button>
          )}
        </div>
        {running && (
          <div className="space-y-1">
            <Progress value={percent} />
            <p className="text-xs text-muted-foreground">
              {state?.message} {state?.total ? `${state.done ?? 0} of ${state.total}` : ''}
            </p>
          </div>
        )}
        {state && (state.state === 'done' || state.state === 'failed') && (
          <div className="text-sm">
            <p className={state.state === 'failed' ? 'text-destructive' : undefined}>{state.message}</p>
            {!!state.warnings?.length && (
              <details className="mt-1 text-xs text-muted-foreground">
                <summary className="cursor-pointer">{state.warnings.length} note{state.warnings.length === 1 ? '' : 's'}</summary>
                <ul className="mt-1 list-disc space-y-0.5 pl-5">
                  {state.warnings.map((w) => <li key={w}>{w}</li>)}
                </ul>
              </details>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
