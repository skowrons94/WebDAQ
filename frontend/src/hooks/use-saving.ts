'use client'

import { useEffect, useState } from 'react'
import { useToast } from '@/components/ui/use-toast'
import {
  getCoincConfig,
  getCoincStatus,
  getCurrentStatus,
  getFileBandwidth,
  getSaveData,
  getStatsRunStatus,
  getWaveformStatusPerBoard,
  putCoincConfig,
  runGoingRefusal,
  setSaveData,
  type CoincConfig,
} from '@/lib/api'
import { hasWritingGate, saveMode, type SaveMode } from '@/lib/save-mode'
import { recordingState } from '@/lib/measurement'
import { useRunStatus } from '@/hooks/use-run-status'
import { useRunBadge } from '@/hooks/use-run-badge'
import useRunControlStore from '@/store/run-control-store'

const DETAILS_POLL_MS = 3000

export interface WriteDetails {
  writeMBs: number | null
  waveforms: number
  waveformBoards: number
  currentLog: boolean
  statsLog: boolean
  statsCount: number
}

/**
 * Whether the run is saved, as asked and as seen: the server's saving flag,
 * what a saved run keeps (raw data, coincidence file, both), and what is
 * actually written. The Overview's run card switches it; the run panel starts
 * with it. Read once for both (RunControl).
 */
