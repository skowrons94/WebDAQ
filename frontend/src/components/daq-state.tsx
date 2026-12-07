'use client'

import { useState, useEffect } from 'react'
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Input } from "@/components/ui/input"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from "@/components/ui/dialog"
import { useToast } from '@/components/ui/use-toast'
import {
  setLimitDataSize,
  setDataSizeLimit,
  runGoingRefusal,
  setIpPortCurrent,
  getCurrentModuleType,
  getAutoRestart,
  setAutoRestart,
} from '@/lib/api'
import { useVisualizationStore } from '@/store/visualization-settings-store'
import { requestError } from '@/lib/request-error'

/** What is wrong with a typed TetrAMM address, or null. */
export function tetrammAddressProblem(ip: string, port: string): string | null {
  if (!ip.trim()) return 'Give the address.'
  if (!/^[A-Za-z0-9.\-:[\]]+$/.test(ip.trim())) return 'The address has letters, digits, dots, - and : only.'
  if (!/^\d+$/.test(port.trim()) || Number(port) < 1 || Number(port) > 65535) return 'The port is 1 to 65535.'
  return null
}

interface DAQStateProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  limitFileSize: boolean
  fileSizeLimit: string
  ipCurrent: string
  portCurrent: string
  isRunning: boolean
  onLimitFileSizeChange: (checked: boolean) => void
  onFileSizeLimitChange: (value: string) => void
  onIpCurrentChange: (value: string) => void
  onPortCurrentChange: (value: string) => void
}

/**
 * The acquisition settings of the overview, opened from the run panel: file
 * size limit, the current device's address and auto-restart on a board
 * failure. Saving and the run number are on the run panel itself, so they
 * are not repeated here.
 */
