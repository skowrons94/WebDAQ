import { useVisualizationStore } from '@/store/visualization-settings-store'
import { Card, CardContent } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Button } from '@/components/ui/button'
import { useTheme } from 'next-themes'

type Flag = 'showStats' | 'showHistograms' | 'showWaveforms' | 'showPSD' | 'showStatus' | 'showCurrent' | 'showROIs' | 'showMetrics'

// Grouped by the part of the program they change. Every switch is kept in this
// browser at once: there is nothing to save.
const DASHBOARD_VIEWS: [Flag, string][] = [
    ['showStats', 'Monitored trends'], ['showHistograms', 'Histograms'],
    ['showWaveforms', 'Waveforms'], ['showPSD', 'PSD'],
]
const OVERVIEW_METRICS: [Flag, string][] = [
    ['showStatus', 'Run status'], ['showCurrent', 'Beam current and accumulated charge'],
    ['showROIs', 'Monitored ROIs'], ['showMetrics', 'Monitored metrics'],
]

function SwitchRow({ id, label, checked, onChange, hint }: {
    id: string; label: string; checked: boolean; onChange: (on: boolean) => void; hint?: string
}) {
    return (
        <div className="flex min-h-9 items-center justify-between gap-4">
            <Label htmlFor={id} className="grid gap-0.5 font-normal">
                <span>{label}</span>
                {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
            </Label>
            <Switch id={id} checked={checked} onCheckedChange={onChange} />
        </div>
    )
}

export function VisualizationSettings() {
    const { settings, updateSettings, resetSettings } = useVisualizationStore()
    const { theme, setTheme } = useTheme()
    const flag = (key: Flag) => settings[key] ?? true

    return (
        // No card title: the section heading above ("Appearance") says it.
        <Card>
            <CardContent className="grid gap-5 pt-6">
                <div className="grid max-w-xs gap-1.5">
                    <Label htmlFor="theme">Theme</Label>
                    <Select value={theme ?? 'system'} onValueChange={setTheme}>
                        <SelectTrigger id="theme"><SelectValue /></SelectTrigger>
                        <SelectContent>
                            <SelectItem value="light">Light</SelectItem>
                            <SelectItem value="dark">Dark</SelectItem>
                            <SelectItem value="system">As the computer</SelectItem>
                        </SelectContent>
                    </Select>
                </div>
                {/* Not only how a page looks: a run started from this browser
                    then does not start the beam-current log. */}
                <SwitchRow id="currentEnabled" label="Record the beam current with a run"
                           hint="For runs started in this browser. Off also hides the current and the charge."
                           checked={settings.currentEnabled !== false}
                           onChange={(on) => updateSettings({ currentEnabled: on })} />
                <SwitchRow id="confirmStop" label="Ask before stopping a run"
                           checked={settings.confirmStop !== false}
                           onChange={(on) => updateSettings({ confirmStop: on })} />

                <section className="grid gap-1 border-t pt-4" aria-labelledby="appearance-dashboard">
                    <h3 id="appearance-dashboard" className="text-sm font-semibold">Dashboard views</h3>
                    {DASHBOARD_VIEWS.map(([key, label]) => (
                        <SwitchRow key={key} id={key} label={label} checked={flag(key)}
                                   onChange={(on) => updateSettings({ [key]: on })} />
                    ))}
                </section>

                <section className="grid gap-1 border-t pt-4" aria-labelledby="appearance-overview">
                    <h3 id="appearance-overview" className="text-sm font-semibold">Overview metrics</h3>
                    {OVERVIEW_METRICS.map(([key, label]) => (
                        <SwitchRow key={key} id={key} label={label} checked={flag(key)}
                                   onChange={(on) => updateSettings({ [key]: on })} />
                    ))}
                </section>

                <div className="border-t pt-4">
                    <Button variant="outline" onClick={resetSettings}>Reset to defaults</Button>
                </div>
            </CardContent>
        </Card>
    )
}
