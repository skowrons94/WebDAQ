'use client'

import { useState, useEffect } from 'react'
import { useToast } from '@/components/ui/use-toast'
import {
  getLimitDataSize,
  getDataSizeLimit,
  getIpCurrent,
  getPortCurrent,
} from '@/lib/api'
import { useRunStatus } from '@/hooks/use-run-status'
import { useElapsed } from '@/components/run-status-indicator'
import {
  useVisualizationStore,
  type BeamPanelPlacement,
} from '@/store/visualization-settings-store'
import { CardHolder } from '@/components/card-holder'
import { RunCard } from '@/components/overview/run-card'
import { RoiBasis, RoiCards, RoiPhoneLines, RoiPlot, useRoiReadings } from '@/components/overview/roi-cards'
import { useSaving } from '@/hooks/use-saving'
import { RunControlButtons } from '@/components/run-control-buttons'
import { DAQState } from '@/components/daq-state'
import dynamic from 'next/dynamic'
import { TabLoading } from '@/components/ui/tab-loading'

// The beam chart (recharts) arrives after the status cards and the run
// controls, which are what has to be on screen first.
import { useCurrentInUse, useCurrentModuleType } from '@/hooks/use-current-module'
const BeamControlPanel = dynamic(
  () => import('@/components/beam-control-panel').then((m) => m.BeamControlPanel),
  { ssr: false, loading: TabLoading },
)
import { RecentRuns } from '@/components/recent-runs'
import { SlowControlCard } from '@/components/slow-control/overview-card'
import { RecentLogEntries } from '@/components/logbook/recent-entries'
import { AlertingStatusStrip } from '@/components/alerting-status-strip'
import { DriverNotices } from '@/components/driver-notices'
import { cn } from '@/lib/utils'

/**
 * The overview, top to bottom:
 *   faults that need an action, then the quiet advisories
 *   the status cards: the run (state, time, Save), the boards (a failed board
 *     pinned above them), the picoammeter, the ROIs, the monitored readings
 *   the run panel (the next run's fields, Start or Stop) with the recent runs
 *     under it; beside them the beam current
 *   the logbook
 * On a phone the same blocks are one column, ordered by the run state.
 */