export function DAQState({
  open,
  onOpenChange,
  limitFileSize,
  fileSizeLimit,
  ipCurrent,
  portCurrent,
  isRunning,
  onLimitFileSizeChange,
  onFileSizeLimitChange,
  onIpCurrentChange,
  onPortCurrentChange,
}: DAQStateProps) {
  const { toast } = useToast()
  const currentEnabled = useVisualizationStore((state) => state.settings.currentEnabled !== false)
  // null until the server answers: defaulting to a module briefly shows that
  // module's fields to someone using a different one.
  const [currentModuleType, setCurrentModuleType] = useState<string | null>(null)
  const [autoRestartEnabled, setAutoRestartEnabled] = useState(false)
  const [autoRestartDelay, setAutoRestartDelay] = useState(30)
  useEffect(() => {
    const fetchModuleType = async () => {
      try {
        const response = await getCurrentModuleType()
        setCurrentModuleType(response.module_type)
      } catch (error) {
        console.error('Failed to fetch module type:', error)
      }
    }
    fetchModuleType()
  }, [])

  useEffect(() => {
    const fetchAutoRestart = async () => {
      try {
        const response = await getAutoRestart()
        setAutoRestartEnabled(response.enabled)
        setAutoRestartDelay(response.delay)
      } catch (error) {
        console.error('Failed to fetch auto-restart setting:', error)
      }
    }
    fetchAutoRestart()
  }, [])

  // These settings are sent as they change; the server refuses them (409)
  // while a run is going, which a page out of date does not know.
  const refused = (error: unknown) => {
    console.error('Setting refused:', error)
    toast({
      title: runGoingRefusal(error) ? 'A run is going' : 'Not saved',
      description: runGoingRefusal(error) ?? undefined,
      variant: 'destructive',
    })
  }

  /**
   * Handles file size limit checkbox changes
   */
  const handleLimitFileSizeChange = (checked: boolean) => {
    onLimitFileSizeChange(checked)
    setLimitDataSize(checked).catch(refused)
  }

  /**
   * Handles file size limit value changes
   */
  const handleFileSizeLimitChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const value = e.target.value
    onFileSizeLimitChange(value)
    const numValue = parseInt(value)
    if (!isNaN(numValue)) {
      setDataSizeLimit(numValue).catch(refused)
    }
  }

  // The TetrAMM's address: typed here, sent once with Save (not on every
  // keystroke), checked first; not moved during a run, whose charge it reads.
  // The server sends the port as a number: the fields hold text.
  const [ipDraft, setIpDraft] = useState(String(ipCurrent ?? ''))
  const [portDraft, setPortDraft] = useState(String(portCurrent ?? ''))
  const [savingAddress, setSavingAddress] = useState(false)
  useEffect(() => {
    if (open) { setIpDraft(String(ipCurrent ?? '')); setPortDraft(String(portCurrent ?? '')) }
  // Only when the dialog opens: what is typed stays while it is open.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
  const addressProblem = tetrammAddressProblem(ipDraft, portDraft)
  const addressChanged = ipDraft.trim() !== String(ipCurrent ?? '') || portDraft.trim() !== String(portCurrent ?? '')
  const saveAddress = async () => {
    if (addressProblem || !addressChanged || savingAddress || isRunning) return
    setSavingAddress(true)
    try {
      await setIpPortCurrent(ipDraft.trim(), portDraft.trim())
      onIpCurrentChange(ipDraft.trim())
      onPortCurrentChange(portDraft.trim())
      toast({ title: 'TetrAMM address saved', description: `${ipDraft.trim()}:${portDraft.trim()}` })
    } catch (error) {
      toast({ title: 'TetrAMM address not saved', description: runGoingRefusal(error) ?? requestError(error),
              variant: 'destructive' })
    } finally {
      setSavingAddress(false)
    }
  }

  /**
   * Handles auto-restart on board failure toggle
   */
  const handleAutoRestartChange = async (checked: boolean) => {
    try {
      await setAutoRestart(checked, autoRestartDelay)
      setAutoRestartEnabled(checked)
      toast({
        title: checked ? `Auto-restart on, after ${autoRestartDelay} s` : 'Auto-restart off',
      })
    } catch (error) {
      console.error('Failed to change auto-restart setting:', error)
      toast({ title: "Auto-restart not changed", variant: "destructive" })
    }
  }

  /**
   * Handles auto-restart delay changes
   */
  const handleAutoRestartDelayChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const value = parseInt(e.target.value)
    if (!isNaN(value) && value >= 5) {
      setAutoRestartDelay(value)
      if (autoRestartEnabled) {
        try {
          await setAutoRestart(autoRestartEnabled, value)
        } catch (error) {
          console.error('Failed to update auto-restart delay:', error)
        }
      }
    }
  }

  return (
    <>
      {/* Parameters Adjustment Dialog */}
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Acquisition settings</DialogTitle>
            <DialogDescription className="sr-only">
              File size limit, current device and auto-restart.
            </DialogDescription>
          </DialogHeader>
          
          <div className="flex flex-col gap-4">
            {/* Limit File Size Checkbox */}
            <div className="flex items-center space-x-2">
              <Checkbox
                id="limitFileSize"
                checked={limitFileSize}
                onCheckedChange={handleLimitFileSizeChange}
                disabled={isRunning}
              />
              <Label htmlFor="limitFileSize">Limit file size</Label>
            </div>
            
            {/* File Size Limit Input (conditional) */}
            {limitFileSize && (
              <div className="flex flex-col gap-2">
                <Label htmlFor="fileSizeLimit">File size limit (MB)</Label>
                <Input
                  id="fileSizeLimit"
                  type="number"
                  value={fileSizeLimit}
                  onChange={handleFileSizeLimitChange}
                  disabled={isRunning}
                />
              </div>
            )}
            
            {/* Current Device Configuration */}
            {currentEnabled && currentModuleType === 'tetramm' && (
              <>
                <form className="grid gap-2" onSubmit={(e) => { e.preventDefault(); void saveAddress() }}>
                  <div className="grid grid-cols-[minmax(0,1fr)_6rem] gap-2">
                    <div className="grid gap-1.5">
                      <Label htmlFor="ipCurrent">TetrAMM IP</Label>
                      <Input id="ipCurrent" type="text" value={ipDraft} disabled={isRunning}
                             aria-invalid={!!addressProblem || undefined}
                             onChange={(e) => setIpDraft(e.target.value)} />
                    </div>
                    <div className="grid gap-1.5">
                      <Label htmlFor="portCurrent">Port</Label>
                      <Input id="portCurrent" type="text" inputMode="numeric" value={portDraft} disabled={isRunning}
                             aria-invalid={!!addressProblem || undefined}
                             onChange={(e) => setPortDraft(e.target.value)} />
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button type="submit" size="sm" variant="outline"
                            disabled={isRunning || savingAddress || !addressChanged || !!addressProblem}>
                      {savingAddress ? 'Saving…' : 'Save address'}
                    </Button>
                    <span className={`text-xs ${addressProblem ? 'text-destructive' : 'text-muted-foreground'}`}>
                      {isRunning ? 'Change it once the run has stopped.' : addressProblem ?? ''}
                    </span>
                  </div>
                </form>
              </>
            )}
            {currentEnabled && currentModuleType === 'rbd9103' && (
              <div className="flex flex-col gap-4">
                <Label>Current device: RBD 9103</Label>
                <p className="text-sm text-muted-foreground">
                  Set it under Settings, Current monitors.
                </p>
              </div>
            )}

            {/* Auto-restart on board failure */}
            <div className="border-t pt-4 mt-2">
              <div className="flex items-center space-x-2 mb-4">
                <Checkbox
                  id="autoRestart"
                  checked={autoRestartEnabled}
                  onCheckedChange={handleAutoRestartChange}
                />
                <Label htmlFor="autoRestart">Auto-restart on board failure</Label>
              </div>
              <p className="text-sm text-muted-foreground mb-4">
                When a board sets its FAIL flag, the run stops and a new one starts with the next number.
              </p>

              {autoRestartEnabled && (
                <div className="flex flex-col gap-2">
                  <Label htmlFor="autoRestartDelay">Restart delay (seconds)</Label>
                  <Input
                    id="autoRestartDelay"
                    type="number"
                    min={5}
                    value={autoRestartDelay}
                    onChange={handleAutoRestartDelayChange}
                  />
                  <p className="text-xs text-muted-foreground">
                    At least 5 s
                  </p>
                </div>
              )}
            </div>
          </div>
          
          <DialogFooter>
            <Button type="button" onClick={() => onOpenChange(false)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
