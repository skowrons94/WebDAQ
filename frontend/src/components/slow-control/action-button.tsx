'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { useToast } from '@/components/ui/use-toast'
import { slowDeviceAction, type SlowAction, type SlowDevice } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'

/**
 * One command of a device. Every command asks first: a plain confirmation,
 * or, for a dangerous one (stopping a turbo, venting), the device's label
 * typed in. The server's refusal is shown as it said it.
 */
export function ActionButton({ device, action, onDone }: {
  device: SlowDevice
  action: SlowAction
  onDone: () => void
}) {
  const { toast } = useToast()
  const [open, setOpen] = useState(false)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [params, setParams] = useState<Record<string, number>>(() =>
    Object.fromEntries((action.params ?? []).map((p) => [p.id, p.min ?? 0])))

  const danger = !!action.danger
  const ready = !danger || typed.trim() === device.label.trim()

  const run = async () => {
    setBusy(true)
    try {
      const res = await slowDeviceAction(device.id, action.id, action.params?.length ? params : undefined)
      toast({ title: `${action.label}: ${device.label}`, description: res?.message || undefined })
      setOpen(false)
      onDone()
    } catch (error) {
      toast({ title: `${action.label} refused`, description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Button size="sm" variant={danger ? 'destructiveOutline' : 'outline'} className="h-8"
              onClick={() => { setTyped(''); setOpen(true) }} disabled={device.state === 'off'}>
        {action.label}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{action.label}: {device.label}?</DialogTitle>
            <DialogDescription>
              {danger ? `Type ${device.label} to confirm.` : 'Sent to the device at once.'}
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-3">
            {(action.params ?? []).map((p) => (
              <div key={p.id} className="grid gap-1.5">
                <Label htmlFor={`p-${p.id}`}>{p.label}{p.unit ? ` (${p.unit})` : ''}</Label>
                <NumericInput id={`p-${p.id}`} min={p.min} max={p.max} value={params[p.id] ?? 0}
                              onValueChange={(v) => setParams((x) => ({ ...x, [p.id]: v }))} />
              </div>
            ))}
            {danger && (
              <Input aria-label="Device label" value={typed} onChange={(e) => setTyped(e.target.value)}
                     placeholder={device.label} autoComplete="off" />
            )}
          </div>
          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button variant={danger ? 'destructive' : 'default'} disabled={!ready || busy} onClick={() => void run()}>
              {busy ? 'Sending…' : action.label}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
