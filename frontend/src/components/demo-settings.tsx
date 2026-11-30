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
          <FlaskConical className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <div className="min-w-0 flex-1 space-y-1">
            <Label htmlFor="demo-mode" className="text-sm font-semibold">Demo mode for this experiment</Label>
            <p className="text-sm text-muted-foreground">
              Try the whole program without hardware. A simulated board can be added like a real one:
              runs start and stop, spectra fill with peaks on a background, and a simulated beam
              current is measured. Every page says so while it is on, and every run taken this way
              is marked as simulated for good.
            </p>
          </div>
          <Switch id="demo-mode" checked={demo.enabled} disabled={busy || !demo.known || !isExperimentAdmin || running}
            onCheckedChange={change} />
        </div>
        {!isExperimentAdmin && (
          <p className="text-xs text-muted-foreground">Only an administrator of this experiment can switch it.</p>
        )}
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
        <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
          <li>Real and simulated boards never take data together: demo mode is for an experiment directory of its own.</li>
          <li>Switching it off deletes nothing. The simulated board stays in the list until you remove it, and no run starts with it.</li>
          <li>Simulated values are not sent to the monitoring server.</li>
          <li>From a terminal: <code>standalone.py serve &lt;directory&gt; --demo</code> starts a directory in demo mode.</li>
        </ul>
      </CardContent>
    </Card>
  )
}
