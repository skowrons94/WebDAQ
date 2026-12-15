'use client'

import { useEffect, useState } from 'react'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { InfoTooltip } from '@/components/ui/info-tooltip'
import { useToast } from '@/components/ui/use-toast'
import { getConversionSettings, saveConversionSettings, type ConversionSettings } from '@/lib/api'
import { cn } from '@/lib/utils'

const UNITS: [string, string][] = [
  ['ps', 'ps'], ['ns', 'ns'], ['us', 'µs'], ['ms', 'ms'], ['s', 's'], ['raw', 'Original (not converted)'],
]

/** The conversion settings the server keeps for everyone (where ROOT files go,
 *  the timestamp unit). null until read. */
export function useConversionSettings() {
  const [settings, setSettings] = useState<ConversionSettings | null>(null)
  useEffect(() => {
    let alive = true
    getConversionSettings().then((s) => { if (alive) setSettings(s) }).catch(() => {})
    return () => { alive = false }
  }, [])
  return [settings, setSettings] as const
}

/**
 * The ROOT folder and the timestamp unit, saved on change: the run page and
 * the Analysis page convert with the same choice.
 */
export function ConversionSettingsFields({ settings, onChange, disabled, showUnit = true, className }: {
  settings: ConversionSettings | null
  onChange: (s: ConversionSettings) => void
  disabled?: boolean
  showUnit?: boolean
  className?: string
}) {
  const { toast } = useToast()
  const [folder, setFolder] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => { if (settings) setFolder(settings.root_dir) }, [settings])

  const save = async (changes: Partial<ConversionSettings>) => {
    setSaving(true)
    try {
      onChange(await saveConversionSettings(changes))
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({ title: 'Not saved', description: message, variant: 'destructive' })
      if (settings) setFolder(settings.root_dir)
    } finally {
      setSaving(false)
    }
  }
  const commitFolder = () => {
    if (settings && folder.trim() !== settings.root_dir) void save({ root_dir: folder.trim() })
  }
  const off = disabled || saving || !settings

  return (
    <div className={cn('flex flex-wrap items-end gap-4', className)}>
      <div className="min-w-0 flex-1 space-y-1.5 basis-64">
        <Label htmlFor="root-folder" className="flex items-center gap-1.5 text-xs">
          ROOT folder
          <InfoTooltip text="A folder on the DAQ PC. Empty: in each run's folder, next to the data." />
        </Label>
        <Input id="root-folder" className="h-9 font-mono text-xs" placeholder="Next to the data"
               value={folder} disabled={off} spellCheck={false}
               onChange={(e) => setFolder(e.target.value)}
               onBlur={commitFolder}
               onKeyDown={(e) => {
                 if (e.key === 'Enter') commitFolder()
                 if (e.key === 'Escape' && settings) setFolder(settings.root_dir)
               }} />
      </div>
      {showUnit && (
        <div className="space-y-1.5">
          <Label className="flex items-center gap-1.5 text-xs">
            Timestamps
            <InfoTooltip text="Original: the board's counter, as recorded." />
          </Label>
          <Select value={settings?.ts_unit ?? 'ps'} disabled={off}
                  onValueChange={(v) => { void save({ ts_unit: v }) }}>
            <SelectTrigger className="h-9 w-52" aria-label="Timestamp unit"><SelectValue /></SelectTrigger>
            <SelectContent>
              {UNITS.map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
      )}
    </div>
  )
}
