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
      description: runGoingRefusal(error) ?? 'The server did not take the change.',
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

  /**
   * Handles TetrAMM IP address changes
   */
  const handleIpCurrent = async (value: string) => {
    if (currentModuleType === 'tetramm') {
      onIpCurrentChange(value)
      await setIpPortCurrent(value, portCurrent)
    }
  }

  /**
   * Handles TetrAMM port changes
   */
  const handlePortCurrent = async (value: string) => {
    if (currentModuleType === 'tetramm') {
      onPortCurrentChange(value)
      await setIpPortCurrent(ipCurrent, value)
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
        title: checked ? 'Auto-Restart Enabled' : 'Auto-Restart Disabled',
        description: checked
          ? `Runs will automatically restart ${autoRestartDelay}s after board failure`
          : 'Runs will not automatically restart on board failure',
      })
    } catch (error) {
      console.error('Failed to change auto-restart setting:', error)
      toast({
        title: "Error",
        description: "Failed to change auto-restart setting. Please try again.",
        variant: "destructive",
      })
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
                {/* TetrAMM IP Input */}
                <div className="flex flex-col gap-4">
                  <Label htmlFor="ipCurrent">TetrAMM IP</Label>
                  <Input
                    id="ipCurrent"
                    type="text"
                    value={ipCurrent}
                    onChange={(e) => handleIpCurrent(e.target.value)}
                  />
                </div>
                
                {/* TetrAMM Port Input */}
                <div className="flex flex-col gap-4">
                  <Label htmlFor="portCurrent">TetrAMM Port</Label>
                  <Input
                    id="portCurrent"
                    type="text"
                    value={portCurrent}
                    onChange={(e) => handlePortCurrent(e.target.value)}
                  />
                </div>
              </>
            )}
            {currentEnabled && currentModuleType === 'rbd9103' && (
              <div className="flex flex-col gap-4">
                <Label>Current Device: RBD 9103</Label>
                <p className="text-sm text-muted-foreground">
                  RBD 9103 settings are configured in the device settings page.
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
                When enabled, if a board sets its FAIL flag during a run (for example a full buffer or a lost link),
                the run will automatically stop and restart with the next run number.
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
                    Time to wait before stopping and restarting the run (minimum 5 seconds)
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
