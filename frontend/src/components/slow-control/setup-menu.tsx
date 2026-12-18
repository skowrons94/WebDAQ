'use client'

import { useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useToast } from '@/components/ui/use-toast'
import { getSlowSetup, loadSlowSetup } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'

/** A setup file: the devices of one laboratory, loaded into this experiment or saved from it. */
export function SetupMenu({ onLoaded }: { onLoaded: () => void }) {
  const { toast } = useToast()
  const input = useRef<HTMLInputElement>(null)
  const [simulated, setSimulated] = useState(false)

  const pick = (sim: boolean) => {
    setSimulated(sim)
    input.current?.click()
  }

  const load = async (file: File | undefined) => {
    if (!file) return
    let setup: unknown
    try {
      setup = JSON.parse(await file.text())
    } catch {
      toast({ title: 'Not loaded', description: `${file.name} is not JSON.`, variant: 'destructive' })
      return
    }
    try {
      const res = await loadSlowSetup(setup, simulated)
      const parts = [res.added.length ? `Added ${res.added.join(', ')}` : '',
                     res.updated.length ? `Updated ${res.updated.join(', ')}` : ''].filter(Boolean)
      toast({ title: simulated ? 'Setup loaded, simulated' : 'Setup loaded', description: parts.join('. ') || undefined })
      onLoaded()
    } catch (error) {
      toast({ title: 'Not loaded', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }

  const save = async () => {
    try {
      const setup = await getSlowSetup()
      const url = URL.createObjectURL(new Blob([JSON.stringify(setup, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = 'slow_control_setup.json'
      link.click()
      URL.revokeObjectURL(url)
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant="outline">Setup<ChevronDown className="ml-1 h-4 w-4" /></Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => pick(false)}>Load…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => pick(true)}>Load simulated…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => void save()}>Save</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <input ref={input} type="file" accept=".json,application/json" className="hidden" aria-label="Setup file"
             onChange={(e) => { void load(e.target.files?.[0]); e.target.value = '' }} />
    </>
  )
}
