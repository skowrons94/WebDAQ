'use client'

// The settings card of a current module the page has no card of its own for:
// a laboratory's plug-in. Everything shown comes from the schema the module
// declares (server/app/hardware/current/base.py), so a new instrument needs
// no change here.
import { useEffect, useState } from 'react'
import { useRunStatus } from '@/hooks/use-run-status'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import {
  getCurrentPluginSettings, updateCurrentPluginSettings,
  type CurrentModuleField, type CurrentModuleInfo,
} from '@/lib/api'
import { moduleFieldLabel, moduleFormPayload, moduleFormProblem, moduleFormValues } from '@/lib/current-modules'

export function CurrentPluginSettings({ module, onSaved }: { module: CurrentModuleInfo; onSaved?: () => void }) {
  const { toast } = useToast()
  const isRunning = useRunStatus((st) => st.isRunning)
  const [schema, setSchema] = useState<CurrentModuleField[]>(module.schema)
  const [values, setValues] = useState<Record<string, string | boolean>>(() => moduleFormValues(module.schema, undefined))
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let cancelled = false
    setLoaded(false)
    getCurrentPluginSettings(module.key)
      .then((res) => {
        if (cancelled) return
        setSchema(res.schema)
        setValues(moduleFormValues(res.schema, res.settings))
        setLoaded(true)
      })
      .catch((error: any) => {
        if (cancelled) return
        toast({
          title: 'Error',
          description: error.response?.data?.error || `Could not read the settings of ${module.label}`,
          variant: 'destructive',
        })
      })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [module.key])

  const set = (key: string, value: string | boolean) => setValues((old) => ({ ...old, [key]: value }))
  const problem = moduleFormProblem(schema, values)

  const save = async () => {
    if (problem) return
    try {
      setSaving(true)
      const res = await updateCurrentPluginSettings(module.key, moduleFormPayload(schema, values))
      setValues(moduleFormValues(schema, res.settings))
      // Saved, but the instrument did not take them: said, not hidden behind "Success".
      if (res.warning) toast({ title: 'Saved', description: res.warning, variant: 'destructive' })
      else toast({ title: 'Success', description: `${module.label} settings updated` })
      onSaved?.()
    } catch (error: any) {
      toast({
        title: 'Error',
        description: error.response?.data?.error || `Failed to save ${module.label} settings`,
        variant: 'destructive',
      })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{module.label} configuration</CardTitle>
        <CardDescription>
          {module.description && module.description !== module.label ? `${module.description}. ` : ''}
          A module added to this installation, from <span className="break-all font-mono text-xs">{module.source}</span>.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {schema.length === 0 && (
          <p className="text-sm text-muted-foreground">This module has no settings.</p>
        )}
        {schema.map((field) => {
          const id = `plugin-${module.key}-${field.key}`
          const value = values[field.key]
          return (
            <div key={field.key} className="space-y-2">
              {field.type === 'boolean' ? (
                <div className="flex items-center gap-3">
                  <Switch id={id} checked={value === true} onCheckedChange={(on) => set(field.key, on)} />
                  <Label htmlFor={id}>{moduleFieldLabel(field)}</Label>
                </div>
              ) : (
                <>
                  <Label htmlFor={id}>{moduleFieldLabel(field)}</Label>
                  {field.type === 'choice' ? (
                    <Select value={String(value ?? '')} onValueChange={(v) => set(field.key, v)}>
                      <SelectTrigger id={id}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {(field.choices ?? []).map((choice) => (
                          <SelectItem key={choice} value={choice}>{choice}</SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      id={id}
                      inputMode={field.type === 'number' ? 'decimal' : undefined}
                      value={String(value ?? '')}
                      onChange={(e) => set(field.key, e.target.value)}
                    />
                  )}
                </>
              )}
              {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
            </div>
          )
        })}

        {problem && <p className="text-xs text-destructive" role="alert">{problem}</p>}
        {isRunning && schema.length > 0 && (
          <p className="text-xs text-warning" role="note">
            A run is going: this applies now, to the running acquisition.
          </p>
        )}
        {schema.length > 0 && (
          <Button onClick={save} className="w-full" disabled={!loaded || saving || !!problem}>
            Save {module.label} settings
          </Button>
        )}
      </CardContent>
    </Card>
  )
}
