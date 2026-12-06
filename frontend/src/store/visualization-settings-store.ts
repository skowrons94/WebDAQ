import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { readViewCache, writeViewCache } from '@/lib/api'


export interface BoardChannelSelection {
    boardId: string
    channels: number[]
}

export type BeamPanelPlacement = 'beside-controls' | 'top' | 'status' | 'below-status'

export interface VisualizationSettings {
    theme: 'light' | 'dark' | 'system'
    showStats: boolean
    showHistograms: boolean
    showWaveforms: boolean
    showPSD: boolean
    showStatus: boolean
    showCurrent: boolean
    currentEnabled: boolean
    /** Ask before a run is stopped (this browser). */
    confirmStop: boolean
    showROIs: boolean
    showMetrics: boolean
    beamPanelPlacement: BeamPanelPlacement
    selectedBoardsChannelsPSD: BoardChannelSelection[]
    selectedBoardsChannelsWaveform: BoardChannelSelection[]
}

interface VisualizationStore {
    settings: VisualizationSettings
    hydrated: boolean
    updateSettings: (settings: Partial<VisualizationSettings>) => void
    resetSettings: () => void
    updateBoardChannelSelection: (type: 'PSD' | 'Waveform', boardId: string, channels: number[]) => void
    removeBoardSelection: (type: 'PSD' | 'Waveform', boardId: string) => void
    clearAllSelections: (type: 'PSD' | 'Waveform') => void
    hydrateFromServer: () => Promise<void>
}

const DEFAULT_SETTINGS: VisualizationSettings = {
    theme: 'system',
    showStats: true,
    showHistograms: true,
    showWaveforms: true,
    showPSD: true,
    showStatus: true,
    showCurrent: true,
    currentEnabled: true,
    confirmStop: true,
    showROIs: true,
    showMetrics: true,
    beamPanelPlacement: 'beside-controls',
    selectedBoardsChannelsPSD: [],
    selectedBoardsChannelsWaveform: []
}

let saveTimeout: ReturnType<typeof setTimeout> | null = null
const persistChannelsToServer = (settings: VisualizationSettings) => {
    if (typeof window === 'undefined') return
    if (saveTimeout) clearTimeout(saveTimeout)
    saveTimeout = setTimeout(() => {
        writeViewCache('visualization-channels', {
            selectedBoardsChannelsPSD: settings.selectedBoardsChannelsPSD,
            selectedBoardsChannelsWaveform: settings.selectedBoardsChannelsWaveform,
        }).catch(err => { if (err?.response?.status !== 403) console.error('Failed to persist channel selections:', err) })
    }, 400)
}

export const useVisualizationStore = create<VisualizationStore>()(
    persist(
        (set, get) => ({
            settings: DEFAULT_SETTINGS,
            hydrated: false,
            updateSettings: (newSettings) =>
                set((state) => ({
                    settings: { ...state.settings, ...newSettings }
                })),
            resetSettings: () => set({ settings: DEFAULT_SETTINGS }),
            updateBoardChannelSelection: (type: 'PSD' | 'Waveform', boardId: string, channels: number[]) =>
                set((state: { settings: VisualizationSettings }) => {
                    const key = type === 'PSD' ? 'selectedBoardsChannelsPSD' : 'selectedBoardsChannelsWaveform'
                    const existingSelections = state.settings[key] || []
                    const existingIndex = existingSelections.findIndex((sel: BoardChannelSelection) => sel.boardId === boardId)

                    let newSelections: BoardChannelSelection[]
                    if (existingIndex >= 0) {
                        newSelections = [...existingSelections]
                        if (channels.length === 0) {
                            newSelections.splice(existingIndex, 1)
                        } else {
                            newSelections[existingIndex] = { boardId, channels }
                        }
                    } else if (channels.length > 0) {
                        newSelections = [...existingSelections, { boardId, channels }]
                    } else {
                        newSelections = existingSelections
                    }

                    const nextSettings = { ...state.settings, [key]: newSelections }
                    persistChannelsToServer(nextSettings)
                    return { settings: nextSettings }
                }),
            removeBoardSelection: (type: 'PSD' | 'Waveform', boardId: string) =>
                set((state: { settings: VisualizationSettings }) => {
                    const key = type === 'PSD' ? 'selectedBoardsChannelsPSD' : 'selectedBoardsChannelsWaveform'
                    const newSelections = (state.settings[key] || []).filter((sel: BoardChannelSelection) => sel.boardId !== boardId)
                    const nextSettings = { ...state.settings, [key]: newSelections }
                    persistChannelsToServer(nextSettings)
                    return { settings: nextSettings }
                }),
            clearAllSelections: (type: 'PSD' | 'Waveform') =>
                set((state: { settings: VisualizationSettings }) => {
                    const key = type === 'PSD' ? 'selectedBoardsChannelsPSD' : 'selectedBoardsChannelsWaveform'
                    const nextSettings = { ...state.settings, [key]: [] }
                    persistChannelsToServer(nextSettings)
                    return { settings: nextSettings }
                }),
            hydrateFromServer: async () => {
                if (get().hydrated) return
                try {
                    const data = await readViewCache<Record<string, unknown>>('visualization-channels')
                    if (data) {
                        const psd = Array.isArray(data.selectedBoardsChannelsPSD) ? data.selectedBoardsChannelsPSD : []
                        const wave = Array.isArray(data.selectedBoardsChannelsWaveform) ? data.selectedBoardsChannelsWaveform : []
                        const local = get().settings
                        // Nothing kept by the server yet (these saves used to be
                        // refused): this browser's choice stands, and is saved.
                        if (!psd.length && !wave.length
                            && (local.selectedBoardsChannelsPSD.length || local.selectedBoardsChannelsWaveform.length)) {
                            set({ hydrated: true })
                            persistChannelsToServer(local)
                            return
                        }
                        set((state) => ({
                            settings: { ...state.settings, selectedBoardsChannelsPSD: psd, selectedBoardsChannelsWaveform: wave },
                            hydrated: true,
                        }))
                    } else {
                        set({ hydrated: true })
                    }
                } catch (err) {
                    console.error('Failed to hydrate visualization channels from server:', err)
                    set({ hydrated: true })
                }
            }
        }),
        {
            name: 'visualization-settings'
        }
    )
)
