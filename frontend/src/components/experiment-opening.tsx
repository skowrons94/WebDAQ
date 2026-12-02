'use client'

import { useState } from 'react'
import { Loader2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/use-toast'
import { getCurrentExperiment, openExperiment } from '@/lib/api'
import { experimentLabel, waitForExperiment, type Experiment } from '@/lib/experiments'

export function useExperimentOpening() {
  const { toast } = useToast()
  const [opening, setOpening] = useState<Experiment | null>(null)
  const [late, setLate] = useState(false)

  async function startOpening(experiment: Experiment) {
    try {
      await openExperiment(experiment.id)
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({ title: 'Experiment not opened', description: message || 'The server refused it.', variant: 'destructive' })
      return false
    }

    setLate(false)
    setOpening(experiment)
    if (await waitForExperiment(getCurrentExperiment, experiment.id)) {
      window.location.assign('/dashboard')
    } else {
      setLate(true)
    }
    return true
  }

  return { startOpening, opening, late, dismiss: () => setOpening(null) }
}

export function ExperimentOpeningStatus({ opening, late, dismiss }: {
  opening: Experiment | null
  late: boolean
  dismiss: () => void
}) {
  return (
    <Dialog open={opening !== null} onOpenChange={(open) => { if (!open && late) dismiss() }}>
      <DialogContent onInteractOutside={(event) => event.preventDefault()}
                     onEscapeKeyDown={(event) => { if (!late) event.preventDefault() }}>
        <DialogHeader>
          <DialogTitle>{late ? 'The DAQ server is not back' : `Opening ${opening ? experimentLabel(opening) : ''}…`}</DialogTitle>
          <DialogDescription>
            {late
              ? 'No answer for two minutes. See server.log in the experiment folder on the DAQ computer.'
              : 'The DAQ server is restarting. This page reloads when it is back.'}
          </DialogDescription>
        </DialogHeader>
        {late ? (
          <div className="flex justify-end">
            <Button variant="outline" onClick={() => window.location.reload()}>Reload page</Button>
          </div>
        ) : (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> Waiting for the server…
          </p>
        )}
      </DialogContent>
    </Dialog>
  )
}
