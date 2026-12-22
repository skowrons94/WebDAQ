'use client'

import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { watchedText } from '@/lib/slow-control'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Switch } from '@/components/ui/switch'
import { useToast } from '@/components/ui/use-toast'
import { getSlowDeviceRules, removeSlowDevice, updateSlowDevice, type SlowDevice, type SlowDeviceSettings } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'

type ReadingDraft = { label: string; graphite: boolean; stats: boolean }

/** A device's name, polling and where each reading goes. Administrators only. */
export function DeviceSettings({ device, open, onOpenChange, onChanged, onChannels }: {
  device: SlowDevice
  open: boolean
  onOpenChange: (open: boolean) => void
  onChanged: () => void
  /** A chassis: open its channel editor (this dialog closes). */
  onChannels?: () => void
}) {
  const { toast } = useToast()
  const [label, setLabel] = useState(device.label)
  const [enabled, setEnabled] = useState(device.enabled)
  const [pollS, setPollS] = useState(device.poll_s || 2)
  const [readings, setReadings] = useState<Record<string, ReadingDraft>>({})
  const [saving, setSaving] = useState(false)

  // Start from the device as it is each time the dialog opens.
  useEffect(() => {
    if (!open) return
    setLabel(device.label)
    setEnabled(device.enabled)
    setPollS(device.poll_s || 2)
    setReadings(Object.fromEntries(device.readings.map((r) => [r.id, { label: r.label, graphite: !!r.graphite, stats: !!r.stats }])))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, device.id])

  const save = async () => {
    setSaving(true)
    try {
      const body: SlowDeviceSettings = { label: label.trim(), enabled, poll_s: pollS, readings }
      await updateSlowDevice(device.id, body)
      toast({ title: `${label.trim()} saved` })
      onOpenChange(false)
      onChanged()
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  // Set when alert rules watch the device: the server names them, and the
  // removal is asked again.
  const [watched, setWatched] = useState<string | null>(null)
  const remove = async (force = false) => {
    try {
      // Asked first, so the expected answer is not a refused request.
      if (!force) {
        const rules = await getSlowDeviceRules(device.id).catch(() => [] as string[])
        if (rules.length) {
          setWatched(watchedText(rules))
          return
        }
      }
      await removeSlowDevice(device.id, force)
      toast({ title: `${device.label} removed` })
      onOpenChange(false)
      onChanged()
    } catch (error) {
      const code = (error as { response?: { data?: { code?: string } } })?.response?.data?.code
      if (code === 'used_by_rules' && !force) {
        setWatched(serverMessage(error, 'Alert rules watch it.'))
        return
      }
      toast({ title: 'Not removed', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }

  const setReading = (id: string, change: Partial<ReadingDraft>) =>
    setReadings((all) => ({ ...all, [id]: { ...all[id], ...change } }))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{device.label}</DialogTitle>
          <DialogDescription>{device.driver_label || device.driver} on {device.port}</DialogDescription>
        </DialogHeader>
        {device.driver === 'ni_cdaq' && (
          <Button variant="outline" size="sm" className="justify-self-start" onClick={() => { onOpenChange(false); onChannels?.() }}>Channels…</Button>
        )}
        <div className="grid gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="sc-label">Name</Label>
            <Input id="sc-label" value={label} maxLength={60} onChange={(e) => setLabel(e.target.value)} />
          </div>
          <div className="flex flex-wrap items-end gap-4">
            <div className="grid gap-1.5">
              <Label htmlFor="sc-poll">Read every (s)</Label>
              <NumericInput id="sc-poll" className="w-24" min={1} max={3600} step={1} value={pollS} onValueChange={setPollS} />
            </div>
            <label className="flex items-center gap-2 pb-2 text-sm">
              <Switch checked={enabled} onCheckedChange={setEnabled} />
              Read this device
            </label>
          </div>
          {device.readings.length > 0 && (
            <div className="grid gap-2">
              <p className="text-sm font-medium">Readings</p>
              {device.readings.map((r) => {
                const d = readings[r.id] ?? { label: r.label, graphite: !!r.graphite, stats: !!r.stats }
                return (
                  <div key={r.id} className="grid gap-2 rounded-md border p-2 sm:grid-cols-[1fr_auto_auto] sm:items-center">
                    <Input aria-label={`Name of ${r.label}`} value={d.label} maxLength={60}
                           onChange={(e) => setReading(r.id, { label: e.target.value })} />
                    <label className="flex items-center gap-2 text-sm">
                      <Switch checked={d.graphite} onCheckedChange={(on) => setReading(r.id, { graphite: on })} />
                      Graphite
                    </label>
                    <label className="flex items-center gap-2 text-sm">
                      <Switch checked={d.stats} onCheckedChange={(on) => setReading(r.id, { stats: on })} />
                      stats.csv
                    </label>
                  </div>
                )
              })}
            </div>
          )}
        </div>
        <DialogFooter className="gap-2 sm:justify-between">
          <ConfirmAction
            trigger={<Button variant="destructiveOutline">Remove</Button>}
            title={`Remove ${device.label}?`}
            description={<p>It is no longer read. The device itself is not changed.</p>}
            confirmLabel={`Remove ${device.label}`}
            onConfirm={() => remove()}
          />
          {watched && (
            <ConfirmAction
              open onOpenChange={(open) => { if (!open) setWatched(null) }}
              title={`Remove ${device.label}?`}
              description={<p>{watched} The rule will have nothing to watch.</p>}
              confirmLabel="Remove anyway"
              onConfirm={() => { setWatched(null); return remove(true) }}
            />
          )}
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button onClick={() => void save()} disabled={saving || !label.trim()}>{saving ? 'Saving…' : 'Save'}</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
