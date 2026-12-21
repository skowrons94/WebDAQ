'use client'

import { useRef, useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { useToast } from '@/components/ui/use-toast'
import {
  getSlowSetup, getStoredSetups, loadSlowSetup, loadStoredSetup, saveStoredSetup, type StoredSetup,
} from '@/lib/api'
import { serverMessage } from '@/lib/logbook'

/** A setup file: the devices of one laboratory, loaded into this experiment or saved from it.
 *  The files on the DAQ computer come first; one from the browser's computer is the fallback. */
export function SetupMenu({ onLoaded }: { onLoaded: () => void }) {
  const { toast } = useToast()
  const input = useRef<HTMLInputElement>(null)
  const [simulated, setSimulated] = useState(false)
  const [stored, setStored] = useState<StoredSetup[] | null>(null)
  const [naming, setNaming] = useState<string | null>(null)

  const refresh = (open: boolean) => {
    if (open) getStoredSetups().then(setStored).catch(() => setStored([]))
  }

  const loaded = (res: { added: string[]; updated: string[] }) => {
    const parts = [res.added.length ? `Added ${res.added.join(', ')}` : '',
                   res.updated.length ? `Updated ${res.updated.join(', ')}` : ''].filter(Boolean)
    toast({ title: simulated ? 'Setup loaded, simulated' : 'Setup loaded', description: parts.join('. ') || undefined })
    onLoaded()
  }
  const refused = (title: string, error: unknown) =>
    toast({ title, description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })

  const loadStored = (name: string) => {
    loadStoredSetup(name, simulated).then(loaded).catch((e) => refused('Not loaded', e))
  }

  const loadFile = async (file: File | undefined) => {
    if (!file) return
    let setup: unknown
    try {
      setup = JSON.parse(await file.text())
    } catch {
      toast({ title: 'Not loaded', description: `${file.name} is not JSON.`, variant: 'destructive' })
      return
    }
    loadSlowSetup(setup, simulated).then(loaded).catch((e) => refused('Not loaded', e))
  }

  const saveHere = async () => {
    if (!naming?.trim()) return
    try {
      const { name } = await saveStoredSetup(naming.trim())
      toast({ title: `Saved as ${name}` })
      setNaming(null)
    } catch (error) {
      refused('Not saved', error)
    }
  }

  const download = async () => {
    try {
      const setup = await getSlowSetup()
      const url = URL.createObjectURL(new Blob([JSON.stringify(setup, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = 'slow_control_setup.json'
      link.click()
      URL.revokeObjectURL(url)
    } catch (error) {
      refused('Not saved', error)
    }
  }

  return (
    <>
      <DropdownMenu onOpenChange={refresh}>
        <DropdownMenuTrigger asChild>
          <Button size="sm" variant="outline">Setup<ChevronDown className="ml-1 h-4 w-4" /></Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-56">
          <DropdownMenuLabel>Load</DropdownMenuLabel>
          {stored === null && <DropdownMenuItem disabled>Loading…</DropdownMenuItem>}
          {stored?.map((s) => (
            <DropdownMenuItem key={s.name} onSelect={() => loadStored(s.name)}>{s.name}</DropdownMenuItem>
          ))}
          <DropdownMenuItem onSelect={() => input.current?.click()}>From this computer…</DropdownMenuItem>
          <DropdownMenuCheckboxItem checked={simulated} onCheckedChange={(v) => setSimulated(!!v)}
                                    onSelect={(e) => e.preventDefault()}>
            Simulated
          </DropdownMenuCheckboxItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => setNaming('')}>Save on the DAQ computer…</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => void download()}>Download</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <input ref={input} type="file" accept=".json,application/json" className="hidden" aria-label="Setup file"
             onChange={(e) => { void loadFile(e.target.files?.[0]); e.target.value = '' }} />
      <Dialog open={naming !== null} onOpenChange={(open) => { if (!open) setNaming(null) }}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader><DialogTitle>Save setup</DialogTitle></DialogHeader>
          <form onSubmit={(e) => { e.preventDefault(); void saveHere() }}>
            <Input autoFocus placeholder="Name" aria-label="Name" value={naming ?? ''}
                   onChange={(e) => setNaming(e.target.value)} />
            <DialogFooter className="mt-4">
              <Button type="submit" disabled={!naming?.trim()}>Save</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  )
}
