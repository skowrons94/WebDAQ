'use client'

import {
  useState,
  useEffect,
  useRef,
  type CSSProperties,
} from 'react'
import { useToast } from '@/components/ui/use-toast'
import {
  getSaveData,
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
import { RoiTable } from '@/components/roi-table'
import { RunControlButtons } from '@/components/run-control-buttons'
import { DAQState } from '@/components/daq-state'
import dynamic from 'next/dynamic'
import { TabLoading } from '@/components/ui/tab-loading'

// The beam chart (recharts) arrives after the status cards and the run
// controls, which are what has to be on screen first.
import { useCurrentModuleType } from '@/hooks/use-current-module'
const BeamControlPanel = dynamic(
  () => import('@/components/beam-control-panel').then((m) => m.BeamControlPanel),
  { ssr: false, loading: TabLoading },
)
import { RecentRuns } from '@/components/recent-runs'
import { RecentLogEntries } from '@/components/logbook/recent-entries'
import { AlertingStatusStrip } from '@/components/alerting-status-strip'
import { DriverNotices } from '@/components/driver-notices'
import { cn } from '@/lib/utils'

/**
 * The overview, top to bottom (plan: "Desktop pilot"):
 *   faults that need an action, then the quiet advisories
 *   the run: which run, its state and time; raw-data saving and the one
 *     action; beside it the beam current trend
 *   (beside the beam, under the run: the recent runs, so the column does not
 *   end in empty space while a run is going)
 *   boards and monitored readings (a failed board pinned above them)
 *   ROI integrals, under the run they belong to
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
  const beamVisible = currentEnabled && settings.showCurrent !== false
  const beamPlacement = settings.beamPanelPlacement ?? 'beside-controls'
  const statusPanelRef = useRef<HTMLDivElement>(null)
  const [statusPanelRenderedHeight, setStatusPanelRenderedHeight] = useState<number | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)

  // Core DAQ state
  const [saveData, setSaveDataState] = useState(false)
  const [limitFileSize, setLimitFileSize] = useState(false)
  const [fileSizeLimit, setFileSizeLimit] = useState("")

  // TetrAMM connection state
  const [ipCurrent, setIpCurrent] = useState<string>('')
  const [portCurrent, setPortCurrent] = useState<string>('')

  useEffect(() => {
    fetchInitialData()
  }, [])

  useEffect(() => {
    const node = statusPanelRef.current
    if (!node || typeof ResizeObserver === 'undefined') return
    const updateHeight = () => setStatusPanelRenderedHeight(node.getBoundingClientRect().height)
    updateHeight()
    const observer = new ResizeObserver(updateHeight)
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  const fetchInitialData = async () => {
    try {
      const [saveDataStatus, limitFileSizeStatus, fileSizeLimitData, ipCurrentData, portCurrentData] = await Promise.all([
        getSaveData(),
        getLimitDataSize(),
        getDataSizeLimit(),
        getIpCurrent(),
        getPortCurrent(),
      ])
      setSaveDataState(saveDataStatus)
      setLimitFileSize(limitFileSizeStatus)
      setFileSizeLimit(fileSizeLimitData.toString())
      setIpCurrent(ipCurrentData)
      setPortCurrent(portCurrentData)
    } catch (error) {
      console.error('Failed to fetch initial data:', error)
      toast({
        title: "Error",
        description: "Failed to fetch initial data. Please try again.",
        variant: "destructive",
      })
    }
  }

  const setBeamPlacement = (placement: BeamPanelPlacement) => {
    updateVisualizationSettings({ beamPanelPlacement: placement })
  }

  const beamSlot = (
    placement: BeamPanelPlacement,
    className?: string,
    style?: CSSProperties,
  ) => beamVisible && beamPlacement === placement ? (
    // Phones: right after the run panel, wherever it sits on a desktop;
    // during a run, first.
    <div style={style} className={cn('h-full min-h-0 min-w-0', isRunning ? 'max-md:order-1' : 'max-md:order-2', className)}>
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

        <div className={cn(
          'grid items-stretch gap-4 max-md:contents',
          beamPlacement === 'beside-controls' && beamVisible && 'xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]',
        )}>
          <div className={cn('grid min-w-0 content-start gap-4 max-md:contents')}>
          <div className={cn('min-w-0', isRunning ? 'max-md:order-3' : 'max-md:order-1')}>
            <RunControlButtons
              elapsed={timer}
              saveData={saveData}
              onSaveDataChange={setSaveDataState}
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
          <div className="min-w-0 max-md:order-5">
            <RecentRuns />
          </div>
          </div>
          {beamSlot('beside-controls', 'h-full')}
        </div>

        <div className={cn(
          'grid items-start gap-4 max-md:contents',
          beamPlacement === 'status' && 'xl:grid-cols-[minmax(0,3fr)_minmax(26rem,2fr)]',
        )}>
          <div ref={statusPanelRef} className={cn('min-w-0', isRunning ? 'max-md:order-2' : 'max-md:order-3')}>
            <CardHolder
              isRunning={isRunning}
              expandForBeam={beamPlacement === 'status'}
            />
          </div>
          {/* Matched to the status panel only where the two sit side by side
              (xl); stacked, the beam card keeps its own height. */}
          {beamSlot(
            'status',
            'xl:h-[var(--beam-panel-h)]',
            beamPlacement === 'status' && statusPanelRenderedHeight !== null
              ? ({ '--beam-panel-h': `${statusPanelRenderedHeight}px` } as CSSProperties)
              : undefined,
          )}
        </div>

        {beamSlot('below-status')}

        {settings.showROIs && (
          <div className="min-w-0 max-md:order-4">
            <RoiTable isRunning={isRunning} runNumber={runNumber} elapsed={timer} />
          </div>
        )}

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
