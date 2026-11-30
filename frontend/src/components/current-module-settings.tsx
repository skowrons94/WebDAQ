'use client'

import Link from 'next/link'
import { useRunStatus } from '@/hooks/use-run-status'
import { useState, useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import {
  getCurrentModuleType,
  setCurrentModuleType,
  getCurrentModuleSettings,
  updateCurrentModuleSettings,
  getCurrentStatus,
  getSerialPorts,
  getCurrentGraphiteConfig,
  type CurrentGraphiteTarget,
  getCurrentModules,
  type CurrentModuleInfo,
  browseMetrics,
  type MetricNode
} from '@/lib/api'
import { RefreshCw, Search } from 'lucide-react'
import { CurrentPluginSettings } from '@/components/current-plugin-settings'
import { BUILTIN_MODULES, moduleLabel } from '@/lib/current-modules'

/** Scale factors turning a monitored metric's own unit into the µA used here. */
const METRIC_UNITS = [
  { value: '1', label: 'µA — microamps' },
  { value: '0.001', label: 'nA — nanoamps' },
  { value: '1000', label: 'mA — milliamps' },
  { value: '1000000', label: 'A — amps' },
] as const

interface SerialPort {
  device: string
  description?: string
  hwid?: string
}

interface ModuleSettings {
  module_type: string
  ip?: string
  port?: number | string
  baudrate?: number
  high_speed?: boolean
  settings?: any
}

/**
 * Said above a Save that changes the running acquisition: during a run the
 * new range, sample count or address takes effect at once, in the middle of
 * the run, and nothing else warned about it.
 */
function RunGoingNote() {
  const isRunning = useRunStatus((st) => st.isRunning)
  if (!isRunning) return null
  return (
    <p className="text-xs text-warning" role="note">
      A run is going: this applies now, to the running acquisition.
    </p>
  )
}

export function CurrentModuleSettings() {
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const [moduleType, setModuleTypeState] = useState<string>('tetramm')
  const [moduleSettings, setModuleSettings] = useState<ModuleSettings | null>(null)
  const [status, setStatus] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [switching, setSwitching] = useState(false)
  // The modules there are come from the server: the built-in ones and the
  // laboratory's own plug-ins. Until it has answered (or if it cannot), the
  // four every installation has.
  const [modules, setModules] = useState<CurrentModuleInfo[]>(BUILTIN_MODULES)
  const [pluginsDir, setPluginsDir] = useState('')
  const activeModule = modules.find((m) => m.key === moduleType)
  // A module without a hand-written card below is drawn from its schema.
  const isPlugin = !!activeModule?.generic_settings
  const unavailable = modules.filter((m) => !m.available)

  // TetrAMM settings
  const [tetramIp, setTetramIp] = useState('')
  const [tetramPort, setTetramPort] = useState('10001')
  const [tetramChn, setTetramChn] = useState('4')
  const [tetramChargeChannel, setTetramChargeChannel] = useState('0')
  const [tetramRange, setTetramRange] = useState('AUTO')
  const [tetramNrSamp, setTetramNrSamp] = useState('10000')

  // RBD 9103 settings
  const [rbdPort, setRbdPort] = useState('')
  const [serialPorts, setSerialPorts] = useState<SerialPort[]>([])
  const [manualPort, setManualPort] = useState(false)
  // What a serial port is called on the computer the server runs on
  // (COM3 on Windows, /dev/ttyUSB0 on Linux): the server says.
  const [portExample, setPortExample] = useState('')
  const [rbdBaudrate, setRbdBaudrate] = useState('57600')
  const [rbdHighSpeed, setRbdHighSpeed] = useState(false)
  const [rbdRange, setRbdRange] = useState('R0')
  const [rbdFilter, setRbdFilter] = useState('F032')
  const [rbdInputMode, setRbdInputMode] = useState('G0')
  const [rbdBias, setRbdBias] = useState('B0')

  // Monitored-metric ("graphite") module settings
  const [metricPath, setMetricPath] = useState('')
  const [metricScale, setMetricScale] = useState('1')
  const [metricInterval, setMetricInterval] = useState('1')
  const [metricSearch, setMetricSearch] = useState('')
  const [metricMatches, setMetricMatches] = useState<MetricNode[]>([])
  const [searching, setSearching] = useState(false)

  // Graphite configuration
  // Where the beam current is pushed. Read-only here: it is the Carbon port
  // of the one Graphite server, set in Settings → Monitoring.
  const [carbonTarget, setCarbonTarget] = useState<CurrentGraphiteTarget | null>(null)

  useEffect(() => {
    loadSettings()
    loadSerialPorts()
    const interval = setInterval(() => {
      loadStatus()
    }, 2000)
    return () => clearInterval(interval)
  }, [])

  const loadSerialPorts = async () => {
    try {
      const res = await getSerialPorts()
      setSerialPorts(res?.ports || [])
      setPortExample(typeof res?.example === 'string' ? res.example : '')
    } catch (error) {
      console.warn('Failed to list serial ports:', error)
      setSerialPorts([])
    }
  }

  const loadGraphiteConfig = async () => {
    try {
      setCarbonTarget(await getCurrentGraphiteConfig())
    } catch (error) {
      console.error('Error loading graphite config:', error)
    }
  }

  const loadSettings = async () => {
    try {
      setLoading(true)

      // Get current module type first
      const typeResponse = await getCurrentModuleType()
      setModuleTypeState(typeResponse.module_type)

      try {
        const list = await getCurrentModules()
        if (list.modules?.length) setModules(list.modules)
        setPluginsDir(list.plugins_dir || '')
      } catch (listError) {
        console.warn('Failed to list the current modules, offering the built-in ones:', listError)
      }

      // Load graphite configuration
      await loadGraphiteConfig()

      // Get module settings - this should work even if device is disconnected
      console.log('Loading module settings...')
      const settingsResponse = await getCurrentModuleSettings()
      console.log('Module settings loaded:', settingsResponse)
      setModuleSettings(settingsResponse)

      // Populate form fields based on module type
      if (settingsResponse.module_type === 'tetramm') {
        setTetramIp(settingsResponse.ip || '')
        setTetramPort(String(settingsResponse.port || 10001))
        setTetramChargeChannel(String(settingsResponse.charge_channel ?? 0))
        if (settingsResponse.settings) {
          setTetramChn(settingsResponse.settings.CHN || '4')
          setTetramRange(settingsResponse.settings.RNG || 'AUTO')
          setTetramNrSamp(settingsResponse.settings.NRSAMP || '10000')
        }
      } else if (settingsResponse.module_type === 'graphite') {
        setMetricPath(settingsResponse.metric || '')
        setMetricScale(String(settingsResponse.scale ?? 1))
        setMetricInterval(String(settingsResponse.poll_interval_s ?? 1))
      } else if (settingsResponse.module_type === 'rbd9103') {
        setRbdPort(settingsResponse.port || '/dev/tty.usbserial-A50285BI')
        setRbdBaudrate(String(settingsResponse.baudrate || 57600))
        setRbdHighSpeed(settingsResponse.high_speed || false)
        if (settingsResponse.settings) {
          setRbdRange(settingsResponse.settings.range || 'R0')
          setRbdFilter(settingsResponse.settings.filter || 'F032')
          setRbdInputMode(settingsResponse.settings.input_mode || 'G0')
          setRbdBias(settingsResponse.settings.bias || 'B0')
        }
      }

      // Load status - continue even if this fails
      try {
        await loadStatus()
      } catch (statusError) {
        console.warn('Failed to load status, but continuing:', statusError)
        // Set a default status if status loading fails
        setStatus({
          connected: false,
          running: false,
          acquiring: false,
          thread_alive: false,
          module_type: typeResponse.module_type
        })
      }

    } catch (error: any) {
      console.error('Error loading settings:', error)
      toast({
        title: 'Error',
        description: `Failed to load module settings: ${error.response?.data?.error || error.message || 'Unknown error'}`,
        variant: 'destructive'
      })
    } finally {
      setLoading(false)
    }
  }

  const loadStatus = async () => {
    try {
      console.log('Loading status...')
      const statusResponse = await getCurrentStatus()
      console.log('Status loaded:', statusResponse)
      setStatus(statusResponse)
    } catch (error) {
      console.error('Error loading status:', error)
      // Don't throw the error, just set a default status
      setStatus({
        connected: false,
        running: false,
        acquiring: false,
        thread_alive: false,
        module_type: moduleType
      })
    }
  }

  const handleSwitchModule = async (newModuleType: string) => {
    if (newModuleType === moduleType) return

    try {
      setSwitching(true)
      await setCurrentModuleType(newModuleType)

      toast({
        title: 'Success',
        description: `Switched to ${moduleLabel(modules, newModuleType)}`
      })

      // Reload settings
      await loadSettings()
      setModuleTypeState(newModuleType)
      // The run panel and the dashboard show or hide the beam current by it.
      queryClient.invalidateQueries({ queryKey: ['current-module-type'] })

    } catch (error: any) {
      console.error('Error switching module:', error)
      toast({
        title: 'Error',
        description: error.response?.data?.error || 'Failed to switch module',
        variant: 'destructive'
      })
    } finally {
      setSwitching(false)
    }
  }

  const handleSaveTetrammSettings = async () => {
    try {
      const settingsData = {
        ip: tetramIp,
        port: parseInt(tetramPort),
        charge_channel: parseInt(tetramChargeChannel),
        device_settings: {
          CHN: tetramChn,
          RNG: tetramRange,
          NRSAMP: tetramNrSamp
        }
      }

      await updateCurrentModuleSettings(settingsData)

      toast({
        title: 'Success',
        description: 'TetrAMM settings updated'
      })

      await loadSettings()

    } catch (error: any) {
      console.error('Error saving TetrAMM settings:', error)
      toast({
        title: 'Error',
        description: error.response?.data?.error || 'Failed to save TetrAMM settings',
        variant: 'destructive'
      })
    }
  }

  const handleSaveRbdSettings = async () => {
    try {
      const settingsData = {
        port: rbdPort,
        baudrate: parseInt(rbdBaudrate),
        high_speed: rbdHighSpeed,
        device_settings: {
          range: rbdRange,
          filter: rbdFilter,
          input_mode: rbdInputMode,
          bias: rbdBias
        }
      }

      const res = await updateCurrentModuleSettings(settingsData)

      // Saved, but the port did not open (missing device, no permission…).
      if (res?.data?.warning) {
        toast({
          title: 'Not connected',
          description: res.data.warning,
          variant: 'destructive'
        })
      } else {
        toast({
          title: 'Success',
          description: 'RBD 9103 settings updated'
        })
      }

      await loadSettings()

    } catch (error: any) {
      console.error('Error saving RBD 9103 settings:', error)
      toast({
        title: 'Error',
        description: error.response?.data?.error || 'Failed to save RBD 9103 settings',
        variant: 'destructive'
      })
    }
  }

  const handleSearchMetrics = async () => {
    try {
      setSearching(true)
      const result = await browseMetrics('', metricSearch.trim())
      setMetricMatches(result.nodes.filter((node) => node.is_leaf).slice(0, 40))
    } catch (error: any) {
      console.error('Error searching metrics:', error)
      toast({
        title: 'Error',
        description: 'The metrics could not be listed. Check Settings → Monitoring.',
        variant: 'destructive'
      })
    } finally {
      setSearching(false)
    }
  }

  const handleSaveMetricSettings = async () => {
    try {
      await updateCurrentModuleSettings({
        metric: metricPath.trim(),
        scale: parseFloat(metricScale),
        poll_interval_s: parseFloat(metricInterval)
      })

      toast({
        title: 'Success',
        description: 'Monitored value settings updated'
      })

      await loadSettings()

    } catch (error: any) {
      console.error('Error saving monitored value settings:', error)
      toast({
        title: 'Error',
        description: error.response?.data?.error || 'Failed to save monitored value settings',
        variant: 'destructive'
      })
    }
  }

  if (loading) {
    return <div>Loading...</div>
  }

  return (
    <div className="space-y-6">
      {/* Module Selection */}
      {/* No card title: the section heading above already says "Current module". */}
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
            <div className="min-w-0 flex-1 basis-64 space-y-1.5">
              <Label htmlFor="module-select">Active module</Label>
              <p className="text-xs text-muted-foreground">
                Where the beam current is read from: a picoammeter, or a value that is already monitored.
              </p>
              <Select
                value={moduleType}
                onValueChange={handleSwitchModule}
                disabled={switching || status?.running}
              >
                <SelectTrigger id="module-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {modules.filter((m) => m.available).map((m) => (
                    <SelectItem key={m.key} value={m.key}>{m.description || m.label}</SelectItem>
                  ))}
                  {/* The chosen module is not among them (its plug-in was
                      removed): still shown, so the choice can be read. */}
                  {!modules.some((m) => m.available && m.key === moduleType) && (
                    <SelectItem value={moduleType} disabled>{moduleType} (not available)</SelectItem>
                  )}
                </SelectContent>
              </Select>
            </div>
            <div className="flex min-h-10 items-center gap-2">
              {moduleType === 'none' ? (
                <Badge variant="outline">Not used</Badge>
              ) : status?.connected ? (
                <Badge variant="default" className="bg-success text-success-foreground hover:bg-success/90">Connected</Badge>
              ) : (
                <Badge variant="secondary">Disconnected</Badge>
              )}
              {status?.running && (
                <Badge variant="default" className="bg-info text-info-foreground hover:bg-info/90">Acquiring</Badge>
              )}
            </div>
          </div>
          {status?.running && (
            <p className="text-sm text-warning">
              Stop current acquisition before switching modules
            </p>
          )}
          {status?.module_error && (
            <p className="text-sm text-destructive" role="alert">
              The chosen module is not measuring: {status.module_error} Runs are taken without a beam
              current until it is fixed or another module is chosen.
            </p>
          )}
          {unavailable.length > 0 && (
            <div className="space-y-1 text-xs text-muted-foreground">
              <p>
                Added to this installation but not loaded
                {pluginsDir && <> (from <span className="break-all font-mono">{pluginsDir}</span>)</>}:
              </p>
              <ul className="list-disc space-y-1 pl-5">
                {unavailable.map((m) => (
                  <li key={`${m.key}-${m.source}`}>
                    <span className="font-medium text-foreground">{m.label}</span>: {m.error}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </CardContent>
      </Card>

      {moduleType === 'none' && (
        <p className="rounded-md border border-dashed p-4 text-sm text-muted-foreground">
          Runs are taken without a beam-current log or an accumulated charge, and the pages show no
          current. Choose a module above when this set-up has one.
        </p>
      )}

      {/* Module-specific settings */}
      {isPlugin && activeModule && (
        <CurrentPluginSettings module={activeModule} onSaved={loadStatus} />
      )}

      <Tabs value={moduleType} className={moduleType === 'none' || !activeModule?.builtin ? 'hidden' : 'w-full'}>
        {/* Wraps on a phone rather than squeezing three labels into each other. */}
        <TabsList className="flex h-auto w-full flex-wrap">
          <TabsTrigger value="tetramm" className="flex-1">TetrAMM</TabsTrigger>
          <TabsTrigger value="rbd9103" className="flex-1">RBD 9103</TabsTrigger>
          <TabsTrigger value="graphite" className="flex-1 whitespace-nowrap">Monitored value</TabsTrigger>
        </TabsList>

        <TabsContent value="tetramm">
          <Card>
            <CardHeader>
              <CardTitle>TetrAMM configuration</CardTitle>
              <CardDescription>
                Configure TCP/IP connection and device parameters for TetrAMM 4-channel picoammeter
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Connection Settings */}
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <Label htmlFor="tetram-ip">IP address</Label>
                  <Input
                    id="tetram-ip"
                    value={tetramIp}
                    onChange={(e) => setTetramIp(e.target.value)}
                    placeholder="192.168.0.10 (as delivered)"
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="tetram-port">Port</Label>
                  <Input
                    id="tetram-port"
                    value={tetramPort}
                    onChange={(e) => setTetramPort(e.target.value)}
                    placeholder="10001"
                  />
                </div>
              </div>

              {/* Device Settings */}
              <div className="space-y-2">
                <Label htmlFor="tetram-chn">Number of channels</Label>
                <Select value={tetramChn} onValueChange={setTetramChn}>
                  <SelectTrigger id="tetram-chn">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="1">1 Channel</SelectItem>
                    <SelectItem value="2">2 channels</SelectItem>
                    <SelectItem value="3">3 channels</SelectItem>
                    <SelectItem value="4">4 channels</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="tetram-charge-chn">Charge channel</Label>
                <Select value={tetramChargeChannel} onValueChange={setTetramChargeChannel}>
                  <SelectTrigger id="tetram-charge-chn">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Array.from({ length: parseInt(tetramChn) || 4 }, (_, i) => (
                      <SelectItem key={i} value={String(i)}>Channel {i}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <p className="text-xs text-muted-foreground">
                  Channel whose current is read out as the beam current and integrated into the accumulated charge
                </p>
              </div>

              <div className="space-y-2">
                <Label htmlFor="tetram-range">Range</Label>
                <Input
                  id="tetram-range"
                  value={tetramRange}
                  onChange={(e) => setTetramRange(e.target.value)}
                  placeholder="AUTO"
                />
                <p className="text-xs text-muted-foreground">
                  AUTO for automatic range, or specify range (e.g., 20nA, 200nA, 2uA, etc.)
                </p>
              </div>

              <div className="space-y-2">
                <Label htmlFor="tetram-nrsamp">Number of samples</Label>
                <Input
                  id="tetram-nrsamp"
                  value={tetramNrSamp}
                  onChange={(e) => setTetramNrSamp(e.target.value)}
                  placeholder="10000"
                />
                <p className="text-xs text-muted-foreground">
                  Number of samples per measurement acquisition
                </p>
              </div>

              <RunGoingNote />
              <Button onClick={handleSaveTetrammSettings} className="w-full">
                Save TetrAMM settings
              </Button>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="rbd9103">
          <Card>
            <CardHeader>
              <CardTitle>RBD 9103 configuration</CardTitle>
              <CardDescription>
                Configure serial connection and device parameters for RBD 9103 picoammeter
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {/* Connection Settings */}
              <div className="space-y-2">
                <Label htmlFor="rbd-port">Serial port</Label>
                <div className="flex items-center gap-2">
                  {!manualPort ? (
                    <Select
                      value={rbdPort}
                      onValueChange={(v) => {
                        if (v === '__manual__') {
                          setManualPort(true)
                        } else {
                          setRbdPort(v)
                        }
                      }}
                    >
                      <SelectTrigger id="rbd-port" className="flex-1">
                        <SelectValue placeholder="Select a serial port" />
                      </SelectTrigger>
                      <SelectContent>
                        {serialPorts.length === 0 && (
                          <SelectItem value="__none__" disabled>
                            No serial ports detected
                          </SelectItem>
                        )}
                        {/* Keep the configured port selectable even if it isn't
                            currently present (e.g. device unplugged). */}
                        {rbdPort && !serialPorts.some((p) => p.device === rbdPort) && (
                          <SelectItem value={rbdPort}>{rbdPort} (configured)</SelectItem>
                        )}
                        {serialPorts.map((p) => (
                          <SelectItem key={p.device} value={p.device}>
                            {p.device}
                            {p.description ? ` — ${p.description}` : ''}
                          </SelectItem>
                        ))}
                        <SelectItem value="__manual__">Enter manually…</SelectItem>
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      id="rbd-port"
                      className="flex-1"
                      value={rbdPort}
                      onChange={(e) => setRbdPort(e.target.value)}
                      placeholder={portExample || 'Serial port'}
                    />
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    size="icon"
                    onClick={loadSerialPorts}
                    title="Rescan serial ports"
                  >
                    <RefreshCw className="h-4 w-4" />
                  </Button>
                  {manualPort && (
                    <Button type="button" variant="ghost" size="sm" onClick={() => setManualPort(false)}>
                      Pick from list
                    </Button>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">
                  Pick a detected device, or choose “Enter manually…” to type its name
                  {portExample ? ` (for example ${portExample})` : ''}. Use the refresh button to rescan.
                </p>
                {moduleType === 'rbd9103' && status && status.port_exists === false && (
                  <p className="text-xs text-destructive">
                    Device {status.port || rbdPort} not found — the serial port does not exist.
                    Check that the RBD 9103 is plugged in and the path is correct.
                  </p>
                )}
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <Label htmlFor="rbd-baudrate">Baud rate</Label>
                  <Select value={rbdBaudrate} onValueChange={setRbdBaudrate}>
                    <SelectTrigger id="rbd-baudrate">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="57600">57600 (Standard Speed)</SelectItem>
                      <SelectItem value="230400">230400 (High Speed)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rbd-high-speed">Speed mode</Label>
                  <Select
                    value={rbdHighSpeed ? 'true' : 'false'}
                    onValueChange={(v) => setRbdHighSpeed(v === 'true')}
                  >
                    <SelectTrigger id="rbd-high-speed">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="false">Standard (1 sample/msg)</SelectItem>
                      <SelectItem value="true">High speed (10 samples/msg)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>

              {/* Device Settings */}
              <div className="space-y-2">
                <Label htmlFor="rbd-range">Range</Label>
                <Select value={rbdRange} onValueChange={setRbdRange}>
                  <SelectTrigger id="rbd-range">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="R0">R0 - Auto Range</SelectItem>
                    <SelectItem value="R1">R1 - 20 nA</SelectItem>
                    <SelectItem value="R2">R2 - 200 nA</SelectItem>
                    <SelectItem value="R3">R3 - 2 µA</SelectItem>
                    <SelectItem value="R4">R4 - 20 µA</SelectItem>
                    <SelectItem value="R5">R5 - 200 µA</SelectItem>
                    <SelectItem value="R6">R6 - 2 mA</SelectItem>
                    <SelectItem value="R7">R7 - 20 mA</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="rbd-filter">Filter (Samples averaging)</Label>
                <Select value={rbdFilter} onValueChange={setRbdFilter}>
                  <SelectTrigger id="rbd-filter">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="F001">F001 - 1 sample</SelectItem>
                    <SelectItem value="F002">F002 - 2 samples</SelectItem>
                    <SelectItem value="F004">F004 - 4 samples</SelectItem>
                    <SelectItem value="F008">F008 - 8 samples</SelectItem>
                    <SelectItem value="F016">F016 - 16 samples</SelectItem>
                    <SelectItem value="F032">F032 - 32 samples</SelectItem>
                    <SelectItem value="F064">F064 - 64 samples</SelectItem>
                    <SelectItem value="F128">F128 - 128 samples</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="rbd-input-mode">Input mode</Label>
                <Select value={rbdInputMode} onValueChange={setRbdInputMode}>
                  <SelectTrigger id="rbd-input-mode">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="G0">G0 - Normal Input</SelectItem>
                    <SelectItem value="G1">G1 - Alternate Input Mode</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label htmlFor="rbd-bias">Bias voltage</Label>
                <Select value={rbdBias} onValueChange={setRbdBias}>
                  <SelectTrigger id="rbd-bias">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="B0">B0 - Bias Off</SelectItem>
                    <SelectItem value="B1">B1 - Bias On</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              <div className="space-y-2">
                <Label>Charge channel</Label>
                <p className="text-xs text-muted-foreground">
                  The RBD 9103 is a single-channel picoammeter, so the beam current and accumulated
                  charge are always taken from its only input.
                </p>
              </div>

              <RunGoingNote />
              <Button onClick={handleSaveRbdSettings} className="w-full">
                Save RBD 9103 settings
              </Button>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="graphite">
          <Card>
            <CardHeader>
              <CardTitle>Monitored value configuration</CardTitle>
              <CardDescription>
                Read the beam current from a value that is already monitored — the
                accelerator&apos;s own current readout, for instance — instead of from a
                picoammeter. The value is plotted, logged to the run&apos;s current.txt and
                integrated into the accumulated charge exactly as a picoammeter&apos;s would be.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="metric-path">Metric path</Label>
                <Input
                  id="metric-path"
                  value={metricPath}
                  onChange={(e) => setMetricPath(e.target.value)}
                  placeholder="accelerator.beam_current"
                />
                <p className="text-xs text-muted-foreground">
                  The name of the value to use, read from where the rates and trends are kept
                  (Settings → Monitoring).
                </p>
              </div>

              <div className="space-y-2">
                <Label htmlFor="metric-search">Find a metric</Label>
                <div className="flex items-center gap-2">
                  <Input
                    id="metric-search"
                    className="flex-1"
                    value={metricSearch}
                    onChange={(e) => setMetricSearch(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handleSearchMetrics() }}
                    placeholder="current"
                  />
                  <Button
                    type="button"
                    variant="outline"
                    onClick={handleSearchMetrics}
                    disabled={searching}
                  >
                    <Search className="mr-2 h-4 w-4" />
                    Search
                  </Button>
                </div>
                {metricMatches.length > 0 && (
                  <div className="max-h-48 overflow-y-auto rounded-md border">
                    {metricMatches.map((node) => (
                      <button
                        key={node.path}
                        type="button"
                        className="block w-full px-3 py-1.5 text-left font-mono text-xs hover:bg-muted"
                        onClick={() => {
                          setMetricPath(node.path)
                          setMetricMatches([])
                        }}
                      >
                        {node.path}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <Label htmlFor="metric-unit">Metric unit</Label>
                  <Select value={metricScale} onValueChange={setMetricScale}>
                    <SelectTrigger id="metric-unit">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {METRIC_UNITS.map((option) => (
                        <SelectItem key={option.value} value={option.value}>
                          {option.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs text-muted-foreground">
                    The unit the metric is published in. Everything downstream works in µA,
                    so getting this wrong scales the charge by the same factor.
                  </p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="metric-interval">Poll interval (s)</Label>
                  <Input
                    id="metric-interval"
                    value={metricInterval}
                    onChange={(e) => setMetricInterval(e.target.value)}
                    placeholder="1"
                  />
                  <p className="text-xs text-muted-foreground">
                    How often Graphite is queried. Polling faster than the value is
                    published adds load without adding samples.
                  </p>
                </div>
              </div>

              <RunGoingNote />
              <Button onClick={handleSaveMetricSettings} className="w-full">
                Save monitored value settings
              </Button>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      {/* Status Information */}
      {status && (
        <Card>
          <CardHeader>
            <CardTitle>Module status</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 gap-4 text-sm">
              <div>
                <span className="font-medium">Module:</span>{' '}
                {moduleLabel(modules, status.module_type)}
              </div>
              {status.last_error && (
                <div className="col-span-2 text-destructive">
                  <span className="font-medium">Last error:</span> {status.last_error}
                </div>
              )}
              {status.metric && (
                <div className="col-span-2">
                  <span className="font-medium">Metric:</span>{' '}
                  <span className="font-mono text-xs">{status.metric}</span>
                </div>
              )}
              <div>
                <span className="font-medium">Connected:</span>{' '}
                {status.connected ? 'Yes' : 'No'}
              </div>
              {/* "Acquiring" is the driver's own flag: it is reading values.
                  The reader thread is the background loop that takes them
                  from the device; a module that reads on demand (a Graphite
                  metric) has none, so its absence is said plainly rather than
                  as "Thread alive: No", which read like a fault. */}
              <div>
                <span className="font-medium">Reading values:</span>{' '}
                {status.acquiring ? 'Yes' : 'No'}
              </div>
              <div>
                <span className="font-medium">Background reader:</span>{' '}
                {status.thread_alive
                  ? 'Running'
                  : status.acquiring
                    ? <span className="text-muted-foreground">not reported</span>
                    : 'Stopped'}
              </div>
              {status.latest_measurement !== undefined && (
                <div className="col-span-2">
                  <span className="font-medium">Latest reading:</span>{' '}
                  {status.latest_measurement.toFixed(3)} µA
                </div>
              )}
              {status.latest_measurements && (
                <div className="col-span-2">
                  <span className="font-medium">Latest readings (µA):</span>
                  <div className="grid grid-cols-4 gap-2 mt-2">
                    {Object.entries(status.latest_measurements).map(([ch, val]: [string, any]) => (
                      <div key={ch}>
                        Ch{ch}: {val.toFixed(3)}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      {/* The destination is where the rates go; saying where that is here
          saves a trip to find out why the current is not on the Stats page. */}
      <p className="text-sm text-muted-foreground">
        {carbonTarget?.backend === 'builtin'
          ? <>The measured beam current is kept by WebDAQ itself (the built-in store)</>
          : <>The measured beam current is sent to Graphite at{' '}
              <span className="font-mono">
                {carbonTarget?.graphite_host ? `${carbonTarget.graphite_host}:${carbonTarget.graphite_port}` : 'the server not yet set'}
              </span></>}
        , the same place as the DAQ rates; change it in{' '}
        <Link href="/settings?view=monitoring" className="underline underline-offset-2">Settings → Monitoring</Link>.
        {carbonTarget?.legacy && (
          <> It used to go to <span className="font-mono">{carbonTarget.legacy.host}:{carbonTarget.legacy.port}</span>.</>
        )}
      </p>
    </div>
  )
}
