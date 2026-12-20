"use client"

import { ConfirmAction } from '@/components/ui/confirm-action'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import Link from "next/link"
import { useState, useEffect, useMemo, useRef, useCallback } from "react"
import { isCaen, offersPsd, type DriverBoard } from "@/lib/daq-drivers"
import { getBoardsWithDrivers, getCalibStatus, getCoincLive, getExperimentStats, getHistogramLive, getRebinFactor, setRebinFactor, type CalibStatus } from "@/lib/api"
import { CalibrationDialog } from "@/components/calibration-dialog"
import {
  DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel,
  DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { useRunStatus } from "@/hooks/use-run-status"
import { pickChannel, type ChannelRates } from "@/components/tuner/use-channel-rates"
// The dashboard's configuration lives on the DAQ server (conf/histograms.json).
// These are the only definitions of ROI and HistogramConfig — see
// lib/histogram-config.ts for why there used to be three.
import {
  type DashboardSettings,
  type HistogramConfig,
  type ROI,
  roiKey,
} from "@/lib/histogram-config"
import useHistogramStore, { setSettingsLocalOnly } from "@/store/histogram-store"
import { useAccount } from "@/hooks/use-account"
import { allViewsInclude, leftOutMark, spectrumQuery, type EventChoice, type EventKey } from "@/lib/event-classes"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { useToast } from "@/components/ui/use-toast"
import { loadJSROOT } from "@/lib/load-jsroot"
import { plotHex, seriesOption } from "@/lib/jsroot-style"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Button } from "@/components/ui/button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { LogScaleToggle } from "@/components/ui/log-scale-toggle"
import { useTheme } from "next-themes"
import { Settings, Grid2X2, Rows2, Plus, RotateCcw, Edit, Trash2, Save, Eye, EyeOff, Crosshair, Maximize2, Minimize2, GripVertical, ZoomIn, ListChecks, Scan, AlertTriangle, Ruler, MoreHorizontal, SlidersHorizontal } from "lucide-react"
import { boardLabel, channelLabel } from "@/lib/board-label"
import { formatHz } from "@/lib/format-rate"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogClose } from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Checkbox } from "@/components/ui/checkbox"
import { Slider } from "@/components/ui/slider"
import {
  DndContext, 
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  DragEndEvent,
} from '@dnd-kit/core'
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable'
import {
  useSortable,
} from '@dnd-kit/sortable'
import {CSS} from '@dnd-kit/utilities'

type ChannelStats = ChannelRates & { trigger?: number; energyWarning?: string }

// One rate format on every page (lib/format-rate.ts).
const formatRate = (v: number | undefined) => formatHz(v)

/** One labelled number of the stats line on top of a histogram. */
function Stat({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <span className="inline-flex items-baseline gap-1 whitespace-nowrap">
      <span className="text-muted-foreground">{label}</span>
      <span className={`font-mono tabular-nums ${warn ? "text-amber-600 dark:text-amber-400" : ""}`}>{value}</span>
    </span>
  )
}

/**
 * Maestro-style ROI marking: over the plot while marking is on, a drag shades
 * the range and, on release, hands its two ends (in client pixels) over to be
 * turned into an ROI. JSROOT never sees the drag, so nothing zooms.
 */
function ROIMarker({ onMark, frame }: {
  onMark: (fromPx: number, toPx: number) => void
  /** The plot frame (inside the axes) in client pixels, or null if not drawn. */
  frame: () => DOMRect | null
}) {
  const [drag, setDrag] = useState<{ start: number; now: number; f: DOMRect } | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const clamp = (x: number, f: DOMRect) => Math.min(f.right, Math.max(f.left, x))
  const origin = () => box.current?.getBoundingClientRect() ?? new DOMRect()
  return (
    <div
      ref={box}
      className="absolute inset-0 z-20 cursor-crosshair touch-none"
      title="Drag across a peak to mark an ROI"
      onPointerDown={(e) => {
        const f = frame()
        // Only a drag that starts inside the plot frame marks anything.
        if (!f || e.clientX < f.left || e.clientX > f.right || e.clientY < f.top || e.clientY > f.bottom) return
        e.currentTarget.setPointerCapture(e.pointerId)
        setDrag({ start: e.clientX, now: e.clientX, f })
      }}
      onPointerMove={(e) => { if (drag) setDrag({ ...drag, now: clamp(e.clientX, drag.f) }) }}
      onPointerUp={(e) => {
        if (drag) {
          const end = clamp(e.clientX, drag.f)
          if (Math.abs(end - drag.start) > 3) onMark(drag.start, end)
        }
        setDrag(null)
      }}
      onPointerCancel={() => setDrag(null)}
    >
      {drag && (
        // Shaded over the plot region only, between the axes.
        <div className="pointer-events-none absolute border-x border-primary bg-primary/15"
             style={{
               left: Math.min(drag.start, drag.now) - origin().left,
               width: Math.abs(drag.now - drag.start),
               top: drag.f.top - origin().top,
               height: drag.f.height,
             }} />
      )}
    </div>
  )
}