export function RunControl() {
  const { toast } = useToast()
  // Run state, start time and run number come from the app's one run-status
  // poller (hooks/use-run-status.ts): the overview, the header, the run bar and
  // /alerts all read the same values.
  const runStatus = useRunStatus()
  const isRunning = runStatus.isRunning
  const startTime = runStatus.startTime
  const runNumber = runStatus.runNumber
  const timer = useElapsed(isRunning, startTime)
  const setRunNumberState = runStatus.setRunNumber
  const setIsRunning = runStatus.setIsRunning
  const setStartTime = runStatus.setStartTime
  const settings = useVisualizationStore((state) => state.settings)
  const updateVisualizationSettings = useVisualizationStore((state) => state.updateSettings)
  // Not for an experiment that measures no beam current (Settings → Current module).
  const currentEnabled = settings.currentEnabled !== false && useCurrentModuleType() !== 'none'
  // Nor while no meter has answered: an empty panel of dashes says nothing.
  const currentInUse = useCurrentInUse()
  const beamVisible = currentEnabled && currentInUse && settings.showCurrent !== false
  const beamPlacement = settings.beamPanelPlacement ?? 'beside-controls'
  const besideBeam = beamVisible && beamPlacement === 'beside-controls'
  const [settingsOpen, setSettingsOpen] = useState(false)

  const saving = useSaving(isRunning, timer)
  const saveData = saving.saveData
  const roi = useRoiReadings(isRunning, runNumber, timer)

  const [limitFileSize, setLimitFileSize] = useState(false)
  const [fileSizeLimit, setFileSizeLimit] = useState("")

  // TetrAMM connection state
  const [ipCurrent, setIpCurrent] = useState<string>('')
  const [portCurrent, setPortCurrent] = useState<string>('')

  useEffect(() => {
    fetchInitialData()
  }, [])

  const fetchInitialData = async () => {
    try {
      const [limitFileSizeStatus, fileSizeLimitData, ipCurrentData, portCurrentData] = await Promise.all([
        getLimitDataSize(),
        getDataSizeLimit(),
        getIpCurrent(),
        getPortCurrent(),
      ])
      setLimitFileSize(limitFileSizeStatus)
      setFileSizeLimit(fileSizeLimitData.toString())
      setIpCurrent(ipCurrentData)
      setPortCurrent(portCurrentData)
    } catch (error) {
      console.error('Failed to fetch initial data:', error)
      toast({ title: "Run state not loaded", variant: "destructive" })
    }
  }

  const setBeamPlacement = (placement: BeamPanelPlacement) => {
    updateVisualizationSettings({ beamPanelPlacement: placement })
  }

  const beamSlot = (
    placement: BeamPanelPlacement,
    className?: string,
  ) => beamVisible && beamPlacement === placement ? (
    // Phones: right after the run panel, wherever it sits on a desktop;
    // during a run, first.
    <div className={cn('h-full min-h-0 min-w-0', isRunning ? 'max-md:order-2' : 'max-md:order-3', className)}>
      <BeamControlPanel
        placement={beamPlacement}
        onPlacementChange={setBeamPlacement}
      />
    </div>
  ) : null

  return (
    <div className="flex flex-col bg-background text-foreground">
      {/* Phones (below md): the wrappers below are display: contents, so
          their blocks are ordered in this one column — stopped, the run panel
          first; running, the beam, then the boards, then the run panel (the
          run bar at the bottom of the screen has Stop). */}
      <div className="flex flex-1 flex-col gap-4 py-2 md:p-2">
        <AlertingStatusStrip />
        <DriverNotices />

        {beamSlot('top')}

        {/* The status cards; the beam beside them when placed there. */}
        <div className={cn(
          'grid items-stretch gap-4 max-md:contents',
          beamPlacement === 'status' && beamVisible && 'xl:grid-cols-[minmax(0,3fr)_minmax(26rem,2fr)]',
        )}>
          <div className="min-w-0 max-md:order-1">
            <CardHolder
              isRunning={isRunning}
              expandForBeam={beamPlacement === 'status' && beamVisible}
              lead={
                <RunCard runNumber={runNumber} isRunning={isRunning} elapsed={timer} saving={saving}
                         onRunNumberChange={setRunNumberState} />
              }
              extra={settings.showROIs ? <RoiCards roi={roi} /> : null}
              phoneLines={settings.showROIs ? <RoiPhoneLines roi={roi} /> : null}
              note={settings.showROIs ? <RoiBasis roi={roi} /> : null}
              below={settings.showROIs ? <RoiPlot roi={roi} /> : null}
            />
          </div>
          {beamSlot('status')}
        </div>

        {beamSlot('below-status')}

        <div className={cn(
          'grid items-stretch gap-4 max-md:contents',
          beamPlacement === 'beside-controls' && beamVisible && 'xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]',
        )}>
          {/* Beside the beam (xl): the column is as tall as the row, and the
              recent runs take what the run panel leaves, as many as fit. */}
          <div className={cn('grid min-w-0 content-start gap-4 max-md:contents',
            besideBeam && 'xl:flex xl:flex-col')}>
          <div className={cn('min-w-0', isRunning ? 'max-md:order-3' : 'max-md:order-2')}>
            <RunControlButtons
              elapsed={timer}
              saveData={saveData}
              onSaveDataChange={saving.setSaveData}
              saving={saving}
              limitFileSize={limitFileSize}
              fileSizeLimit={fileSizeLimit}
              runNumber={runNumber}
              isRunning={isRunning}
              ipCurrent={ipCurrent}
              portCurrent={portCurrent}
              onStartTimeChange={setStartTime}
              onIsRunningChange={setIsRunning}
              onRunNumberChange={setRunNumberState}
              onOpenSettings={() => setSettingsOpen(true)}
            />
          </div>
          {/* Each recent run one click from its Logbook page. */}
          <div className={cn('min-w-0 max-md:order-5', besideBeam && 'xl:flex xl:flex-1 xl:basis-0 xl:flex-col')}>
            <RecentRuns fill={besideBeam} />
          </div>
          </div>
          {beamSlot('beside-controls', 'h-full')}
        </div>

        {/* Gauges and pumps (Slow control); nothing when there are none. */}
        <div className="min-w-0 max-md:order-5 empty:hidden"><SlowControlCard /></div>

        {/* The last entries of the logbook, with the quick entry box. */}
        <div className="min-w-0 max-md:order-6">
          <RecentLogEntries />
        </div>
      </div>

      <DAQState
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        limitFileSize={limitFileSize}
        fileSizeLimit={fileSizeLimit}
        ipCurrent={ipCurrent}
        portCurrent={portCurrent}
        isRunning={isRunning}
        onLimitFileSizeChange={setLimitFileSize}
        onFileSizeLimitChange={setFileSizeLimit}
        onIpCurrentChange={setIpCurrent}
        onPortCurrentChange={setPortCurrent}
      />
    </div>
  )
}
