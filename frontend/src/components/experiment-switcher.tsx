'use client'

import { useRef, useState } from 'react'
import Link from 'next/link'
import { useQuery } from '@tanstack/react-query'
import { Check, ChevronsUpDown, FlaskConical, Plus } from 'lucide-react'

import { ExperimentOpeningStatus, useExperimentOpening } from '@/components/experiment-opening'
import { ConfirmAction } from '@/components/ui/confirm-action'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useRunStatus } from '@/hooks/use-run-status'
import { listExperiments } from '@/lib/api'
import { cannotOpen, experimentLabel, visibleExperiments, type Experiment } from '@/lib/experiments'

export function ExperimentSwitcher({ name }: { name: string }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [selected, setSelected] = useState<Experiment | null>(null)
  const [requesting, setRequesting] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const runGoing = useRunStatus((state) => state.isRunning)
  const opening = useExperimentOpening()
  const { data, isPending, isError } = useQuery({
    queryKey: ['experiment-switcher'],
    queryFn: listExperiments,
    enabled: menuOpen,
  })

  async function confirmSwitch(experiment: Experiment) {
    setRequesting(true)
    try {
      await opening.startOpening(experiment)
    } finally {
      setRequesting(false)
    }
  }

  return (
    <div className="min-w-0 max-w-[40vw] shrink border-l pl-1 sm:pl-2 lg:max-w-[22rem]">
      <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
        <DropdownMenuTrigger ref={trigger} type="button"
          disabled={requesting || opening.opening !== null}
          aria-label={`Switch experiment, current: ${name}`}
          className="flex min-h-9 w-full items-center gap-1.5 rounded-md px-1 text-base font-semibold hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:min-h-11 sm:px-2">
          <span className="truncate">{name}</span>
          <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-64 max-w-[calc(100vw-1rem)]">
          <DropdownMenuLabel className="text-xs text-muted-foreground">Experiments</DropdownMenuLabel>
          {isPending && <p role="status" className="px-2 py-2 text-sm text-muted-foreground">Loading experiments…</p>}
          {isError && <p role="status" className="px-2 py-2 text-sm text-muted-foreground">Could not load experiments.</p>}
          <div className="max-h-64 overflow-y-auto">
            {data && visibleExperiments(data.experiments, false).map((experiment) => {
              const reason = cannotOpen(experiment, data.switching, runGoing)
              return (
                <DropdownMenuItem key={experiment.id} disabled={reason !== null}
                  className="gap-2 data-[disabled]:opacity-70"
                  aria-current={experiment.current ? 'true' : undefined}
                  onSelect={() => setSelected(experiment)}>
                  <span className="grid h-7 w-7 shrink-0 place-items-center rounded-sm border">
                    <FlaskConical className="h-4 w-4" aria-hidden="true" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{experimentLabel(experiment)}</span>
                    {experiment.current
                      ? <span className="block text-xs text-muted-foreground">Current experiment</span>
                      : reason && <span className="block text-xs text-muted-foreground">{reason}</span>}
                  </span>
                  {experiment.current && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
                </DropdownMenuItem>
              )
            })}
          </div>
          <DropdownMenuSeparator />
          <DropdownMenuItem asChild className="gap-2">
            <Link href="/settings?view=experiments#new-experiment">
              <span className="grid h-7 w-7 shrink-0 place-items-center rounded-sm border">
                <Plus className="h-4 w-4" aria-hidden="true" />
              </span>
              Add experiment
            </Link>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmAction
        open={selected !== null}
        onOpenChange={(open) => {
          if (!open) {
            setSelected(null)
            requestAnimationFrame(() => trigger.current?.focus())
          }
        }}
        variant="default"
        title={selected ? `Open ${experimentLabel(selected)}?` : 'Open experiment?'}
        description="The DAQ server restarts in the selected experiment. Pages briefly stop updating for everyone."
        confirmLabel="Restart and open"
        onConfirm={() => { if (selected) return confirmSwitch(selected) }}
      />
      <ExperimentOpeningStatus {...opening} />
    </div>
  )
}