// Sortable Histogram Card Component
const SortableHistogramCard = ({
  config, title, caenRegisters, roiIntegrals, stats, counts, unavailable, emptyReason, running, expanded, calibrated, markingROIs, onMarkROI, frameRect,
  onAddROI, onROIFromView, onCalibrate, onResetZoom, onEditHistogram, onEditROI, onToggleExpand, onHide,
  onZoomToROI, onToggleROI, dashboardSettings, getHistogramSize, histogramRefs, splitsEvents, onEventChoice,
}: {
  config: HistogramConfig
  /** The board's spectra can leave pile-up and saturated events out. */
  splitsEvents: boolean
  onEventChoice: (id: string, choice: Partial<EventChoice>) => void
  /** What the header calls it: the custom label, or "V1725S 0 · ch 3". */
  title: string
  /** A CAEN board: its energy-scale warning can be fixed in the register editor. */
  caenRegisters: boolean
  /** Energy-calibrated channel (axis in keV); undefined while unknown. */
  calibrated: boolean | undefined
  /** ROI marking mode: a drag across the plot marks an ROI instead of zooming. */
  markingROIs: boolean
  onMarkROI: (id: string, fromPx: number, toPx: number, plot: HTMLDivElement) => void
  frameRect: (id: string) => DOMRect | null
  onCalibrate: (config: HistogramConfig) => void
  onResetZoom: (id: string) => void
  roiIntegrals: { [key: string]: number }
  stats: ChannelStats | null
  counts: number | undefined
  /** The last read of this spectrum failed: why (not the same as a spectrum with no counts). */
  unavailable: string | undefined
  /** Why the spectrum is empty, as the server says it ("No counts yet on channel 2"). */
  emptyReason?: string
  running: boolean
  expanded: boolean
  onAddROI: (id: string) => void
  onROIFromView: (id: string) => void
  onEditHistogram: (config: HistogramConfig) => void
  onEditROI: (histogramId: string, roi: ROI) => void
  onToggleExpand: (id: string) => void
  onHide: (id: string) => void
  onZoomToROI: (histogramId: string, roi: ROI) => void
  onToggleROI: (histogramId: string, roi: ROI) => void
  dashboardSettings: DashboardSettings
  getHistogramSize: (size: "small" | "medium" | "large") => string
  histogramRefs: React.MutableRefObject<{ [key: string]: HTMLDivElement | null }>
}) => {
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({id: config.id, disabled: expanded})

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  }
  const pileupShare = stats && stats.event > 0 ? stats.pileup / stats.event : 0
  const leftOut = leftOutMark(config, splitsEvents)

  return (
    <Card ref={setNodeRef} style={style}
          className={`relative ${isDragging ? 'z-50' : ''} ${expanded ? 'md:col-span-2 lg:col-span-full' : ''}`}>
      {/* Title and actions share the top row; what the channel is doing goes
          underneath at full width, so on a phone neither squeezes the other.
          Only Enlarge stays beside the title, at every width: the five
          buttons that used to be there cut the title down to "Board 0 …" in
          a three-column grid. The rest is in the menu. */}
      <CardHeader className="space-y-1 p-3 pb-2">
        <div className="flex items-start justify-between gap-1">
          <CardTitle className="flex min-w-0 items-center gap-1.5 text-base font-semibold leading-tight">
            {!expanded && (
              <span
                {...attributes}
                {...listeners}
                className="shrink-0 cursor-grab active:cursor-grabbing rounded p-0.5 text-muted-foreground hover:bg-muted"
                title="Drag to reorder"
              >
                <GripVertical className="h-4 w-4" />
              </span>
            )}
            <span className="line-clamp-2 min-w-0 break-words" title={title}>{title}</span>
            {calibrated !== undefined && (
              // The badge is small to look at but its hit area is not: the
              // ::before reaches 32 px high (and some width) around it, so a
              // finger finds it on a phone.
              <button type="button" onClick={() => onCalibrate(config)}
                      className={`relative shrink-0 rounded px-1.5 py-1 text-[11px] font-medium leading-none before:absolute before:-inset-x-1.5 before:-inset-y-2 before:content-[''] ${calibrated
                        ? "bg-success/10 text-success" : "bg-muted text-muted-foreground"}`}
                      title={calibrated ? "Energy calibrated: the axis is in keV. Click to change" : "Not calibrated: the axis is in ADC channels. Click to calibrate"}
                      aria-label={calibrated ? `Energy calibration of ${title} (keV)` : `Calibrate ${title} (axis in ADC channels)`}>
                {calibrated ? "keV" : "ADC"}
              </button>
            )}
            {leftOut && (
              <span className="shrink-0 rounded-sm bg-muted px-1.5 py-1 text-[11px] font-medium leading-none text-muted-foreground">
                {leftOut}
              </span>
            )}
          </CardTitle>
          <div className="-mr-1 -mt-1 flex shrink-0 items-center">
            <Button variant="ghost" size="icon" className="h-9 w-9 sm:h-8 sm:w-8" onClick={() => onToggleExpand(config.id)}
                    title={expanded ? "Back to the grid" : "Enlarge, with the ROI table"}
                    aria-label={expanded ? `Shrink ${title}` : `Enlarge ${title}`}>
              {expanded ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" className="h-9 w-9 sm:h-8 sm:w-8" title="More" aria-label={`More for ${title}`}>
                  <MoreHorizontal className="h-4 w-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {!config.coinc?.sum && (
                  <DropdownMenuItem onClick={() => onCalibrate(config)}><Ruler className="mr-2 h-4 w-4" />Energy calibration</DropdownMenuItem>
                )}
                <DropdownMenuItem onClick={() => onROIFromView(config.id)}><Crosshair className="mr-2 h-4 w-4" />ROI from the view</DropdownMenuItem>
                <DropdownMenuItem onClick={() => onResetZoom(config.id)}><RotateCcw className="mr-2 h-4 w-4" />Reset this plot</DropdownMenuItem>
                {/* A gate's spectrum follows its gate: changed on the Coincidences page. */}
                {!config.coinc && (
                  <>
                    <DropdownMenuItem onClick={() => onEditHistogram(config)}><Edit className="mr-2 h-4 w-4" />Edit</DropdownMenuItem>
                    <DropdownMenuItem onClick={() => onHide(config.id)}><EyeOff className="mr-2 h-4 w-4" />Hide</DropdownMenuItem>
                  </>
                )}
                {/* For the whole run so far: the server keeps these events apart. */}
                {splitsEvents && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuCheckboxItem checked={config.includePileup !== false}
                      onCheckedChange={(v) => onEventChoice(config.id, { includePileup: v === true })}>
                      Include pile-up
                    </DropdownMenuCheckboxItem>
                    <DropdownMenuCheckboxItem checked={config.includeSaturated !== false}
                      onCheckedChange={(v) => onEventChoice(config.id, { includeSaturated: v === true })}>
                      Include saturated
                    </DropdownMenuCheckboxItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
        {/* What the channel is doing, so a quiet or saturated detector shows
            without opening the run statistics. */}
        <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs">
          {running && stats ? (
            <>
              <Stat label="Rate" value={formatRate(stats.event)} />
              {stats.trigger !== undefined && <Stat label="Triggers" value={formatRate(stats.trigger)} />}
              <Stat label="Pile-up" value={formatRate(stats.pileup)} warn={pileupShare > 0.1} />
              <Stat label="Lost" value={formatRate(stats.lost)} warn={stats.lost > 0 && stats.lost >= 0.1 * stats.event} />
              {stats.satu > 0 && <Stat label="Saturated" value={formatRate(stats.satu)} warn />}
            </>
          ) : (
            config.coinc?.sum ? null
              : <span className="text-muted-foreground">{running ? "No rates for this channel" : "No run"}</span>
          )}
          <Stat label="Counts" value={counts === undefined || unavailable ? "—" : Math.round(counts).toLocaleString()} />
        </div>
        {emptyReason && !unavailable && (
          <p className="text-xs text-muted-foreground">
            {/* Spectra live in memory: after a restart or an experiment switch
                the last run's are only in its files. */}
            {!running && emptyReason.startsWith("No data yet")
              ? "No spectra since the server started. Earlier runs' data are in their files."
              : emptyReason}
          </p>
        )}
        {running && stats?.energyWarning && (
          <p className="flex items-start gap-1 text-xs text-warning" role="status">
            <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
            <span>
              {stats.energyWarning}
              {/* A PHA energy scale out of range is worked out in DAQ settings. */}
              {caenRegisters && /Trapezoid Rescaling/.test(stats.energyWarning) && (
                <>
                  {" "}
                  <Link href={`/DAQ?trapezoid=${encodeURIComponent(config.boardId)}:${config.channel}`}
                        className="font-medium underline underline-offset-2">
                    Fix it
                  </Link>
                </>
              )}
            </span>
          </p>
        )}
      </CardHeader>

      <CardContent className="p-3 pt-0">
        {/* Chart with ROI legend overlay so card height is independent of ROI count */}
        <div className="relative w-full">
          {/* The plot and what sits on it; on a phone the ROI legend follows below. */}
          <div className="relative">
          <div
            ref={(el) => {
              histogramRefs.current[config.id] = el
            }}
            data-hist-id={config.id}
            className={`w-full ${expanded ? "h-[70vh]" : `${getHistogramSize(config.size)} max-md:h-auto max-md:aspect-[4/3]`} rounded-sm border`}
          />
          {/* One click back from a zoom that went wrong. In the corner under
              the y numbers and left of the x numbers, which the plot style
              keeps empty (58 × 40 px margins), so it covers no label, no
              exponent and no ROI legend, on a phone as on a desktop. */}
          <Button variant="outline" size="icon" onClick={() => onResetZoom(config.id)}
                  className="absolute bottom-1.5 left-1.5 z-10 h-7 w-7 bg-card/80 backdrop-blur-sm"
                  title="Reset this plot" aria-label={`Reset the zoom of ${title}`}>
            <RotateCcw className="h-3.5 w-3.5" />
          </Button>
          {/* No spectrum could be read: said on the plot, so an empty frame
              is never taken for a channel that counted nothing. */}
          {unavailable && (
            <p role="status" className="absolute inset-x-2 top-2 z-10 rounded-sm border border-warning/50 bg-card/95 px-2 py-1 text-xs text-warning">
              Spectrum unavailable: {unavailable}
            </p>
          )}
          {markingROIs && (
            <ROIMarker frame={() => frameRect(config.id)} onMark={(from, to) => {
              const plot = histogramRefs.current[config.id]
              if (plot) onMarkROI(config.id, from, to, plot)
            }} />
          )}
          </div>

          {!expanded && dashboardSettings.showROIs && config.rois.filter((r) => r.enabled).length > 0 && (
            <div className="pointer-events-none absolute top-2 left-2 right-2 z-10 flex justify-end max-md:static max-md:mt-1.5 max-md:justify-start">
              {/* On a phone under the plot, not over half of it. */}
              <div className="pointer-events-auto max-h-[60%] overflow-y-auto rounded-md border border-border/40 bg-background/85 backdrop-blur-sm px-2 py-1.5 shadow-sm text-xs space-y-0.5 max-w-[60%] max-md:max-h-none max-md:max-w-full max-md:w-full">
                {config.rois
                  .filter((r) => r.enabled)
                  .map((roi) => {
                    // Undefined until the server first answers: "…", not a
                    // 0 that looks like an empty peak for several seconds.
                    const value = roiIntegrals[roiKey(config.id, roi.id)]
                    return (
                      <button
                        key={roi.id}
                        type="button"
                        onClick={() => onEditROI(config.id, roi)}
                        className="flex w-full min-h-7 items-center gap-2 rounded px-1 py-1 hover:bg-muted/60 transition-colors text-left max-md:min-h-8"
                        title={`Edit ${roi.name} (range ${roi.low}–${roi.high})`}
                      >
                        <span
                          className="inline-block h-2.5 w-2.5 rounded-sm shrink-0"
                          style={{ backgroundColor: roi.color }}
                        />
                        <span className="font-medium truncate">{roi.name}</span>
                        {dashboardSettings.showIntegrals && (
                          <span className="ml-auto font-mono tabular-nums text-muted-foreground">
                            {value === undefined ? "…" : value.toFixed(0)}
                          </span>
                        )}
                      </button>
                    )
                  })}
              </div>
            </div>
          )}
        </div>

        {/* Enlarged: every ROI of this histogram, to read, zoom to, switch off or edit. */}
        {expanded && (
          <div className="mt-3">
            <div className="flex items-center justify-between mb-2">
              <h4 className="text-sm font-semibold">Regions of interest</h4>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={() => onROIFromView(config.id)}>
                  <Crosshair className="h-4 w-4 mr-1.5" />From the view
                </Button>
                <Button variant="outline" size="sm" onClick={() => onAddROI(config.id)}>
                  <Plus className="h-4 w-4 mr-1.5" />By range
                </Button>
              </div>
            </div>
            {config.rois.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                No ROI yet. Zoom on a peak (drag along the x axis) and use “From the view”.
              </p>
            ) : (
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-muted-foreground">
                    <th className="text-left py-1.5 font-medium">Name</th>
                    <th className="text-right py-1.5 font-medium">Range</th>
                    <th className="text-right py-1.5 font-medium">Counts</th>
                    <th className="py-1.5" />
                  </tr>
                </thead>
                <tbody>
                  {config.rois.map((roi) => (
                    <tr key={roi.id} className={`border-b last:border-0 ${roi.enabled ? "" : "text-muted-foreground"}`}>
                      <td className="py-1.5">
                        <span className="inline-flex items-center gap-2">
                          <span className="inline-block h-3 w-3 rounded-sm" style={{ backgroundColor: roi.color }} />
                          {roi.name}
                        </span>
                      </td>
                      <td className="py-1.5 text-right font-mono tabular-nums">{roi.low} – {roi.high}</td>
                      <td className="py-1.5 text-right font-mono tabular-nums">
                        {roi.enabled ? (roiIntegrals[roiKey(config.id, roi.id)]?.toFixed(0) ?? "…") : "off"}
                      </td>
                      <td className="py-1.5 text-right whitespace-nowrap">
                        <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => onZoomToROI(config.id, roi)}
                                title="Zoom to this ROI" aria-label={`Zoom to ${roi.name}`}>
                          <ZoomIn className="h-3.5 w-3.5" />
                        </Button>
                        <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => onToggleROI(config.id, roi)}
                                title={roi.enabled ? "Switch off" : "Switch on"} aria-label={`${roi.enabled ? "Switch off" : "Switch on"} ${roi.name}`}>
                          {roi.enabled ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                        </Button>
                        <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => onEditROI(config.id, roi)}
                                title="Edit" aria-label={`Edit ${roi.name}`}>
                          <Edit className="h-3.5 w-3.5" />
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

/**
 * Every channel of every board, as chips: one click shows or hides its
 * histogram, so a full board is two clicks instead of sixteen dialogs. During a
 * run each chip carries the channel's rate, which tells which inputs are alive.
 */
function ChannelBrowser({ boards, histograms, statsFor, running, onToggle, onBoard }: {
  boards: BoardData[]
  histograms: HistogramConfig[]
  statsFor: (boardId: string, channel: number) => ChannelStats | null
  running: boolean
  onToggle: (boardId: string, channel: number) => void
  onBoard: (boardId: string, show: boolean) => void
}) {
  if (boards.length === 0) return null
  return (
    <Card className="mb-4">
      <CardContent className="p-3 space-y-3">
        {boards.map((board) => {
          const n = Number(board.chan) || 0
          return (
            <div key={board.id} className="flex flex-col gap-2 sm:flex-row sm:items-start">
              <div className="flex items-center gap-2 sm:w-56 sm:shrink-0">
                <span className="text-sm font-medium truncate">{boardLabel(board)}</span>
                <Button variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={() => onBoard(board.id, true)}>All</Button>
                <Button variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={() => onBoard(board.id, false)}>None</Button>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {Array.from({ length: n }, (_, ch) => {
                  const shown = histograms.some((h) => h.boardId === board.id && h.channel === ch && h.visible)
                  const st = running ? statsFor(board.id, ch) : null
                  const alive = !!st && st.event > 0
                  return (
                    <button
                      key={ch}
                      type="button"
                      onClick={() => onToggle(board.id, ch)}
                      aria-pressed={shown}
                      title={`${shown ? "Hide" : "Show"} board ${board.id} channel ${ch}`}
                      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs transition-colors ${
                        shown ? "border-primary bg-primary text-primary-foreground" : "bg-background hover:bg-muted"
                      }`}
                    >
                      <span className={`h-1.5 w-1.5 rounded-full ${alive ? "bg-green-500" : "bg-muted-foreground/40"}`} />
                      Ch {ch}
                      {st && <span className="font-mono tabular-nums opacity-80">{formatRate(st.event)}</span>}
                    </button>
                  )
                })}
              </div>
            </div>
          )
        })}
      </CardContent>
    </Card>
  )
}

// Types
type BoardData = {
  id: string
  name: string
  vme: string
  link_type: string
  link_num: string
  dpp: string
  chan: string
} & DriverBoard

// ROOT color palette presets. The hex values are the exact ones convertColorToRoot
// recognizes — keeping the picker locked to this list guarantees ROI overlays render
// in the right ROOT color (otherwise the converter falls back to red).
const ROOT_COLOR_PRESETS: { hex: string; name: string; index: number }[] = [
  { hex: "#ff0000", name: "Red", index: 2 },
  { hex: "#0000ff", name: "Blue", index: 4 },
  { hex: "#00ff00", name: "Green", index: 3 },
  { hex: "#ff7f00", name: "Orange", index: 8 },
  { hex: "#7f00ff", name: "Violet", index: 9 },
  { hex: "#ffff00", name: "Yellow", index: 5 },
  { hex: "#ff00ff", name: "Magenta", index: 6 },
  { hex: "#00ffff", name: "Cyan", index: 7 },
  { hex: "#800000", name: "Maroon", index: 12 },
  { hex: "#008000", name: "Dark Green", index: 13 },
  { hex: "#000080", name: "Navy", index: 14 },
  { hex: "#7f7f00", name: "Olive", index: 15 },
  { hex: "#007f7f", name: "Teal", index: 16 },
  { hex: "#800080", name: "Purple", index: 17 },
  { hex: "#7f7f7f", name: "Gray", index: 10 },
  { hex: "#000000", name: "Black", index: 1 },
]
// A new ROI's colour: not the spectrum's blue (ROOT 4) or the navy close to it,
// where the ROI would not show.
const NEW_ROI_COLORS = ROOT_COLOR_PRESETS.filter((c) => c.index !== 4 && c.index !== 14)

type HistogramDialogProps = {
  isOpen: boolean
  onClose: () => void
  histogram: HistogramConfig | null
  /** The id is absent when creating: the server assigns it. */
  onSave: (config: Partial<HistogramConfig> & { id?: string }) => void
  onDelete?: (id: string) => void
  boards: BoardData[]
}

type ROIDialogProps = {
  isOpen: boolean
  onClose: () => void
  histogramId: string
  roi: ROI | null
  /** The id is absent when creating: the server assigns it. */
  onSave: (histogramId: string, roi: Partial<ROI> & { id?: string }) => void
  onDelete?: (histogramId: string, roiId: string) => void
  /** A new ROI starts from these: the range on screen, the plot's unit, a colour not used yet. */
  defaults?: { low: number; high: number; unit: string; color: string; name: string }
  /** The plot's unit, for an ROI being edited. */
  unit?: string
}

// ROI Management Dialog
const ROIDialog = ({ isOpen, onClose, histogramId, roi, onSave, onDelete, defaults, unit: plotUnit }: ROIDialogProps) => {
  const unit = defaults?.unit ?? plotUnit
  const [name, setName] = useState(roi?.name || "New ROI")
  const [low, setLow] = useState(String(roi?.low ?? 0))
  const [high, setHigh] = useState(String(roi?.high ?? 100))
  const [color, setColor] = useState(roi?.color || "#ff0000")
  const [enabled, setEnabled] = useState(roi?.enabled ?? true)

  useEffect(() => {
    if (roi) {
      setName(roi.name)
      setLow(String(roi.low))
      setHigh(String(roi.high))
      setColor(roi.color)
      setEnabled(roi.enabled)
    } else {
      setName(defaults?.name ?? "New ROI")
      setLow(String(defaults?.low ?? 0))
      setHigh(String(defaults?.high ?? 100))
      setColor(defaults?.color ?? "#ff0000")
      setEnabled(true)
    }
  }, [roi, defaults])

  const lo = low.trim() === '' ? NaN : Number(low)
  const hi = high.trim() === '' ? NaN : Number(high)
  const rangeProblem = !Number.isFinite(lo) || !Number.isFinite(hi) ? 'Give both edges'
    : lo === hi ? 'From and To must differ' : null

  const handleSave = () => {
    if (rangeProblem) return
    // Only the definition. Integrals and rates are measurements the server
    // reports, not fields of the stored ROI.
    onSave(histogramId, { id: roi?.id, name, low: Math.min(lo, hi), high: Math.max(lo, hi), color, enabled })
    onClose()
  }

  const handleDelete = () => {
    if (roi && onDelete) {
      onDelete(histogramId, roi.id)
      onClose()
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{roi ? "Edit ROI" : "Add an ROI"}</DialogTitle>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="flex flex-col gap-2">
            <Label htmlFor="roi-name">ROI name</Label>
            <Input id="roi-name" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div className="flex flex-col gap-2">
              <Label htmlFor="roi-low">From{unit ? ` (${unit})` : ""}</Label>
              <Input id="roi-low" type="number" value={low} onChange={(e) => setLow(e.target.value)} />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="roi-high">To{unit ? ` (${unit})` : ""}</Label>
              <Input id="roi-high" type="number" value={high} onChange={(e) => setHigh(e.target.value)} />
            </div>
          </div>
          {rangeProblem && <p className="-mt-2 text-xs text-destructive">{rangeProblem}</p>}
          <div className="flex flex-col gap-2">
            <Label>Color (ROOT palette)</Label>
            <div className="grid grid-cols-8 gap-2">
              {ROOT_COLOR_PRESETS.map((preset) => {
                const selected = color.toLowerCase() === preset.hex.toLowerCase()
                return (
                  <button
                    key={preset.hex}
                    type="button"
                    onClick={() => setColor(preset.hex)}
                    title={`${preset.name} · ROOT color ${preset.index}`}
                    aria-label={preset.name}
                    aria-pressed={selected}
                    className={`h-7 w-7 rounded-md border transition shadow-sm ${
                      selected
                        ? "ring-2 ring-offset-1 ring-foreground border-foreground"
                        : "border-border/40 hover:border-foreground/60"
                    }`}
                    style={{ backgroundColor: preset.hex }}
                  />
                )
              })}
            </div>
            <p className="text-xs text-muted-foreground font-mono">
              {ROOT_COLOR_PRESETS.find((p) => p.hex.toLowerCase() === color.toLowerCase())?.name ??
                color}
            </p>
          </div>
          <div className="flex items-center space-x-2">
            <Checkbox
              id="roi-enabled"
              checked={enabled}
              onCheckedChange={(checked) => setEnabled(checked as boolean)}
            />
            <Label htmlFor="roi-enabled">Enabled</Label>
          </div>
        </div>
        <DialogFooter>
          <div className="flex justify-between w-full">
            <div>
              {roi && onDelete && (
                <ConfirmAction
                  trigger={
                    // Quiet and on the far left, away from Save: a filled red
                    // button beside the rose Save read as a second Save.
                    <Button variant="ghost" className="px-2 text-destructive hover:bg-destructive/10 hover:text-destructive">
                      <Trash2 className="h-4 w-4 mr-2" />
                      Delete
                    </Button>
                  }
                  title={`Delete the ROI "${roi.name}"?`}
                  description={<p>The region and its integral leave this histogram and the overview cards. The spectrum is not affected.</p>}
                  confirmLabel="Delete ROI"
                  onConfirm={handleDelete}
                />
              )}
            </div>
            <div className="flex gap-2">
              <DialogClose asChild>
                <Button variant="outline">Cancel</Button>
              </DialogClose>
              <Button onClick={handleSave} disabled={!!rangeProblem} title={rangeProblem ?? undefined}>
                <Save className="h-4 w-4 mr-2" />
                Save
              </Button>
            </div>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// Histogram Configuration Dialog
const HistogramDialog = ({ isOpen, onClose, histogram, onSave, onDelete, boards }: HistogramDialogProps) => {
  const [boardId, setBoardId] = useState(histogram?.boardId || "")
  const [channel, setChannel] = useState(histogram?.channel || 0)
  const [size, setSize] = useState(histogram?.size || "medium")
  const [customLabel, setCustomLabel] = useState(histogram?.customLabel || "")
  const [visible, setVisible] = useState(histogram?.visible ?? true)

  useEffect(() => {
    if (histogram) {
      setBoardId(histogram.boardId)
      setChannel(histogram.channel)
      setSize(histogram.size)
      setCustomLabel(histogram.customLabel || "")
      setVisible(histogram.visible)
    } else {
      setBoardId("")
      setChannel(0)
      setSize("medium")
      setCustomLabel("")
      setVisible(true)
    }
  }, [histogram])

  const handleSave = () => {
    if (!boardId) return

    // Only what this dialog edits. Id, order, zoom and ROIs are the server's —
    // sending them back would let a stale dialog undo an ROI added since it opened.
    onSave({
      id: histogram?.id,
      boardId,
      channel,
      size,
      label: customLabel || channelLabel(boards.find((b) => String(b.id) === String(boardId)), channel, boardId),
      customLabel,
      visible,
    })
    onClose()
  }

  const handleDelete = () => {
    if (histogram && onDelete) {
      onDelete(histogram.id)
      onClose()
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onClose}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{histogram ? "Edit histogram" : "Add a histogram"}</DialogTitle>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="flex flex-col gap-2">
            <Label htmlFor="board-select">Board</Label>
            <Select value={boardId} onValueChange={setBoardId}>
              <SelectTrigger>
                <SelectValue placeholder="Select a board" />
              </SelectTrigger>
              <SelectContent>
                {boards.map((board) => (
                  <SelectItem key={board.id} value={board.id}>
                    {boardLabel(board)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="channel-select">Channel</Label>
            <Input
              id="channel-select"
              type="number"
              min="0"
              max={
                boards.find((b) => String(b.id) === String(boardId))?.chan
                  ? Number(boards.find((b) => String(b.id) === String(boardId))!.chan) - 1
                  : 0
              }
              value={channel}
              onChange={(e) => setChannel(Number(e.target.value))}
            />
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="size-select">Size</Label>
            <Select value={size} onValueChange={(value) => setSize(value as "small" | "medium" | "large")}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="small">Small</SelectItem>
                <SelectItem value="medium">Medium</SelectItem>
                <SelectItem value="large">Large</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="flex flex-col gap-2">
            <Label htmlFor="custom-label">Custom label</Label>
            <Input
              id="custom-label"
              value={customLabel}
              onChange={(e) => setCustomLabel(e.target.value)}
              placeholder="Enter custom label (optional)"
            />
          </div>

          <div className="flex items-center space-x-2">
            <Checkbox id="visible" checked={visible} onCheckedChange={(checked) => setVisible(checked as boolean)} />
            <Label htmlFor="visible">Visible</Label>
          </div>
        </div>
        <DialogFooter>
          <div className="flex justify-between w-full">
            <div>
              {histogram && onDelete && (
                <ConfirmAction
                  trigger={
                    // Quiet and on the far left, away from Save: a filled red
                    // button beside the rose Save read as a second Save.
                    <Button variant="ghost" className="px-2 text-destructive hover:bg-destructive/10 hover:text-destructive">
                      <Trash2 className="h-4 w-4 mr-2" />
                      Delete
                    </Button>
                  }
                  title={`Delete the histogram "${histogram.label}"?`}
                  description={<p>The plot and all its ROIs are removed from the dashboard. The data being acquired is not affected; the histogram can be added again.</p>}
                  confirmLabel="Delete histogram"
                  onConfirm={handleDelete}
                />
              )}
            </div>
            <div className="flex gap-2">
              <DialogClose asChild>
                <Button variant="outline">Cancel</Button>
              </DialogClose>
              <Button onClick={handleSave} disabled={!boardId}>
                <Save className="h-4 w-4 mr-2" />
                Save
              </Button>
            </div>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// Main Enhanced Dashboard Component
/**
 * Axis titles for a spectrum: "Energy (keV)" on a calibrated axis, "ADC channel"
 * on a raw one, and "Counts / bin". Whether the axis is calibrated is what the
 * server's calibration status says (the badge on the card), not a guess from
 * the range: an empty raw spectrum used to be labelled in keV.
 */
function labelHistogramAxes(histogram: any, showTitles: boolean, calibrated: boolean | undefined) {
  const x = histogram?.fXaxis
  const y = histogram?.fYaxis
  if (!x || !y) return
  x.fTitle = showTitles ? (x.fTitle || (calibrated ? "Energy (keV)" : "ADC channel")) : ""
  y.fTitle = showTitles ? (y.fTitle || "Counts / bin") : ""
  // Sizes, offsets and margins come from the shared plot style (lib/jsroot-style).
}

/** Sum of the bins whose centre lies in [low, high], as the ROI overlay shades them.
 *  None for a spectrum thinned to the plot width (its bins are the highest of
 *  their group, not sums): the server's integral follows at once. */
function localIntegral(histogram: any, low: number, high: number): number | null {
  const ax = histogram?.fXaxis
  if (!ax?.fNbins || !histogram.fArray || Number(histogram.fThinned) > 1) return null
  const n: number = ax.fNbins, w = (ax.fXmax - ax.fXmin) / n
  let sum = 0
  for (let i = 1; i <= n; i++) {
    const c = ax.fXmin + (i - 0.5) * w
    if (c >= low && c <= high) sum += Number(histogram.fArray[i]) || 0
  }
  return sum
}

const ZOOM_TOGETHER_KEY = 'webdaq.histograms.zoomTogether'

export default function EnhancedHistogramDashboard() {
  const [boards, setBoards] = useState<BoardData[]>([])
  const [jsrootLoaded, setJsrootLoaded] = useState(false)

  // Configuration comes from the server, through the store. Nothing about which
  // histograms exist, their ROIs or their zooms is owned by this component any
  // more — it renders them and asks the store to change them.
  const histograms = useHistogramStore((state) => state.histograms)
  const eventClasses = useHistogramStore((state) => state.eventClasses)
  const dashboardSettings = useHistogramStore((state) => state.settings)
  const storeIntegrals = useHistogramStore((state) => state.integrals)
  const configLoaded = useHistogramStore((state) => state.loaded)
  const loadConfig = useHistogramStore((state) => state.load)
  const refreshIntegrals = useHistogramStore((state) => state.refreshIntegrals)
  const histogramsRef = useRef<HistogramConfig[]>([])
  // Singles, or the spectra of the coincidence gates (made by the server).
  const [view, setView] = useState<"singles" | "coinc">("singles")

  // The card wants a plain number per ROI; `net` is gross minus background once
  // an estimator exists, and equals gross until then.
  const roiIntegrals = useMemo(() => {
    const map: { [key: string]: number } = {}
    for (const [key, result] of Object.entries(storeIntegrals)) map[key] = result.net
    return map
  }, [storeIntegrals])

  // Dialog states
  const [histogramDialogOpen, setHistogramDialogOpen] = useState(false)
  const [roiDialogOpen, setRoiDialogOpen] = useState(false)
  const [settingsDialogOpen, setSettingsDialogOpen] = useState(false)
  const [selectedHistogram, setSelectedHistogram] = useState<HistogramConfig | null>(null)
  const [selectedROI, setSelectedROI] = useState<{ histogramId: string; roi: ROI | null; defaults?: ROIDialogProps["defaults"] }>({
    histogramId: "",
    roi: null,
  })

  // JSROOT refs - proper canvas approach
  const histogramRefs = useRef<{ [key: string]: HTMLDivElement | null }>({})
  const canvasObjects = useRef<{ [key: string]: any }>({})
  const histogramPainters = useRef<{ [key: string]: any }>({})
  // The element each painter draws into. A card hidden and shown again gets a
  // new element; a painter bound to the old one must not be reused.
  const painterElements = useRef<{ [key: string]: HTMLDivElement | null }>({})
  // A zoom scheduled on a fresh painter but not applied yet: a rebuild in that
  // window carries it over instead of losing it.
  const pendingZoom = useRef<{ [key: string]: { xmin: number; xmax: number } | null }>({})
  // Channels whose add/show/hide is waiting for the server (no double adds).
  // Each channel's changes run one after the other, each deciding from the
  // state the previous one left (no double adds, and no click dropped).
  const pendingChannels = useRef<Map<string, Promise<void>>>(new Map())
  // Per-histogram serialization. Each histogram has a chain so updates run in order;
  // a queued bit collapses redundant in-flight requests, and pendingForce carries the
  // forceRebuild flag forward across coalesced calls.
  const updateChain = useRef<{ [key: string]: { promise: Promise<void>; queued: boolean } }>({})
  const pendingForce = useRef<{ [key: string]: boolean }>({})

  // Update interval ref to properly manage the interval
  const updateIntervalRef = useRef<NodeJS.Timeout | null>(null)
  const emptyReasonsRef = useRef<Record<string, string>>({})
  const [emptyReasons, setEmptyReasons] = useState<Record<string, string>>({})

  // Zoom together: this browser's choice, off unless switched on here. Not
  // the experiment's shared settings, where one person's switch moved
  // everyone's plots.
  const [zoomTogether, setZoomTogetherState] = useState(false)
  const zoomTogetherRef = useRef(false)
  useEffect(() => {
    try { const on = localStorage.getItem(ZOOM_TOGETHER_KEY) === '1'; zoomTogetherRef.current = on; setZoomTogetherState(on) } catch { /* not kept */ }
  }, [])
  const setZoomTogether = (on: boolean) => {
    zoomTogetherRef.current = on
    setZoomTogetherState(on)
    try { localStorage.setItem(ZOOM_TOGETHER_KEY, on ? '1' : '0') } catch { /* not kept */ }
  }

  // Which plots are on screen (or close to it). The others are not fetched
  // at each refresh; one scrolled into view is brought up to date at once.
  // A plot not reported yet counts as on screen.
  const onScreen = useRef<Set<string>>(new Set())
  const reported = useRef<Set<string>>(new Set())
  const plotObserver = useRef<IntersectionObserver | null>(null)
  const isOnScreen = (id: string) => !reported.current.has(id) || onScreen.current.has(id)

  // Live channel rates (one /experiment/stats poll for every card) and each
  // histogram's entry count, refreshed with the spectra.
  const running = useRunStatus((st) => st.isRunning)
  const [runStats, setRunStats] = useState<unknown>(null)
  const entriesRef = useRef<{ [id: string]: number }>({})
  const [entries, setEntries] = useState<{ [id: string]: number }>({})
  // Spectra whose last read failed, with the reason; cleared by the next good read.
  const failuresRef = useRef<{ [id: string]: string }>({})
  const [failures, setFailures] = useState<{ [id: string]: string }>({})
  const [expandedId, setExpandedId] = useState<string | null>(null)

  // A link from another view (an ROI on the Overview) names a board and
  // channel: that spectrum is shown first and large, once it is on the page.
  const linked = useDashboardTabStore((st) => st.selection)
  const setLinked = useDashboardTabStore((st) => st.setSelection)
  useEffect(() => {
    if (!linked) return
    const match = linked.histogram
      ? histograms.find((h) => h.id === linked.histogram && h.coinc?.active)
      : histograms.find((h) => !h.coinc && h.visible && h.boardId === linked.board
        && (linked.channel === undefined || h.channel === linked.channel))
    if (!match) return
    setView(match.coinc ? "coinc" : "singles")
    setExpandedId(match.id)
    setLinked(null)
  }, [linked, histograms, setLinked])
  // ROI marking mode (Maestro-like): drags mark ROIs instead of zooming.
  const [markingROIs, setMarkingROIs] = useState(false)
  // Energy calibration: which channels are calibrated, and the one being calibrated.
  const [calibStatus, setCalibStatus] = useState<CalibStatus | null>(null)
  const [calibrating, setCalibrating] = useState<HistogramConfig | null>(null)
  const refreshCalibStatus = useCallback(() => {
    getCalibStatus().then(setCalibStatus).catch(() => setCalibStatus(null))
  }, [])
  // Again when the configuration changed elsewhere: a calibration saved on
  // another page moves its channel's ROIs, and so the revision.
  const configRevision = useHistogramStore((state) => state.revision)
  useEffect(() => { refreshCalibStatus() }, [refreshCalibStatus, boards, configRevision])
  // Read when a canvas is built (the axis title), from the interval's closure.
  const calibStatusRef = useRef<CalibStatus | null>(null)
  calibStatusRef.current = calibStatus
  const [browserOpen, setBrowserOpen] = useState(true)
  // On a phone the chips of every channel are a screenful before the first
  // plot: closed there once something is shown (the empty state opens them).
  useEffect(() => {
    try { if (window.matchMedia("(max-width: 639px)").matches) setBrowserOpen(false) } catch { /* old browser */ }
  }, [])

  // Keep ref in sync so callbacks can read latest histograms without stale closures
  useEffect(() => {
    histogramsRef.current = histograms
  }, [histograms])

  const { toast } = useToast()
  // Only a known viewer is held back: while the account is still being
  // read (or could not be), an operator's controls stay usable and the
  // server refuses what is not allowed.
  const canOperate = useAccount().role !== 'viewer'
  useEffect(() => { setSettingsLocalOnly(!canOperate) }, [canOperate])
  // resolvedTheme, not theme: with the OS theme ("system") theme is neither
  // "light" nor "dark", and the canvases stayed white on a dark page.
  const { resolvedTheme: theme } = useTheme()

  // Drag and drop sensors
  const sensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  )

  // Load saved settings and histograms
  useEffect(() => {
    const initializeApp = async () => {
      // One request for the whole dashboard, instead of three cache round trips.
      await loadConfig()
      // The spy manager's rebin has to match what the stored settings say, or the
      // first integrals come back binned differently from the spectra on screen.
      // Only when it differs: opening the page must not write (and a viewer
      // may not).
      const wanted = useHistogramStore.getState().settings.rebinFactor
      getRebinFactor()
        .then((current) => (Number(current?.factor ?? current) === wanted ? null : setRebinFactor(wanted)))
        .catch((error) => console.error("Failed to apply the rebin factor:", error))
      await fetchBoardConfiguration()
    }

    initializeApp()

    loadJSROOT()
      .then(() => setJsrootLoaded(true))
      .catch((error) => {
        console.error("Failed to load JSROOT:", error)
        toast({
          title: "Error",
          description: "Failed to load JSROOT. Some features may not work correctly.",
          variant: "destructive",
        })
      })

  }, [])

  // Initialize histograms when JSROOT loads
  useEffect(() => {
    if (jsrootLoaded && histograms.length > 0) {
      histograms.forEach((config) => {
        if (!config.visible) return
        const el = histogramRefs.current[config.id]
        if (histogramPainters.current[config.id] && painterElements.current[config.id] !== el) {
          forgetPainter(config.id)
        }
        if (!histogramPainters.current[config.id]) initializeHistogram(config)
      })
    }
  }, [jsrootLoaded, histograms, view])

  // Auto-update histograms and ROI integrals. Reads from histogramsRef so ROI-integral
  // mutations don't tear down and re-create the interval each tick.
  useEffect(() => {
    if (updateIntervalRef.current) {
      clearInterval(updateIntervalRef.current)
      updateIntervalRef.current = null
    }

    // Also waits on configLoaded: ticking before the server's configuration
    // arrives would ask for the integrals of an empty dashboard.
    if (configLoaded && dashboardSettings.autoUpdate && jsrootLoaded && boards.length > 0) {
      updateIntervalRef.current = setInterval(() => {
        if (histogramsRef.current.length === 0) return
        updateAllHistograms()
      }, dashboardSettings.updateInterval)
    }

    return () => {
      if (updateIntervalRef.current) {
        clearInterval(updateIntervalRef.current)
        updateIntervalRef.current = null
      }
    }
  }, [configLoaded, jsrootLoaded, boards.length, dashboardSettings.autoUpdate, dashboardSettings.updateInterval])

  // ROIs, calibrations and histograms changed by someone else: read again
  // when the server's revision moved, not while this page has an edit open.
  const holdRef = useRef(false)
  holdRef.current = histogramDialogOpen || roiDialogOpen || settingsDialogOpen || !!calibrating
  useEffect(() => {
    if (!configLoaded) return
    const id = setInterval(() => { void useHistogramStore.getState().pickUpChanges(holdRef.current) }, 5000)
    return () => clearInterval(id)
  }, [configLoaded])

  // Rates for the stats line, at the same cadence as the spectra.
  useEffect(() => {
    if (!running) { setRunStats(null); return }
    let alive = true
    const poll = () => getExperimentStats().then((s) => { if (alive) setRunStats(s) }).catch(() => {})
    poll()
    const id = setInterval(poll, Math.max(1000, dashboardSettings.updateInterval))
    return () => { alive = false; clearInterval(id) }
  }, [running, dashboardSettings.updateInterval])

  const statsFor = useCallback((boardId: string, channel: number): ChannelStats | null => {
    const base = pickChannel(runStats, boardId, channel)
    if (!base) return null
    // An SIS3316 also reports its own internal trigger count.
    const boardsArr = Array.isArray(runStats) ? (runStats as { board_id?: unknown; channels?: { channel: number; board?: unknown; trigger_rate?: number; energy_warning?: string }[] }[]) : []
    const ch = boardsArr.flatMap((b) => (b.channels ?? []).map((c) => ({ b, c })))
      .find(({ b, c }) => c.channel === channel && String(c.board ?? b.board_id) === String(boardId))?.c
    return {
      ...base,
      trigger: typeof ch?.trigger_rate === "number" ? ch.trigger_rate : undefined,
      // The server judges whether the channel's energies are usable at all.
      energyWarning: typeof ch?.energy_warning === "string" ? ch.energy_warning : undefined,
    }
  }, [runStats])

  // An enlarged (or shrunk) card changes its canvas size: tell JSROOT, which
  // keeps the zoom, so the view survives the switch.
  const lastExpanded = useRef<string | null>(null)
  useEffect(() => {
    if (!jsrootLoaded) return
    const affected = [lastExpanded.current, expandedId].filter((id): id is string => !!id)
    lastExpanded.current = expandedId
    const t = setTimeout(() => {
      // A rebuild rather than a resize: the axis text is sized for the new
      // height. The zoom is taken from the old painter and put back.
      for (const id of affected) {
        const config = histogramsRef.current.find((h) => h.id === id)
        if (config?.visible) updateHistogramData(config, undefined, { forceRebuild: true })
      }
      Object.entries(histogramRefs.current).forEach(([id, el]) => {
        if (el && !affected.includes(id)) { try { window.JSROOT.resize(el) } catch { /* not drawn yet */ } }
      })
    }, 60)
    return () => clearTimeout(t)
  }, [expandedId, jsrootLoaded])

  // JSROOT theme and font handling
  useEffect(() => {
    if (jsrootLoaded) {
      const effectiveTheme = dashboardSettings.theme === "auto" ? theme : dashboardSettings.theme
      window.JSROOT.settings.DarkMode = effectiveTheme === "dark"
      window.JSROOT.settings.Palette = 57 // kBird
      // Fonts, sizes, margins and the rest: lib/jsroot-style.ts, for every plot.
    }
  }, [jsrootLoaded, theme, dashboardSettings.theme])

  // Redraw all visible histograms when display-affecting settings change.
  // Force a rebuild because rebin changes bin count and showROIs/showLabels
  // change the canvas primitives.
  useEffect(() => {
    if (!jsrootLoaded) return
    histogramsRef.current
      .filter((h) => h.visible)
      .forEach((config) => {
        updateHistogramData(config, undefined, { forceRebuild: true })
      })
  }, [
    jsrootLoaded,
    dashboardSettings.isLogScale,
    dashboardSettings.showROIs,
    dashboardSettings.showLabels,
    dashboardSettings.showIntegrals,
    dashboardSettings.rebinFactor,
    // A theme change redraws: JSROOT's DarkMode and the series colour are
    // read when a canvas is built.
    theme,
    dashboardSettings.theme,
  ])

  // Initialize a single histogram
  const initializeHistogram = async (config: HistogramConfig) => {
    const element = histogramRefs.current[config.id]
    if (!element || !window.JSROOT || histogramPainters.current[config.id]) return

    try {
      // Load saved zoom from cache first
      const savedZoom = savedZoomFor(config.id)

      // Create histogram and draw it
      await updateHistogramData(config, savedZoom)
      // Show its count at once, not only after the first periodic refresh.
      setEntries({ ...entriesRef.current })
    } catch (error) {
      console.error(`Failed to initialize histogram ${config.id}:`, error)
    }
  }

  // Watch the plots for coming into and leaving the screen.
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return
    if (!plotObserver.current) {
      plotObserver.current = new IntersectionObserver((seen) => {
        for (const e of seen) {
          const id = (e.target as HTMLElement).dataset.histId
          if (!id) continue
          reported.current.add(id)
          const was = onScreen.current.has(id)
          if (e.isIntersecting) onScreen.current.add(id)
          else onScreen.current.delete(id)
          if (e.isIntersecting && !was && histogramPainters.current[id]) {
            const config = histogramsRef.current.find((h) => h.id === id)
            if (config?.visible) void updateHistogramData(config)
          }
        }
      }, { rootMargin: "300px 0px" })
    }
    for (const el of Object.values(histogramRefs.current)) if (el) plotObserver.current.observe(el)
  }, [histograms, jsrootLoaded])
  useEffect(() => () => plotObserver.current?.disconnect(), [])

  // Update all visible histograms and ROI integrals. Reads from histogramsRef so
  // it always sees the latest state regardless of when the surrounding closure was
  // captured (the auto-update interval is created once and would otherwise hold a
  // stale histograms snapshot).
  const updateAllHistograms = async () => {
    const visibleConfigs = histogramsRef.current.filter((h) => h.visible && isOnScreen(h.id))

    const batchSize = 10
    for (let i = 0; i < visibleConfigs.length; i += batchSize) {
      const batch = visibleConfigs.slice(i, i + batchSize)
      await Promise.all(batch.map((config) => updateHistogramData(config)))
    }

    await updateROIIntegrals()
    setEntries({ ...entriesRef.current })
  }

  // Schedule a histogram update with strict per-histogram serialization. Multiple
  // rapid calls coalesce into a single follow-up update (latest config wins), and
  // forceRebuild is preserved across the merge.
  const updateHistogramData = (
    config: HistogramConfig,
    initialZoom?: any,
    options?: { forceRebuild?: boolean },
  ): Promise<void> => {
    const id = config.id
    if (options?.forceRebuild) pendingForce.current[id] = true

    const existing = updateChain.current[id]
    // If an update is already queued behind the running one, coalesce into it.
    // The running task will read the latest config from histogramsRef when it starts.
    if (existing && existing.queued) return existing.promise

    const prev = existing?.promise ?? Promise.resolve()
    const slot: { promise: Promise<void>; queued: boolean } = { promise: null as any, queued: true }
    updateChain.current[id] = slot

    slot.promise = prev.then(async () => {
      slot.queued = false
      const force = pendingForce.current[id] === true
      pendingForce.current[id] = false
      // Always read the latest config — it may have changed (ROI added, etc.) since
      // this task was scheduled.
      const latest = histogramsRef.current.find((h) => h.id === id) ?? config
      try {
        await runHistogramUpdate(latest, initialZoom, force)
        if (failuresRef.current[id]) {
          delete failuresRef.current[id]
          setFailures({ ...failuresRef.current })
        }
      } catch (e) {
        console.error(`Histogram update failed for ${id}:`, e)
        const reason = /timed out/.test(String(e)) ? "the server did not answer in time" : "the server could not send it"
        if (failuresRef.current[id] !== reason) {
          failuresRef.current[id] = reason
          setFailures({ ...failuresRef.current })
        }
      }
    })
    return slot.promise
  }

  // Helper: race a promise against a hard timeout so a single hung op can never
  // block the per-histogram chain forever.
  const withTimeout = <T,>(p: Promise<T>, ms: number, label: string): Promise<T> => {
    return Promise.race([
      p,
      new Promise<T>((_, reject) =>
        setTimeout(() => reject(new Error(`${label} timed out after ${ms}ms`)), ms),
      ),
    ])
  }

  // Actual update worker. Single-flight per histogram thanks to updateChain.
  // Two paths:
  //   - REBUILD: fresh TCanvas, explicit JSROOT cleanup of the element, new painter.
  //     Used on first paint, ROI/rebin/showROIs/showLabels/log-scale changes, and any
  //     mismatch between cached primitives and current config.
  //   - FAST: same canvas, mutate the histogram primitive's data fields and refresh
  //     overlay bin contents in place; redrawPad without recreating the painter so
  //     the user's zoom is preserved.
  // Reusing the same canvas object across rebuilds caused JSROOT to reuse stale
  // internal painters and silently no-op on primitive changes — that's why ROI add
  // wouldn't show, and ROI remove could wedge the canvas. Building a brand-new
  // canvas + cleanup eliminates both.
  const runHistogramUpdate = async (
    config: HistogramConfig,
    initialZoom: any,
    forceRebuild: boolean,
  ) => {
    const element = histogramRefs.current[config.id]
    if (!element || !window.JSROOT) return
    // The interval that calls this was created once: read the settings now,
    // not from the render that created it.
    const settings = useHistogramStore.getState().settings

    const isFirstTime = !histogramPainters.current[config.id]
      || painterElements.current[config.id] !== element

    // No more bins than the plot has pixels in the range shown: the server
    // merges the rest (the highest of each group, so the plot looks the same).
    const frame = histogramPainters.current[config.id]?.getFramePainter?.()
    const zoomed = !isFirstTime && frame && typeof frame.zoom_xmin === "number"
      && typeof frame.zoom_xmax === "number" && frame.zoom_xmin < frame.zoom_xmax
    const query = {
      ...spectrumQuery(config, !!useHistogramStore.getState().eventClasses[config.boardId]),
      width: Math.round((element.clientWidth || 600) * (window.devicePixelRatio || 1)),
      ...(zoomed ? { lo: frame.zoom_xmin, hi: frame.zoom_xmax }
        : initialZoom && initialZoom.xmin < initialZoom.xmax ? { lo: initialZoom.xmin, hi: initialZoom.xmax } : {}),
    }
    const { data: histogramData, changed } = await withTimeout(
      config.coinc
        ? getCoincLive(config.coinc.gate, config.coinc.sum, config.boardId, config.channel)
        : getHistogramLive(config.boardId, config.channel.toString(), query),
      15000,
      `getHistogram(${config.boardId}/${config.channel})`,
    )
    // The card may have been hidden (or hidden and shown again) meanwhile:
    // never draw into an element that is no longer this card's.
    if (histogramRefs.current[config.id] !== element || !element.isConnected) return
    // The same spectrum as on screen, and nothing else to change: no redraw.
    if (!changed && !isFirstTime && !forceRebuild) {
      const shown = canvasObjects.current[config.id]
      const roisShown = shown?.fPrimitives?.arr?.filter((p: any) => p?.fName?.startsWith?.("roi_")).length ?? 0
      const roisWanted = settings.showROIs ? config.rois.filter((r) => r.enabled).length : 0
      if (shown && shown.fLogy === (settings.isLogScale ? 1 : 0) && roisShown === roisWanted) return
    }
    const histogram = window.JSROOT.parse(histogramData)
    entriesRef.current[config.id] = Number(histogram.fEntries) || 0

    // The card header names the histogram: no second title on the canvas.
    // "Show labels" now means the axis titles, with units.
    // Fallback colours when the theme token cannot be read (the draw option
    // below overrides them).
    histogram.fLineColor = 4
    histogram.fFillColor = 4
    histogram.fFillStyle = 3001
    // An empty spectrum's title says why (no run, no counts yet, a board not in
    // the run): kept for the card, then taken off the canvas.
    const reason = histogram.fName === "no_data" ? String(histogram.fTitle || "") : ""
    if ((emptyReasonsRef.current[config.id] ?? "") !== reason) {
      emptyReasonsRef.current[config.id] = reason
      setEmptyReasons({ ...emptyReasonsRef.current })
    }
    histogram.fTitle = ""
    histogram.fName = `hist_${config.id}`
    histogram.fStats = 0
    labelHistogramAxes(histogram, settings.showLabels,
                       calibStatusRef.current?.[config.boardId]?.[config.channel]?.calibrated)

    const existingCanvas = canvasObjects.current[config.id]
    const existingHist = existingCanvas?.fPrimitives?.arr?.find(
      (p: any) => p._typename === "TH1F" || p._typename === "TH1I",
    )
    const binCountChanged =
      !!existingHist &&
      existingHist.fArray &&
      histogram.fArray &&
      existingHist.fArray.length !== histogram.fArray.length

    const expectedROIs = settings.showROIs
      ? config.rois.filter((r) => r.enabled).length
      : 0
    const currentROIs =
      existingCanvas?.fPrimitives?.arr?.filter(
        (p: any) => p?.fName && p.fName.startsWith("roi_"),
      ).length ?? 0
    const roiCountChanged = expectedROIs !== currentROIs

    const logChanged = !!existingCanvas && existingCanvas.fLogy !== (settings.isLogScale ? 1 : 0)
    // The calibration status arrived or changed: the x axis gets its title anew.
    const titleChanged = !!existingHist && existingHist.fXaxis?.fTitle !== histogram.fXaxis?.fTitle

    const needsRebuild =
      isFirstTime || forceRebuild || binCountChanged || roiCountChanged || logChanged || titleChanged

    if (needsRebuild) {
      // Capture current zoom from the OLD painter before we tear it down.
      let preservedZoom: { xmin: number; xmax: number } | null = null
      if (!isFirstTime) {
        const fp = histogramPainters.current[config.id]?.getFramePainter?.()
        if (
          fp &&
          typeof fp.zoom_xmin === "number" &&
          typeof fp.zoom_xmax === "number" &&
          fp.zoom_xmin !== fp.zoom_xmax
        ) {
          preservedZoom = { xmin: fp.zoom_xmin, xmax: fp.zoom_xmax }
        }
      }

      // Explicit teardown of the previous painter so JSROOT doesn't try to reuse it.
      if (!isFirstTime) {
        try {
          window.JSROOT.cleanup(element)
        } catch (e) {
          console.warn(`JSROOT cleanup failed for ${config.id}:`, e)
        }
      }
      histogramPainters.current[config.id] = null

      // Brand-new canvas every rebuild — guarantees JSROOT actually re-renders.
      const canvas = window.JSROOT.create("TCanvas")
      canvas.fName = `canvas_${config.id}`
      canvas.fTitle = config.label
      canvas.fLogy = settings.isLogScale ? 1 : 0
      // The series colour comes from the theme's chart token (--chart-1), as a
      // JSROOT draw option: translucent fill, solid line (lib/jsroot-style,
      // shared with every other spectrum of the site).
      canvas.fPrimitives.Add(histogram, seriesOption())
      if (settings.showROIs && config.rois.length > 0) {
        addROIOverlaysToCanvas(canvas, config, histogram)
      }
      canvasObjects.current[config.id] = canvas

      const painter: any = await withTimeout<any>(
        window.JSROOT.redraw(element, canvas),
        15000,
        `JSROOT.redraw(${config.id})`,
      )
      if (histogramRefs.current[config.id] !== element || !element.isConnected) {
        try { window.JSROOT.cleanup(element) } catch { /* already gone */ }
        return
      }
      histogramPainters.current[config.id] = painter
      painterElements.current[config.id] = element
      setupZoomPersistence(painter, config)

      const zoomToApply = preservedZoom
        ?? pendingZoom.current[config.id]
        ?? (isFirstTime ? initialZoom || config.zoom : null)
      if (zoomToApply && zoomToApply.xmin < zoomToApply.xmax) {
        pendingZoom.current[config.id] = zoomToApply
        setTimeout(() => {
          pendingZoom.current[config.id] = null
          const fp = painter.getFramePainter?.()
          // Restoring a saved zoom is not a new zoom: the unwrapped call, so it
          // is neither saved again nor copied to the others by Sync zoom.
          if (fp?.originalZoom) fp.originalZoom(zoomToApply.xmin, zoomToApply.xmax, 0, 0)
          else if (fp && fp.zoom) fp.zoom(zoomToApply.xmin, zoomToApply.xmax, 0, 0)
        }, 100)
      }
      return
    }

    // Fast path: existing canvas, same bins/ROIs/log scale. Just refresh data.
    if (!existingCanvas || !existingHist) return

    existingHist.fArray = histogram.fArray
    existingHist.fMaximum = histogram.fMaximum
    existingHist.fMinimum = histogram.fMinimum
    existingHist.fEntries = histogram.fEntries
    existingHist.fTsumw = histogram.fTsumw
    existingHist.fTsumw2 = histogram.fTsumw2
    existingHist.fTsumwx = histogram.fTsumwx
    existingHist.fTsumwx2 = histogram.fTsumwx2

    // Refresh ROI overlay bin contents so colored regions track live data.
    const xaxis = histogram.fXaxis
    if (xaxis && xaxis.fNbins) {
      const nbins: number = xaxis.fNbins
      const xmin: number = xaxis.fXmin
      const xmax: number = xaxis.fXmax
      const binWidth = (xmax - xmin) / nbins
      const enabledROIs = config.rois.filter((r) => r.enabled)
      for (const overlay of existingCanvas.fPrimitives.arr) {
        if (!overlay?.fName?.startsWith("roi_")) continue
        const roi = enabledROIs.find((r) => `roi_${r.id}` === overlay.fName)
        if (!roi) continue
        for (let i = 1; i <= nbins; i++) {
          const binCenter = xmin + (i - 0.5) * binWidth
          overlay.fArray[i] =
            binCenter >= roi.low && binCenter <= roi.high ? histogram.fArray[i] : 0
        }
      }
    }

    const painter = histogramPainters.current[config.id]
    if (painter) {
      if (painter.redrawPad) painter.redrawPad()
      else if (painter.refresh) painter.refresh()
    }
  }

  // Setup zoom persistence
  const setupZoomPersistence = (painter: any, config: HistogramConfig) => {
    const fp = painter.getFramePainter()
    if (!fp || fp.zoomConfigured) return

    fp.originalZoom = fp.zoom
    fp.zoomConfigured = true

    fp.zoom = (xmin: number, xmax: number, ymin: number, ymax: number) => {
      const result = fp.originalZoom(xmin, xmax, ymin, ymax)

      // Save zoom to cache with debouncing
      clearTimeout(fp.saveZoomTimeout)
      fp.saveZoomTimeout = setTimeout(() => {
        saveZoom(config.id, { xmin, xmax })
        // The bins for the new range: finer when zoomed in.
        const latest = histogramsRef.current.find((h) => h.id === config.id)
        if (latest) void updateHistogramData(latest)

        // Zoom together: the others follow (read now, not from the render
        // that installed this wrapper).
        if (zoomTogetherRef.current) {
          syncZoomToOthers(config.id, xmin, xmax)
        }
      }, 200)

      return result
    }
  }


  // Build a colored overlay histogram for each enabled ROI: same binning as the
  // original, but only the bins inside [roi.low, roi.high] are populated. Stacking
  // these "hist same" on top of the original outline paints each ROI region with
  // its own color — visually closer to standard physics-experiment plots than
  // boundary lines.
  const addROIOverlaysToCanvas = (canvas: any, config: HistogramConfig, histogram: any) => {
    const xaxis = histogram.fXaxis
    if (!xaxis) return
    const nbins: number = xaxis.fNbins
    const xmin: number = xaxis.fXmin
    const xmax: number = xaxis.fXmax
    if (!nbins || xmax <= xmin) return
    const binWidth = (xmax - xmin) / nbins

    for (const roi of config.rois.filter((r) => r.enabled)) {
      try {
        if (!roi.color.startsWith("#")) roi.color = `#${roi.color}`
        const rootColor = convertColorToRoot(roi.color)

        const overlay = window.JSROOT.createHistogram("TH1F", nbins)
        overlay.fName = `roi_${roi.id}`
        overlay.fTitle = roi.name
        overlay.fXaxis.fXmin = xmin
        overlay.fXaxis.fXmax = xmax
        overlay.fStats = 0
        overlay.fFillColor = rootColor
        overlay.fLineColor = rootColor
        overlay.fFillStyle = 1001 // solid fill

        // fArray indices: 0 = underflow, 1..nbins = bin contents, nbins+1 = overflow
        for (let i = 1; i <= nbins; i++) {
          const binCenter = xmin + (i - 0.5) * binWidth
          overlay.fArray[i] =
            binCenter >= roi.low && binCenter <= roi.high ? histogram.fArray[i] : 0
        }

        // Also as a draw option, pre-inverted in dark mode by plotHex: a ROOT
        // colour index is inverted with the rest of the plot, and a red ROI
        // showed cyan beside its red legend.
        const hex = plotHex(roi.color)
        // A translucent fill (alpha 0x59) under a solid line: the spectrum
        // under the ROI stays visible.
        canvas.fPrimitives.Add(overlay, `hist same fill_${hex}59 line_${hex}`)
      } catch (error) {
        console.error(`Failed to add ROI overlay for ${roi.name}:`, error)
      }
    }
  }

  // Hex → ROOT color index, derived from the same preset list the picker uses so
  // they can never drift apart.
  const convertColorToRoot = (hexColor: string): number => {
    const match = ROOT_COLOR_PRESETS.find((p) => p.hex.toLowerCase() === hexColor.toLowerCase())
    return match ? match.index : 2 // fall back to red if somehow unknown
  }

  // Persist a zoom. The store applies it locally at once and debounces the write,
  // so this is safe to call from a wheel handler.
  const saveZoom = (histogramId: string, zoom: { xmin: number; xmax: number }) => {
    useHistogramStore.getState().setZoom(histogramId, zoom)
  }

  // The zoom to restore on mount, from the configuration the server just sent.
  // This is what makes leaving the page and coming back land on the same view.
  const savedZoomFor = (histogramId: string) =>
    histogramsRef.current.find((h) => h.id === histogramId)?.zoom ?? null

  // Sync zoom to other histograms
  // The unit of a plot's x axis: keV once its channel is calibrated, ADC
  // channels before. A range is only shared between plots of one unit.
  const axisUnit = (h: HistogramConfig): "keV" | "ADC" =>
    h.coinc?.sum || calibStatusRef.current?.[h.boardId]?.[h.channel]?.calibrated ? "keV" : "ADC"

  // Put the shown plots of one unit on [xmin, xmax], each
  // saved and fetched anew with the bins for that range.
  const applyRange = (xmin: number, xmax: number, unit: "keV" | "ADC", exceptId?: string) => {
    for (const h of histogramsRef.current) {
      if (!h.visible || h.id === exceptId || axisUnit(h) !== unit) continue
      const fp = histogramPainters.current[h.id]?.getFramePainter?.()
      if (!fp) continue
      try {
        clearTimeout(fp.saveZoomTimeout)
        ;(fp.originalZoom ?? fp.zoom).call(fp, xmin, xmax, 0, 0)
        saveZoom(h.id, { xmin, xmax })
        void updateHistogramData(h)
      } catch (error) {
        console.error(`Failed to set the range of histogram ${h.id}:`, error)
      }
    }
  }

  // Zoom together: one plot zoomed, the others of its unit follow.
  const syncZoomToOthers = (sourceId: string, xmin: number, xmax: number) => {
    const source = histogramsRef.current.find((h) => h.id === sourceId)
    if (source) applyRange(xmin, xmax, axisUnit(source), sourceId)
  }


  // Settings changes go to the store, which applies them locally at once and
  // debounces the write. Call sites pass a whole settings object; the store
  // treats it as a patch, so that keeps working.
  const saveDashboardSettings = useCallback(
    (settings: DashboardSettings) => {
      // The rebinning is the server's, for everyone: not a viewer's to change.
      if (!canOperate) settings = { ...settings, rebinFactor: dashboardSettings.rebinFactor }
      const rebinChanged = settings.rebinFactor !== dashboardSettings.rebinFactor
      useHistogramStore.getState().setSettings(settings)

      // The spy manager rebins server-side, so it has to be told before the next
      // fetch or the spectrum and its integrals disagree about binning.
      if (rebinChanged) {
        setRebinFactor(settings.rebinFactor).catch((error) => {
          console.error("Failed to apply the rebin factor:", error)
          toast({
            title: "Error",
            description: "Failed to apply the rebin factor.",
            variant: "destructive",
          })
        })
      }
    },
    [toast, dashboardSettings.rebinFactor, canOperate],
  )

  // API calls
  const fetchBoardConfiguration = async () => {
    try {
      const response = await getBoardsWithDrivers() as unknown as { data: BoardData[] }
      // Ids arrive as numbers and are compared against the strings the Select
      // and the saved histogram configurations use. Normalise once here.
      const boardList = (response.data ?? []).map((board: BoardData) => ({
        ...board,
        id: String(board.id),
      }))
      setBoards(boardList)
      return boardList
    } catch (error) {
      console.error("Failed to fetch board configuration:", error)
      toast({
        title: "Error",
        description: "Failed to fetch board configuration. Please try again.",
        variant: "destructive",
      })
      return []
    }
  }

  // Histogram management
  const addHistogram = () => {
    setSelectedHistogram(null)
    setHistogramDialogOpen(true)
  }

  const editHistogram = (histogram: HistogramConfig) => {
    setSelectedHistogram(histogram)
    setHistogramDialogOpen(true)
  }

  const saveHistogram = async (config: Partial<HistogramConfig> & { id?: string }) => {
    const store = useHistogramStore.getState()
    const saved = config.id
      ? (await store.updateHistogram(config.id, config), store.histograms.find((h) => h.id === config.id))
      : await store.addHistogram(config)

    // Targeted redraw of the affected histogram (if visible) so changes apply now
    const latest = useHistogramStore.getState().histograms.find((h) => h.id === (saved?.id ?? config.id))
    if (latest?.visible) updateHistogramData(latest, undefined, { forceRebuild: true })
    else if (latest) forgetPainter(latest.id)
  }

  const deleteHistogram = async (id: string) => {
    await useHistogramStore.getState().removeHistogram(id)

    // Clean up refs and painters
    delete histogramRefs.current[id]
    delete histogramPainters.current[id]
    delete canvasObjects.current[id]
    delete updateChain.current[id]
    delete pendingForce.current[id]
  }

  // ROI management
  const addROI = (histogramId: string) => {
    setSelectedROI({ histogramId, roi: null, defaults: roiDefaults(histogramId) })
    setRoiDialogOpen(true)
  }

  // What a new ROI on this plot starts from: the range on screen (the middle
  // third of it), the plot's unit, the first colour it does not use yet.
  const roiDefaults = (histogramId: string): ROIDialogProps["defaults"] => {
    const config = histogramsRef.current.find((h) => h.id === histogramId)
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    const hist = canvasObjects.current[histogramId]?.fPrimitives?.arr?.find((p: any) => p._typename?.startsWith?.("TH1"))
    const zoomed = fp && fp.zoom_xmin < fp.zoom_xmax
    const lo = Number(zoomed ? fp.zoom_xmin : hist?.fXaxis?.fXmin ?? 0)
    const hi = Number(zoomed ? fp.zoom_xmax : hist?.fXaxis?.fXmax ?? 100)
    const third = (hi - lo) / 3
    const round = (v: number) => Number(v.toPrecision(5))
    const norm = (c: string) => (c.startsWith("#") ? c : `#${c}`).toLowerCase()
    const used = new Set((config?.rois ?? []).map((r) => norm(r.color)))
    const highest = Math.max(0, ...(config?.rois ?? []).map((r) => Number(/^ROI (\d+)$/.exec(r.name)?.[1] ?? 0)))
    return {
      low: round(lo + third), high: round(hi - third),
      unit: config && axisUnit(config) === "keV" ? "keV" : "ADC",
      color: (NEW_ROI_COLORS.find((c) => !used.has(c.hex)) ?? NEW_ROI_COLORS[0]).hex,
      name: `ROI ${highest + 1}`,
    }
  }

  const editROI = (histogramId: string, roi: ROI) => {
    setSelectedROI({ histogramId, roi })
    setRoiDialogOpen(true)
  }

  // The ROIs of a histogram that share counts with [low, high] (other than
  // the one being edited): overlapping regions count the same events twice,
  // which is rarely meant, so the shifter is told but not stopped.
  const overlapping = (histogramId: string, low: number, high: number, exceptId?: string) =>
    (histogramsRef.current.find((h) => h.id === histogramId)?.rois ?? [])
      .filter((r) => r.id !== exceptId && r.low < high && low < r.high)

  const warnOverlap = (histogramId: string, low: number, high: number, exceptId?: string) => {
    const others = overlapping(histogramId, low, high, exceptId)
    if (others.length === 0) return false
    toast({
      title: "ROIs overlap",
      description: `${low} – ${high} overlaps ${others.map((r) => `${r.name} (${r.low} – ${r.high})`).join(", ")}: the counts in the shared part are in both.`,
    })
    return true
  }

  const saveROI = async (histogramId: string, roi: Partial<ROI> & { id?: string }) => {
    const store = useHistogramStore.getState()
    if (roi.low !== undefined && roi.high !== undefined) warnOverlap(histogramId, roi.low, roi.high, roi.id)
    if (roi.id) {
      // Only what was changed, with what it was: a colleague's change to the
      // other fields is kept, and one to the same field is not overwritten.
      const shown = histogramsRef.current.find((h) => h.id === histogramId)?.rois.find((r) => r.id === roi.id)
      const changes: Partial<ROI> = {}
      const base: Partial<ROI> = {}
      for (const [key, value] of Object.entries(roi) as [keyof ROI, any][]) {
        if (key === "id" || (shown && shown[key] === value)) continue
        ;(changes as any)[key] = value
        if (shown) (base as any)[key] = shown[key]
      }
      if (Object.keys(changes).length === 0) return
      await store.updateRoi(histogramId, roi.id, changes, shown ? base : undefined)
    } else {
      await store.addRoi(histogramId, roi)
    }

    roisChanged(histogramId)
  }

  const deleteROI = async (histogramId: string, roiId: string) => {
    await useHistogramStore.getState().removeRoi(histogramId, roiId)
    roisChanged(histogramId)
  }

  // After an ROI is added, moved, switched or removed: redraw its histogram so
  // the overlay follows at once, and give its legend a number straight away —
  // counted from the spectrum on screen, then the server's as soon as asked
  // for, instead of a 0 until the next periodic refresh.
  const roisChanged = (histogramId: string) => {
    const affected = useHistogramStore.getState().histograms.find((h) => h.id === histogramId)
    if (!affected) return
    void updateHistogramData(affected, undefined, { forceRebuild: true })
    const hist = canvasObjects.current[histogramId]?.fPrimitives?.arr
      ?.find((p: any) => p._typename === "TH1F" || p._typename === "TH1I")
    const integrals = { ...useHistogramStore.getState().integrals }
    for (const roi of affected.rois) {
      const sum = localIntegral(hist, roi.low, roi.high)
      if (sum === null) continue
      integrals[roiKey(histogramId, roi.id)] = { histogramId, roiId: roi.id, gross: sum, background: null, net: sum }
    }
    useHistogramStore.setState({ integrals })
    void updateROIIntegrals()
  }

  // A painter whose element is gone (the card was hidden) must not be reused:
  // forgetting it makes the card draw afresh when it is shown again.
  const forgetPainter = (id: string) => {
    const el = painterElements.current[id]
    if (el) { try { window.JSROOT?.cleanup(el) } catch { /* detached */ } }
    delete painterElements.current[id]
    delete histogramPainters.current[id]
    delete canvasObjects.current[id]
    delete updateChain.current[id]
    delete pendingForce.current[id]
  }

  const hideHistogram = async (id: string) => {
    if (expandedId === id) setExpandedId(null)
    await useHistogramStore.getState().updateHistogram(id, { visible: false })
    forgetPainter(id)
  }

  const showChannel = async (boardId: string, channel: number, wanted: boolean | "toggle") => {
    const key = `${boardId}/${channel}`
    const previous = pendingChannels.current.get(key) ?? Promise.resolve()
    const run = previous.then(async () => {
      const store = useHistogramStore.getState()
      const matches = store.histograms.filter((h) => !h.coinc && h.boardId === boardId && h.channel === channel)
      const show = wanted === "toggle" ? !matches.some((m) => m.visible) : wanted
      if (!show) {
        // Hide every histogram of the channel (a Custom one too), as the chip shows.
        for (const h of matches.filter((m) => m.visible)) {
          if (expandedId === h.id) setExpandedId(null)
          await store.updateHistogram(h.id, { visible: false })
          forgetPainter(h.id)
        }
      } else if (!matches.some((m) => m.visible)) {
        if (matches.length) {
          await store.updateHistogram(matches[0].id, { visible: true })
        } else {
          await store.addHistogram({ boardId, channel, size: "medium",
                                     label: `Board ${boardId} - Channel ${channel}`, customLabel: "", visible: true })
        }
      }
    }).catch((error) => console.error(`Could not show or hide ${key}:`, error))
    pendingChannels.current.set(key, run)
    await run
    if (pendingChannels.current.get(key) === run) pendingChannels.current.delete(key)
  }

  // "All" and "None" go through a board one channel and one server round trip
  // at a time. A later click — the other button, or a chip — must stop that
  // walk: it used to carry on behind the click and show or hide the rest of
  // the board after it (All, then a chip or None, left ch 1–15 shown).
  const boardWalk = useRef(0)

  const toggleChannel = (boardId: string, channel: number) => {
    boardWalk.current += 1
    // Decided when its turn comes, from the store (histogramsRef is synced
    // only after a render), so a click queued behind another still toggles.
    void showChannel(boardId, channel, "toggle")
  }

  const showBoard = async (boardId: string, show: boolean) => {
    const walk = ++boardWalk.current
    const board = boards.find((b) => b.id === boardId)
    const n = Number(board?.chan) || 0
    for (let ch = 0; ch < n && boardWalk.current === walk; ch++) await showChannel(boardId, ch, show)
  }

  // An ROI over exactly what is on screen: zoom on the peak, one click.
  // After a calibration is saved the axis of that channel changed: the server
  // has moved its ROIs and zoom to the new axis, so reload them and draw its
  // cards from scratch (a plain rebuild would carry the old zoom across).
  const afterCalibration = async (boardId: string, channel: number) => {
    refreshCalibStatus()
    await loadConfig()
    for (const h of histogramsRef.current) {
      if (h.boardId !== boardId || h.channel !== channel || !h.visible) continue
      const el = histogramRefs.current[h.id]
      if (el) { try { window.JSROOT?.cleanup(el) } catch { /* not drawn */ } }
      histogramPainters.current[h.id] = null
      canvasObjects.current[h.id] = null
      void updateHistogramData(h, h.zoom, { forceRebuild: true })
    }
  }

  const roiFromView = async (histogramId: string) => {
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    const xmin = Number(fp?.zoom_xmin), xmax = Number(fp?.zoom_xmax)
    if (!(xmax > xmin)) {
      toast({ title: "Zoom in first", description: "Drag along the x axis over the peak, then add the ROI from the view." })
      return
    }
    await addRoiRange(histogramId, xmin, xmax)
  }

  // The plot frame of a card (inside its axes), in client pixels.
  const frameRect = (histogramId: string): DOMRect | null => {
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    const svg = histogramRefs.current[histogramId]?.querySelector("svg")
    if (!fp || !svg) return null
    const r = svg.getBoundingClientRect()
    return new DOMRect(r.left + Number(fp.getFrameX?.() ?? 0), r.top + Number(fp.getFrameY?.() ?? 0),
                       Number(fp.getFrameWidth?.() ?? r.width), Number(fp.getFrameHeight?.() ?? r.height))
  }

  // Marking mode: the two ends of a drag, in client pixels, into axis units.
  const markROI = async (histogramId: string, fromPx: number, toPx: number, plot: HTMLDivElement) => {
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    const svg = plot.querySelector("svg")
    if (!fp || !svg || typeof fp.revertAxis !== "function") return
    const left = svg.getBoundingClientRect().left + Number(fp.getFrameX?.() ?? 0)
    const width = Number(fp.getFrameWidth?.() ?? 0)
    const toAxis = (px: number) => fp.revertAxis("x", Math.min(width, Math.max(0, px - left)))
    const a = Number(toAxis(fromPx)), b = Number(toAxis(toPx))
    if (!(Number.isFinite(a) && Number.isFinite(b)) || a === b) return
    await addRoiRange(histogramId, Math.min(a, b), Math.max(a, b))
  }

  const addRoiRange = async (histogramId: string, xmin: number, xmax: number) => {
    const config = histogramsRef.current.find((h) => h.id === histogramId)
    const norm = (c: string) => (c.startsWith("#") ? c : `#${c}`).toLowerCase()
    const used = new Set((config?.rois ?? []).map((r) => norm(r.color)))
    const color = (NEW_ROI_COLORS.find((c) => !used.has(c.hex)) ?? NEW_ROI_COLORS[0]).hex
    const round = (v: number) => Math.round(v * 100) / 100
    // "ROI n" with n one above the highest so far, so a deletion never repeats a name.
    const highest = Math.max(0, ...(config?.rois ?? []).map((r) => Number(/^ROI (\d+)$/.exec(r.name)?.[1] ?? 0)))
    // Checked before adding, or the new ROI would overlap itself.
    const overlapped = warnOverlap(histogramId, round(xmin), round(xmax))
    await useHistogramStore.getState().addRoi(histogramId, {
      name: `ROI ${highest + 1}`, low: round(xmin), high: round(xmax), color, enabled: true,
    })
    roisChanged(histogramId)
    if (!overlapped) {
      const unit = config && axisUnit(config) === "keV" ? " keV" : ""
      toast({ title: "ROI added", description: `${round(xmin)} – ${round(xmax)}${unit}. ${
        // "Tap" on a touch screen, where nothing is clicked.
        typeof window !== "undefined" && window.matchMedia?.("(pointer: coarse)").matches ? "Tap" : "Click"
      } its name to rename or adjust it.` })
    }
  }

  const zoomToROI = (histogramId: string, roi: ROI) => {
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    const margin = Math.max((roi.high - roi.low) * 0.25, 1)
    if (fp?.zoom) fp.zoom(roi.low - margin, roi.high + margin, 0, 0)
  }

  const toggleROI = async (histogramId: string, roi: ROI) => {
    await useHistogramStore.getState().updateRoi(histogramId, roi.id, { enabled: !roi.enabled }, { enabled: roi.enabled })
    roisChanged(histogramId)
  }

  // Every ROI's counts in a single request, rather than one request per ROI per
  // tick, each of which made the server re-read the same spectrum.
  const updateROIIntegrals = () => refreshIntegrals()

  // Reorder histograms. Pure state update — the visibleHistograms sort handles
  // the visual reorder; no remount or redraw is needed.
  const reorderHistograms = (event: DragEndEvent) => {
    const { active, over } = event
    if (!over || active.id === over.id) return

    const current = histogramsRef.current
    const oldIndex = current.findIndex((h) => h.id === active.id)
    const newIndex = current.findIndex((h) => h.id === over.id)
    if (oldIndex === -1 || newIndex === -1) return

    const reordered = arrayMove(current, oldIndex, newIndex)
    useHistogramStore.getState().reorder(reordered.map((h) => h.id))
  }

  // Zoom management
  const resetZoom = (histogramId: string) => {
    const fp = histogramPainters.current[histogramId]?.getFramePainter?.()
    if (fp?.originalZoom) {
      clearTimeout(fp.saveZoomTimeout)
      fp.originalZoom(0, 0, 0, 0)
    } else if (fp?.unzoom) {
      fp.unzoom()
    }
    void useHistogramStore.getState().setZoom(histogramId, null)
  }

  const resetAllZoom = () => {
    Object.values(histogramPainters.current).forEach((painter) => {
      const fp = painter?.getFramePainter()
      if (fp?.originalZoom) {
        clearTimeout(fp.saveZoomTimeout)
        fp.originalZoom(0, 0, 0, 0)
      }
    })

    useHistogramStore.getState().clearZoom()
  }

  // Zoom every shown histogram onto the bins that have counts (with a margin),
  // through the same zoom as a mouse drag, so it is saved like any other.
  const fitAllToData = () => {
    let fitted = 0
    for (const config of histogramsRef.current.filter((h) => h.visible)) {
      const canvas = canvasObjects.current[config.id]
      const hist = canvas?.fPrimitives?.arr?.find((p: any) => p._typename === "TH1F" || p._typename === "TH1I")
      const fp = histogramPainters.current[config.id]?.getFramePainter?.()
      if (!hist?.fArray || !fp?.zoom) continue
      const n = hist.fXaxis.fNbins, xmin = hist.fXaxis.fXmin, xmax = hist.fXaxis.fXmax
      let first = -1, last = -1
      for (let i = 1; i <= n; i++) if (hist.fArray[i] > 0) { if (first < 0) first = i; last = i }
      if (first < 0) continue
      const w = (xmax - xmin) / n
      const lo = xmin + (first - 1) * w, hi = xmin + last * w
      const margin = Math.max((hi - lo) * 0.15, 5 * w)
      // Each card to its own data: the unwrapped zoom, so "Sync zoom" does
      // not copy the last card's range onto all of them.
      const zx0 = Math.max(xmin, lo - margin), zx1 = Math.min(xmax, hi + margin)
      if (fp.originalZoom) fp.originalZoom(zx0, zx1, 0, 0)
      else fp.zoom(zx0, zx1, 0, 0)
      saveZoom(config.id, { xmin: zx0, xmax: zx1 })
      fitted += 1
    }
    if (!fitted) toast({ title: "Nothing to fit", description: "No shown histogram has counts yet." })
  }

  // Leave pile-up / saturated events out of some plots, or put them back.
  // The server keeps them apart, so the plots redraw at once with the whole
  // run so far, and their ROI counts follow.
  const setEventChoice = async (ids: string[], choice: Partial<EventChoice>) => {
    const store = useHistogramStore.getState()
    await Promise.all(ids.map((id) => store.updateHistogram(id, choice)))
    const latest = useHistogramStore.getState().histograms
    await Promise.all(ids.map((id) => {
      const config = latest.find((h) => h.id === id)
      return config ? updateHistogramData(config) : Promise.resolve()
    }))
    await refreshIntegrals()
    setEntries({ ...entriesRef.current })
  }

  // The views on screen whose board can leave events out: what "All plots" acts on.
  const splittingViews = histograms.filter((h) => !h.coinc && h.visible && eventClasses[h.boardId])
  const allPileup = allViewsInclude(splittingViews, "includePileup")
  const allSaturated = allViewsInclude(splittingViews, "includeSaturated")
  const setAllViews = (key: EventKey, include: boolean) =>
    void setEventChoice(splittingViews.map((h) => h.id), { [key]: include })
  const eventItems = (
    <>
      <DropdownMenuCheckboxItem checked={allPileup} onCheckedChange={(v) => setAllViews("includePileup", v === true)}>
        Include pile-up
      </DropdownMenuCheckboxItem>
      <DropdownMenuCheckboxItem checked={allSaturated} onCheckedChange={(v) => setAllViews("includeSaturated", v === true)}>
        Include saturated
      </DropdownMenuCheckboxItem>
    </>
  )

  // "Same range for all": the units among the shown plots, and the range to
  // start from (the first shown plot of that unit: its zoom, or its axis).
  const [rangeDialog, setRangeDialog] = useState<{ unit: "keV" | "ADC"; lo: string; hi: string } | null>(null)
  const shownUnits = () => Array.from(new Set(histogramsRef.current.filter((h) => h.visible).map(axisUnit)))
  const rangeOf = (unit: "keV" | "ADC") => {
    const h = histogramsRef.current.find((x) => x.visible && axisUnit(x) === unit)
    const fp = h && histogramPainters.current[h.id]?.getFramePainter?.()
    const hist = h && canvasObjects.current[h.id]?.fPrimitives?.arr?.find((p: any) => p._typename?.startsWith?.("TH1"))
    const zoomed = fp && fp.zoom_xmin < fp.zoom_xmax
    const lo = zoomed ? fp.zoom_xmin : hist?.fXaxis?.fXmin
    const hi = zoomed ? fp.zoom_xmax : hist?.fXaxis?.fXmax
    const fmt = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? String(Number(v.toPrecision(6))) : "")
    return { lo: fmt(lo), hi: fmt(hi) }
  }
  const openRangeDialog = () => {
    const unit = shownUnits()[0] ?? "keV"
    setRangeDialog({ unit, ...rangeOf(unit) })
  }

  // Layout calculations
  const getHistogramSize = (size: "small" | "medium" | "large") => {
    switch (size) {
      case "small":
        return "h-80"
      case "medium":
        return "h-[28rem]"
      case "large":
        return "h-[36rem]"
      default:
        return "h-[28rem]"
    }
  }

  // Whole class names, so Tailwind's scanner sees them (a built
  // `lg:grid-cols-${n}` only worked while the same literals existed elsewhere).
  const LG_GRID_COLS: Record<number, string> = {
    1: "lg:grid-cols-1",
    2: "lg:grid-cols-2",
    // Three or four only from xl: at lg the 208 px sidebar leaves ~740 px,
    // too narrow for more than two plots.
    3: "lg:grid-cols-2 xl:grid-cols-3",
    4: "lg:grid-cols-2 xl:grid-cols-4",
  }
  const getGridClass = () => {
    if (dashboardSettings.layout === "rows") return "grid-cols-1"
    if (dashboardSettings.layout === "custom") return "grid-cols-1"
    // Never more columns than plots: two spectra in a three-column grid left
    // a third of the width empty instead of giving it to the plots.
    const shown = visibleHistograms.length
    const n = Math.max(1, Math.min(dashboardSettings.gridCols, 4, shown || 1))
    return `grid-cols-1 ${n > 1 ? "md:grid-cols-2" : ""} ${LG_GRID_COLS[n]}`
  }

  // A card is named as the rest of the site names a channel ("V1725S 0 · ch 3"),
  // unless it was given a label of its own. The stored default label
  // ("Board 0 - Channel 3") is the server's, kept for older configurations.
  // The x range the card shows now (its painter's zoom, else the saved one),
  // or null when it shows everything.
  const zoomOf = (h: HistogramConfig): { xmin: number; xmax: number } | null => {
    const fp = histogramPainters.current[h.id]?.getFramePainter?.()
    const a = Number(fp?.zoom_xmin), b = Number(fp?.zoom_xmax)
    if (fp && b > a) return { xmin: a, xmax: b }
    return h.zoom && h.zoom.xmax > h.zoom.xmin ? h.zoom : null
  }

  const titleOf = (h: HistogramConfig) => {
    if (h.customLabel) return h.customLabel
    const board = boards.find((b) => b.id === String(h.boardId))
    if (h.coinc) {
      // "Gate: Board 0 - Channel 3" from the server, named as elsewhere.
      return !h.coinc.sum && board ? `${h.label.replace(/: Board .*$/, "")}: ${channelLabel(board, h.channel)}` : h.label
    }
    return board ? channelLabel(board, h.channel) : h.label
  }

  // The gates' spectra, on their own tab: shown while their gate makes them.
  const coincHistograms = histograms.filter((h) => h.coinc?.active)
  const inCoinc = view === "coinc" && coincHistograms.length > 0
  const singles = histograms.filter((h) => !h.coinc)
  // An enlarged histogram comes first, so it opens in view.
  const visibleHistograms = (inCoinc ? coincHistograms : singles.filter((h) => h.visible)).sort((a, b) =>
    (a.id === expandedId ? -1 : b.id === expandedId ? 1 : 0) || a.order - b.order)

  return (
    <div className="flex flex-col bg-background text-foreground">
      <div className="flex-1 w-full">
        {/* Header Controls. On a phone the view controls (fit, zoom, ROI
            marking, log scale, rebin) are one "View" menu, so the first plot
            is not a screen away; on a wider screen they are buttons. */}
        <div className="flex flex-wrap justify-between items-center mb-4 gap-2 sm:gap-4">
          <div className="flex flex-wrap items-center gap-2">
            {coincHistograms.length > 0 && (
              <ToggleGroup type="single" size="sm" variant="outline" value={inCoinc ? "coinc" : "singles"}
                           onValueChange={(v) => v && setView(v as "singles" | "coinc")}>
                <ToggleGroupItem value="singles">Singles</ToggleGroupItem>
                <ToggleGroupItem value="coinc">Coincidences</ToggleGroupItem>
              </ToggleGroup>
            )}
            {!inCoinc && (
              <>
                <Button onClick={() => setBrowserOpen((v) => !v)} size="sm" variant={browserOpen ? "default" : "outline"}>
                  <ListChecks className="h-4 w-4 mr-2" />
                  Channels
                </Button>
                <Button onClick={addHistogram} size="sm" variant="outline">
                  <Plus className="h-4 w-4 mr-2" />
                  Custom
                </Button>
              </>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="sm" variant={allPileup && allSaturated ? "outline" : "secondary"}>
                  <SlidersHorizontal className="h-4 w-4 mr-2" />
                  View
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="w-56">
                <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">All plots</DropdownMenuLabel>
                <DropdownMenuItem onClick={fitAllToData}><Scan className="mr-2 h-4 w-4" />Fit all to data</DropdownMenuItem>
                <DropdownMenuItem onClick={resetAllZoom}><RotateCcw className="mr-2 h-4 w-4" />Reset all zooms</DropdownMenuItem>
                <DropdownMenuItem onClick={openRangeDialog}><ZoomIn className="mr-2 h-4 w-4" />Same range for all…</DropdownMenuItem>
                <DropdownMenuCheckboxItem checked={zoomTogether} onCheckedChange={(v) => setZoomTogether(v === true)}>
                  Zoom together
                </DropdownMenuCheckboxItem>
                <DropdownMenuCheckboxItem checked={markingROIs} onCheckedChange={(v) => setMarkingROIs(v === true)} className="sm:hidden">
                  Mark ROIs
                </DropdownMenuCheckboxItem>
                {splittingViews.length > 0 && eventItems}
                <DropdownMenuSeparator className="sm:hidden" />
                <DropdownMenuLabel className="text-xs font-normal text-muted-foreground sm:hidden">Y scale</DropdownMenuLabel>
                <DropdownMenuRadioGroup className="sm:hidden" value={dashboardSettings.isLogScale ? "log" : "lin"}
                  onValueChange={(v) => saveDashboardSettings({ ...dashboardSettings, isLogScale: v === "log" })}>
                  <DropdownMenuRadioItem value="lin">Lin</DropdownMenuRadioItem>
                  <DropdownMenuRadioItem value="log">Log</DropdownMenuRadioItem>
                </DropdownMenuRadioGroup>
                <DropdownMenuSeparator />
                <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Rebin</DropdownMenuLabel>
                <DropdownMenuRadioGroup value={String(dashboardSettings.rebinFactor)}
                  onValueChange={(v) => saveDashboardSettings({ ...dashboardSettings, rebinFactor: Number(v) })}>
                  {Array.from(new Set([1, 2, 4, 8, 16, dashboardSettings.rebinFactor])).sort((a, b) => a - b).map((f) => (
                    <DropdownMenuRadioItem key={f} value={String(f)}>{f === 1 ? "None" : `× ${f}`}</DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
                <DropdownMenuSeparator className="sm:hidden" />
                <DropdownMenuItem onClick={() => setSettingsDialogOpen(true)} className="sm:hidden"><Settings className="mr-2 h-4 w-4" />Settings</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            {/* While marking, the button stays in sight on a phone too: it is
                how to get back to zooming. */}
            <Button onClick={() => setMarkingROIs((m) => !m)} size="sm" variant={markingROIs ? "default" : "outline"}
                    className={markingROIs ? "" : "hidden sm:inline-flex"}
                    aria-pressed={markingROIs}>
              <Crosshair className="h-4 w-4 mr-2" />
              {markingROIs ? "Marking ROIs" : "Mark ROIs"}
            </Button>
            {/* While on, in sight: it is why the plots move together. */}
            {zoomTogether && (
              <Button onClick={() => setZoomTogether(false)} size="sm" variant="default" aria-pressed
                      title="Plots of one unit zoom together. Click to stop.">
                <ZoomIn className="h-4 w-4 mr-2" />
                Zoom together
              </Button>
            )}
            <LogScaleToggle log={dashboardSettings.isLogScale} className="hidden sm:flex"
              onChange={(log) => saveDashboardSettings({ ...dashboardSettings, isLogScale: log })} />
          </div>

          {/* Grid or rows means nothing on a phone (one column either way);
              its settings are in the View menu there. */}
          <div className="hidden items-center gap-2 sm:flex">
            <ToggleGroup
              type="single"
              value={dashboardSettings.layout}
              onValueChange={(value) => value && saveDashboardSettings({ ...dashboardSettings, layout: value as any })}
            >
              <ToggleGroupItem value="grid" aria-label="Grid layout">
                <Grid2X2 className="h-4 w-4" />
              </ToggleGroupItem>
              <ToggleGroupItem value="rows" aria-label="One histogram per row">
                <Rows2 className="h-4 w-4" />
              </ToggleGroupItem>
            </ToggleGroup>

            <Button onClick={() => setSettingsDialogOpen(true)} variant="outline" size="icon" aria-label="Histogram dashboard settings">
              <Settings className="h-4 w-4" />
            </Button>
          </div>
        </div>

        {browserOpen && !inCoinc && (
          <ChannelBrowser
            boards={boards}
            histograms={singles}
            statsFor={statsFor}
            running={running}
            onToggle={toggleChannel}
            onBoard={(id, show) => void showBoard(id, show)}
          />
        )}

        {/* Empty State */}
        {visibleHistograms.length === 0 && (
          <div className="flex flex-col items-center justify-center py-12 text-center">
            <div className="text-muted-foreground mb-4">
              <Grid2X2 className="h-12 w-12 mx-auto mb-2" />
              <h3 className="text-lg font-semibold">No histograms shown</h3>
              <p className="text-sm">Pick channels above — or “All” for a whole board.</p>
            </div>
            {!browserOpen && (
              <Button onClick={() => setBrowserOpen(true)}>
                <ListChecks className="h-4 w-4 mr-2" />
                Choose channels
              </Button>
            )}
          </div>
        )}

        {/* Histograms Grid */}
        {visibleHistograms.length > 0 && (
          <DndContext
            sensors={sensors}
            collisionDetection={closestCenter}
            onDragEnd={reorderHistograms}
          >
            <SortableContext
              items={visibleHistograms.map(h => h.id)}
              strategy={verticalListSortingStrategy}
            >
              <div className={`grid ${getGridClass()} gap-4`}>
                {visibleHistograms.map((config) => (
                  <SortableHistogramCard
                    key={config.id}
                    config={config}
                    title={titleOf(config)}
                    caenRegisters={isCaen(boards.find((b) => String(b.id) === config.boardId))}
                    roiIntegrals={roiIntegrals}
                    stats={config.coinc?.sum ? null : statsFor(config.boardId, config.channel)}
                    counts={entries[config.id]}
                    unavailable={failures[config.id]}
                    emptyReason={emptyReasons[config.id] || undefined}
                    running={running}
                    expanded={expandedId === config.id}
                    onAddROI={addROI}
                    onROIFromView={(id) => void roiFromView(id)}
                    calibrated={config.coinc?.sum ? undefined : calibStatus?.[config.boardId]?.[config.channel]?.calibrated}
                    markingROIs={markingROIs}
                    onMarkROI={(id, from, to, plot) => void markROI(id, from, to, plot)}
                    frameRect={frameRect}
                    onCalibrate={setCalibrating}
                    onResetZoom={resetZoom}
                    onToggleExpand={(id) => setExpandedId((cur) => (cur === id ? null : id))}
                    onHide={(id) => void hideHistogram(id)}
                    onZoomToROI={zoomToROI}
                    onToggleROI={(id, roi) => void toggleROI(id, roi)}
                    onEditHistogram={editHistogram}
                    onEditROI={editROI}
                    dashboardSettings={dashboardSettings}
                    getHistogramSize={getHistogramSize}
                    histogramRefs={histogramRefs}
                    splitsEvents={!config.coinc && !!eventClasses[config.boardId]}
                    onEventChoice={(id, choice) => void setEventChoice([id], choice)}
                  />
                ))}
              </div>
            </SortableContext>
          </DndContext>
        )}

        {/* Dialogs */}
        <HistogramDialog
          isOpen={histogramDialogOpen}
          onClose={() => setHistogramDialogOpen(false)}
          histogram={selectedHistogram}
          onSave={saveHistogram}
          onDelete={deleteHistogram}
          boards={boards}
        />

        <ROIDialog
          isOpen={roiDialogOpen}
          onClose={() => setRoiDialogOpen(false)}
          histogramId={selectedROI.histogramId}
          roi={selectedROI.roi}
          defaults={selectedROI.defaults}
          unit={(() => {
            const h = histograms.find((x) => x.id === selectedROI.histogramId)
            return h ? axisUnit(h) : undefined
          })()}
          onSave={saveROI}
          onDelete={deleteROI}
        />

        {/* Settings Dialog */}
        {calibrating && (
          <CalibrationDialog
            open={calibrating !== null}
            onOpenChange={(o) => { if (!o) setCalibrating(null) }}
            boardId={calibrating.boardId}
            channel={calibrating.channel}
            label={titleOf(calibrating)}
            psd={offersPsd(boards.find((b) => String(b.id) === calibrating.boardId))}
            running={running}
            zoom={zoomOf(calibrating)}
            zoomInKeV={!!calibStatus?.[calibrating.boardId]?.[calibrating.channel]?.calibrated}
            onSaved={() => void afterCalibration(calibrating.boardId, calibrating.channel)}
          />
        )}
        <Dialog open={rangeDialog !== null} onOpenChange={(open) => { if (!open) setRangeDialog(null) }}>
          <DialogContent className="sm:max-w-sm">
            <DialogHeader>
              <DialogTitle>Same range for all</DialogTitle>
            </DialogHeader>
            {rangeDialog && (() => {
              const units = shownUnits()
              const lo = Number(rangeDialog.lo), hi = Number(rangeDialog.hi)
              const valid = rangeDialog.lo !== "" && rangeDialog.hi !== "" && Number.isFinite(lo) && Number.isFinite(hi) && lo < hi
              const count = histogramsRef.current.filter((h) => h.visible && axisUnit(h) === rangeDialog.unit).length
              return (
                <form className="grid gap-3" onSubmit={(e) => {
                  e.preventDefault()
                  if (!valid) return
                  applyRange(lo, hi, rangeDialog.unit)
                  setRangeDialog(null)
                }}>
                  {units.length > 1 && (
                    <ToggleGroup type="single" value={rangeDialog.unit} className="justify-start"
                      onValueChange={(u) => { if (u) setRangeDialog({ unit: u as "keV" | "ADC", ...rangeOf(u as "keV" | "ADC") }) }}>
                      <ToggleGroupItem value="keV" size="sm">Calibrated (keV)</ToggleGroupItem>
                      <ToggleGroupItem value="ADC" size="sm">Uncalibrated (ADC)</ToggleGroupItem>
                    </ToggleGroup>
                  )}
                  <div className="flex items-end gap-2">
                    <div className="grid gap-1">
                      <Label htmlFor="range-lo">From</Label>
                      <Input id="range-lo" inputMode="decimal" value={rangeDialog.lo} autoFocus
                        onChange={(e) => setRangeDialog({ ...rangeDialog, lo: e.target.value })} />
                    </div>
                    <div className="grid gap-1">
                      <Label htmlFor="range-hi">To</Label>
                      <Input id="range-hi" inputMode="decimal" value={rangeDialog.hi}
                        onChange={(e) => setRangeDialog({ ...rangeDialog, hi: e.target.value })} />
                    </div>
                    <span className="pb-2 text-sm text-muted-foreground">{rangeDialog.unit}</span>
                  </div>
                  <p className="text-sm text-muted-foreground">
                    {count} plot{count === 1 ? "" : "s"}{units.length > 1 ? ` in ${rangeDialog.unit}` : ""}.
                  </p>
                  {rangeDialog.lo !== "" && rangeDialog.hi !== "" && Number.isFinite(lo) && Number.isFinite(hi) && !(lo < hi) && (
                    <p className="text-sm text-destructive">From must be below To.</p>
                  )}
                  <DialogFooter>
                    <Button type="submit" disabled={!valid}>Apply</Button>
                  </DialogFooter>
                </form>
              )
            })()}
          </DialogContent>
        </Dialog>
        <Dialog open={settingsDialogOpen} onOpenChange={setSettingsDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Dashboard settings</DialogTitle>
            </DialogHeader>
            <div className="grid gap-4 py-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="flex flex-col gap-2">
                  <Label>Grid columns</Label>
                  <Slider
                    value={[dashboardSettings.gridCols]}
                    onValueChange={(value) => saveDashboardSettings({ ...dashboardSettings, gridCols: value[0] })}
                    min={1}
                    max={6}
                    step={1}
                  />
                  <span className="text-xs text-muted-foreground">{dashboardSettings.gridCols} columns</span>
                </div>

                <div className="flex flex-col gap-2">
                  <Label>Update interval (ms)</Label>
                  <Input
                    type="number"
                    value={dashboardSettings.updateInterval}
                    onChange={(e) => {
                      // Minimum 1 second (1000ms), round to nearest 100ms
                      const value = Math.max(1000, Math.round(Number(e.target.value) / 100) * 100)
                      saveDashboardSettings({ ...dashboardSettings, updateInterval: value })
                    }}
                    min={1000}
                    max={60000}
                    step={100}
                  />
                  <span className="text-xs text-muted-foreground">Minimum: 1000ms (1 second), Steps: 100ms</span>
                </div>
              </div>

              {/* Rebin Factor in Settings */}
              <div className="flex flex-col gap-2">
                <Label>Rebin factor</Label>
                <Input
                  type="number"
                  value={dashboardSettings.rebinFactor}
                  onChange={(e) => {
                    const value = Math.max(1, Math.min(1000, Number(e.target.value)))
                    saveDashboardSettings({ ...dashboardSettings, rebinFactor: value })
                  }}
                  min={1}
                  max={1000}
                />
                <span className="text-xs text-muted-foreground">Range: 1-1000</span>
              </div>

              <div className="space-y-2">
                <div className="flex items-center gap-2">
                  <Label>Y scale</Label>
                  <LogScaleToggle log={dashboardSettings.isLogScale}
                    onChange={(log) => saveDashboardSettings({ ...dashboardSettings, isLogScale: log })} />
                </div>

                <div className="flex items-center space-x-2">
                  <Checkbox
                    id="dash-showLabels"
                    checked={dashboardSettings.showLabels}
                    onCheckedChange={(checked) =>
                      saveDashboardSettings({ ...dashboardSettings, showLabels: checked as boolean })
                    }
                  />
                  <Label htmlFor="dash-showLabels">Show axis titles</Label>
                </div>

                <div className="flex items-center space-x-2">
                  <Checkbox
                    id="dash-showROIs"
                    checked={dashboardSettings.showROIs}
                    onCheckedChange={(checked) =>
                      saveDashboardSettings({ ...dashboardSettings, showROIs: checked as boolean })
                    }
                  />
                  <Label htmlFor="dash-showROIs">Show ROIs</Label>
                </div>

                <div className="flex items-center space-x-2">
                  <Checkbox
                    id="dash-showIntegrals"
                    checked={dashboardSettings.showIntegrals}
                    onCheckedChange={(checked) =>
                      saveDashboardSettings({ ...dashboardSettings, showIntegrals: checked as boolean })
                    }
                  />
                  <Label htmlFor="dash-showIntegrals">Show integrals</Label>
                </div>

                <div className="flex items-center space-x-2">
                  <Checkbox
                    id="dash-autoUpdate"
                    checked={dashboardSettings.autoUpdate}
                    onCheckedChange={(checked) =>
                      saveDashboardSettings({ ...dashboardSettings, autoUpdate: checked as boolean })
                    }
                  />
                  <Label htmlFor="dash-autoUpdate">Auto update</Label>
                </div>
              </div>
            </div>
            <DialogFooter>
              <Button onClick={() => setSettingsDialogOpen(false)}>Close</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </div>
    </div>
  )
}
