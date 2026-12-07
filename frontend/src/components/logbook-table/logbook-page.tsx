'use client'

import { RunMetadata, createColumns } from "./columns"
import { useRunFields, useRunTypes } from "@/components/run-parameters"
import { DataTable } from "./data-table"

import { getRunMetadataAll, type AlertEvent } from '@/lib/api'
import { getAlertsByRun } from '@/lib/run-alerts'
import React from 'react'

function sameAlerts(a: Map<number, AlertEvent[]>, b: Map<number, AlertEvent[]>): boolean {
    if (a.size !== b.size) return false
    let same = true
    a.forEach((events, run) => {
        const other = b.get(run)
        if (!other || JSON.stringify(other) !== JSON.stringify(events)) same = false
    })
    return same
}

export function Logbook() {
    const [data, setData] = React.useState<RunMetadata[]>([])
    const [loading, setLoading] = React.useState(true)
    const [failed, setFailed] = React.useState(false)
    // Runs with alerts are flagged in the table (a failed run used to look
    // like every other). Optional: a failure here leaves the table as it was.
    const [alertsByRun, setAlertsByRun] = React.useState<Map<number, AlertEvent[]>>(new Map())

    // The first load shows "Loading…"; a reload after a flag, note or edit
    // updates the rows in place, so the page, sort, ticked rows and an open
    // note editor stay as they are.
    const loaded = React.useRef(false)
    const fetchData = React.useCallback(async () => {
        if (!loaded.current) setLoading(true)
        try {
            const response = (await getRunMetadataAll()).data
            setData(response)
            setFailed(false)
            loaded.current = true
            // The same alerts keep the same map: new column definitions would
            // remount the cells (and close a note being edited).
            getAlertsByRun().then((next) => setAlertsByRun((prev) => sameAlerts(prev, next) ? prev : next)).catch((error) => {
                console.error('Failed to fetch the alerts per run:', error)
            })
        } catch (error) {
            console.error('Failed to fetch Data:', error)
            // A failed first load is not "No runs yet".
            if (!loaded.current) setFailed(true)
        } finally {
            setLoading(false)
        }
    }, [])

    const runFields = useRunFields()
    const runTypes = useRunTypes()

    // Initial data load
    React.useEffect(() => {
        fetchData()
    }, [fetchData])

    const columns = React.useMemo(() =>
        createColumns({ onDataUpdate: fetchData, alertsByRun, runFields, runTypes }),
        [fetchData, alertsByRun, runFields, runTypes])

    if (loading) {
        return <div>Loading…</div>
    }
    if (failed) {
        return (
            <p role="alert" className="text-sm text-destructive">
                The runs did not load.{" "}
                <button type="button" className="underline underline-offset-2" onClick={() => { void fetchData() }}>Try again</button>
            </p>
        )
    }

    return (
        // The page heading is the route's PageHeader (app/logbook/page.tsx).
        <div className="mx-auto w-full max-w-[1600px]">
            <DataTable
                columns={columns}
                data={data}
                onDataChange={fetchData}
            />
        </div>
    )
}
