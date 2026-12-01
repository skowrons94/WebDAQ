'use client'

import { useState } from 'react'
import Link from 'next/link'
import { FlaskConical } from 'lucide-react'

import { Card, CardContent } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import { useRunStatus } from '@/hooks/use-run-status'
import useDemoStore, { useDemo } from '@/store/demo-store'
import { setDemo } from '@/lib/api'
import { serverSaid } from '@/lib/setup-guide'

/**
 * Settings → Demo mode: trying the program without hardware, in this
 * experiment only (server/app/services/demo.py).
 */
export function DemoSettings() {
  const { toast } = useToast()
  const demo = useDemo()
  const store = useDemoStore((s) => s.set)
  const { isExperimentAdmin } = useAccount()
  const running = useRunStatus((st) => st.isRunning)
  const [busy, setBusy] = useState(false)

  async function change(on: boolean) {
    try {
      setBusy(true)
      store(await setDemo(on))
      toast({
        title: on ? 'Demo mode is on' : 'Demo mode is off',
        description: on
          ? 'Add a simulated board on the Boards page, then start a run.'
          : 'Nothing was deleted. Runs taken in demo mode stay marked as simulated.',
      })
    } catch (error) {
      toast({ title: 'Not changed', description: serverSaid(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  const state = demo.state

  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        <div className="flex items-start gap-3">
          <FlaskConical className={`mt-0.5 h-5 w-5 shrink-0 ${demo.enabled ? 'text-warning' : 'text-muted-foreground'}`} aria-hidden="true" />
          <div className="min-w-0 flex-1 space-y-1">
            <Label htmlFor="demo-mode" className="text-sm font-semibold">
              {demo.enabled ? 'On: this experiment takes simulated data' : 'Off: real hardware only'}
            </Label>
            <p className="text-sm text-muted-foreground">
              A simulated board and beam current, without hardware. Every page says so while it is
              on, and runs taken are marked as simulated for good. Switching it off deletes nothing.
            </p>
          </div>
          <Switch id="demo-mode" aria-label="Demo mode" checked={demo.enabled}
            disabled={busy || !demo.known || !isExperimentAdmin || running} onCheckedChange={change} />
        </div>
        {running && <p className="text-xs text-muted-foreground">Stop the run to switch it.</p>}
        {state?.test_mode && (
          <p className="rounded-md border bg-muted/30 p-3 text-sm">
            This server was started in test mode: every board is simulated, whatever this switch says.
          </p>
        )}
        {state?.problem && (
          <p role="alert" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
            {state.problem}{' '}
            <Link href="/board" className="font-medium underline underline-offset-2">Open the Boards page</Link>
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          Real and simulated boards never take data together. Simulated values are not sent to the monitoring server.
        </p>
      </CardContent>
    </Card>
  )
}