export function useSaving(isRunning: boolean, elapsed: number) {
  const { toast } = useToast()
  const known = useRunStatus((st) => st.known)
  const unreachable = useRunStatus((st) => st.unreachable)
  const runBadge = useRunBadge()
  const checking = !known || unreachable

  const [saveData, setSaveDataState] = useState(false)
  // Until the server has said, saving is neither on nor off.
  const [saveKnown, setSaveKnown] = useState(false)
  const setSaving = (save: boolean) => { setSaveDataState(save); setSaveKnown(true) }

  // What is written, as seen, not as asked: the file bandwidth and the per-run logs.
  const [details, setDetails] = useState<WriteDetails>({
    writeMBs: null, waveforms: 0, waveformBoards: 0, currentLog: false, statsLog: false, statsCount: 0,
  })
  useEffect(() => {
    let alive = true
    // One poll at a time, each with a deadline: a server that hangs on one
    // of these must not pile polls up behind it.
    let busy = false
    const within = <T,>(p: Promise<T>): Promise<T | null> => Promise.race([
      p.catch(() => null),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), 8000)),
    ])
    const poll = async () => {
      if (busy) return
      busy = true
      const [bw, save, waves, current, stats] = await Promise.all([
        within(getFileBandwidth()),
        within(getSaveData()),
        within(getWaveformStatusPerBoard()),
        within(getCurrentStatus()),
        within(getStatsRunStatus()),
      ]).finally(() => { busy = false })
      if (!alive) return
      // Keep the page's copy of saving in step: Start posts it back, and a
      // stale "off" (left by a Tuner run, say) would start a run unsaved.
      if (save !== null && save !== undefined) setSaving(Boolean(save))
      setDetails((d) => ({
        writeMBs: typeof bw === 'number' && Number.isFinite(bw) ? bw : d.writeMBs,
        waveforms: waves ? Object.values(waves as Record<string, boolean>).filter(Boolean).length : d.waveforms,
        waveformBoards: waves ? Object.keys(waves).length : d.waveformBoards,
        // The per-run current log, not the device: it only starts with a saved run.
        currentLog: current ? Boolean(current.running) : d.currentLog,
        statsLog: stats ? Boolean(stats.collecting) : d.statsLog,
        statsCount: stats ? Number(stats.enabled_paths_count ?? 0) : d.statsCount,
      }))
    }
    poll()
    const id = setInterval(poll, DETAILS_POLL_MS)
    return () => { alive = false; clearInterval(id) }
  }, [])

  // What a saved run keeps: the raw data, the coincidence file, or both
  // (services/coincidences.py). Read at each start and stop, and when the
  // window comes back (gates are set to write on the Coincidences page).
  const [coinc, setCoinc] = useState<CoincConfig | null>(null)
  // Save is "coincidences" and the next run cannot keep only that file: why
  // Start will be refused.
  const [startRefused, setStartRefused] = useState<string | null>(null)
  // With the coincidence file the run's only record, what reaches the disk is
  // that file: its size, while the run goes.
  const [coincBytes, setCoincBytes] = useState<number | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => {
      getCoincConfig().then((cfg) => { if (alive) setCoinc(cfg) }).catch(() => {})
      getCoincStatus().then((st) => {
        if (!alive) return
        setStartRefused(isRunning ? null : st.start_refused ?? null)
        setCoincBytes(isRunning && st.file?.writing ? st.file.bytes : null)
      }).catch(() => {})
    }
    load()
    window.addEventListener('focus', load)
    const timer = isRunning ? setInterval(load, 5000) : undefined
    return () => { alive = false; window.removeEventListener('focus', load); if (timer) clearInterval(timer) }
  }, [isRunning])

  const mode = saveMode(saveData, coinc)
  const coincidencesOnly = mode === 'coinc'
  const offerCoincidences = hasWritingGate(coinc)

  // Saving is switched before Start; the server refuses it during a run.
  const toggleSaving = async (checked: boolean) => {
    const previous = saveData
    setSaving(checked)   // optimistic: the switch must feel immediate
    useRunControlStore.getState().update({ saving: checked })
    try {
      await setSaveData(checked)
    } catch (error) {
      console.error('Failed to change data saving:', error)
      setSaving(previous)
      useRunControlStore.getState().update({ saving: previous })
      const refusal = runGoingRefusal(error)
      toast({ title: refusal ? 'A run is going' : 'Saving not changed', description: refusal, variant: 'destructive' })
    }
  }

  /** What a saved run keeps, when a gate writes the coincidence file. */
  const changeSave = async (next: SaveMode) => {
    if (next === 'none') return toggleSaving(false)
    if (coinc) {
      const raw = next !== 'coinc'
      const file = next !== 'raw'
      if (coinc.raw_data !== raw || coinc.coincidence_file !== file) {
        try {
          // Only the Save choice changes: the gates are read fresh, so a
          // colleague's gate change since this page loaded is kept.
          const fresh = await getCoincConfig()
          setCoinc(await putCoincConfig({ ...fresh, raw_data: raw, coincidence_file: file }, fresh.revision))
        } catch (error: any) {
          toast({ title: 'Not changed', description: error?.response?.data?.error ?? String(error), variant: 'destructive' })
          return
        }
      }
    }
    if (!saveData) await toggleSaving(true)
  }

  const recording = recordingState({
    known: !checking,
    running: isRunning,
    tuning: runBadge.tuning,
    saveRequested: checking || !saveKnown ? null : saveData,
    writeRate: details.writeMBs === null ? null : details.writeMBs * 1024 * 1024,
    elapsedS: elapsed,
    coincidencesOnly,
  })

  const waveformText = details.waveforms > 0
    ? `waveforms (${details.waveforms} of ${details.waveformBoards} board${details.waveformBoards === 1 ? '' : 's'})`
    : ''
  // What else goes into the run directory, as seen. Nothing is written with
  // saving off, so nothing is listed then.
  const alsoWritten = !saveData ? ''
    : isRunning
      ? [details.currentLog && 'beam current', details.statsLog && (details.statsCount ? `${details.statsCount} monitored value${details.statsCount === 1 ? '' : 's'}` : 'stats.csv (no values chosen)'), waveformText].filter(Boolean).join(', ')
      : waveformText

  return {
    alsoWritten,
    saveData, setSaveData: setSaving, saveKnown, checking, details,
    mode, coincidencesOnly, offerCoincidences, startRefused, coincBytes,
    toggleSaving, changeSave, recording,
  }
}

export type Saving = ReturnType<typeof useSaving>
