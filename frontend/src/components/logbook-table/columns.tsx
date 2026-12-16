"use client"

import { useState, useEffect } from "react"
import { ColumnDef } from "@tanstack/react-table"
import { MoreHorizontal, ArrowUpDown, ArrowUpRight, AlertTriangle } from "lucide-react"
import Link from "next/link"

import { Button } from "@/components/ui/button"
import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuItem,
    DropdownMenuLabel,
    DropdownMenuSeparator,
    DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
    Dialog,
    DialogContent,
    DialogDescription,
    DialogFooter,
    DialogHeader,
    DialogTitle,
} from "@/components/ui/dialog"
import {
    Form,
    FormControl,
    FormField,
    FormItem,
    FormLabel,
    FormMessage,
} from "@/components/ui/form"
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from "@/components/ui/select"
import { Input } from "@/components/ui/input"
import { useToast } from "@/components/ui/use-toast"
import { serverMessage } from "@/lib/logbook"
import { formatDate, formatTime, todayMidnight } from "@/lib/datetime"
import { Textarea } from "@/components/ui/textarea"
import { addRunMetadata, updateRunFlag, updateRunNotes, type AlertEvent, type RunField, type RunParameters, type RunType } from "@/lib/api"
import { runTypeChoices, runTypeLabel } from "@/lib/run-parameters"
import {
    RunParameterInputs, fieldLabel, parameterInputs, parameterPayload, parameterProblem, refusedText,
} from "@/components/run-parameters"
import { alertCount } from "@/lib/run-alerts"
import { chargeUnitFor, formatChargeIn, type ChargeUnit } from "@/lib/format-charge"

// The unit of the Charge column, worked out once per set of rows.
const chargeUnits = new WeakMap<object, ChargeUnit>()
function columnChargeUnit(rows: Array<{ original: { accumulated_charge?: number | null } }>): ChargeUnit {
    let unit = chargeUnits.get(rows)
    if (!unit) {
        unit = chargeUnitFor(rows.map((r) => r.original.accumulated_charge))
        chargeUnits.set(rows, unit)
    }
    return unit
}
import { useRunStatus } from "@/hooks/use-run-status"
import { formatElapsed, useElapsed } from "@/components/run-status-indicator"
import { useForm } from "react-hook-form"
import { runRowNote, runRowState, runHref } from "@/lib/run-rows"
import { useAccount } from "@/hooks/use-account"

export type RunMetadata = {
    id: string
    run_number: number
    start_time: string
    end_time: string
    /** data/run<N>/ exists (see lib/run-rows). */
    has_data?: boolean
    notes: string
    target_name: string
    terminal_voltage: number
    probe_voltage: number
    /** The experiment's run parameters as this run recorded them. */
    parameters?: RunParameters
    run_type: string
    accumulated_charge: number
    user_id: number
    flag: string
    /** Taken in demo or test mode: not measured data. */
    simulated?: boolean
}

interface EditRunFormData {
    run_number: number
    target_name: string
    run_type: string
    parameters: Record<string, string>
}

interface EditRunFormProps {
    runData: RunMetadata
    /** The run parameters of the experiment: what can be entered. */
    runFields: RunField[]
    runTypes: RunType[]
    onSubmit: (data: EditRunFormData) => void
    onCancel: () => void
    /** A save is on its way: Save waits. */
    saving?: boolean
}

const EditRunForm = ({ runData, runFields, runTypes, onSubmit, onCancel, saving = false }: EditRunFormProps) => {
    const form = useForm({
        defaultValues: {
            run_number: runData.run_number,
            target_name: runData.target_name ?? "",
            run_type: runData.run_type ?? "",
        },
    })
    // Outside the form library: the list of parameters is the experiment's.
    const [parameters, setParameters] = useState(() => parameterInputs(runFields, runData.parameters))
    const problem = parameterProblem(runFields, parameters)
    const submit = (data: { run_number: number; target_name: string; run_type: string }) => {
        if (problem || saving) return
        // Always this run: the number is shown, not edited (an edited number
        // relabelled another run).
        onSubmit({ ...data, run_number: runData.run_number, parameters: parameterPayload(runFields, parameters) })
    }

    return (
        <Form {...form}>
            <form onSubmit={form.handleSubmit(submit)} className="space-y-4">
                <FormField
                    control={form.control}
                    name="run_number"
                    render={({ field }) => (
                        <FormItem>
                            <FormLabel>Run number</FormLabel>
                            <FormControl>
                                <Input type="number" {...field} value={runData.run_number} readOnly disabled />
                            </FormControl>
                            <FormMessage />
                        </FormItem>
                    )}
                />
                <FormField
                    control={form.control}
                    name="target_name"
                    render={({ field }) => (
                        <FormItem>
                            <FormLabel>Run name</FormLabel>
                            <FormControl>
                                <Input {...field} />
                            </FormControl>
                            <FormMessage />
                        </FormItem>
                    )}
                />
                <RunParameterInputs
                    fields={runFields}
                    values={parameters}
                    onChange={(key, value) => setParameters((p) => ({ ...p, [key]: value }))}
                    idPrefix={`edit-run-${runData.run_number}`}
                />
                {problem && <p role="alert" className="text-sm text-destructive">{problem}</p>}
                <FormField
                    control={form.control}
                    name="run_type"
                    render={({ field }) => (
                        <FormItem>
                            <FormLabel>Run type</FormLabel>
                            <Select onValueChange={field.onChange} defaultValue={field.value}>
                                <FormControl>
                                    <SelectTrigger>
                                        <SelectValue placeholder="Select run type" />
                                    </SelectTrigger>
                                </FormControl>
                                <SelectContent>
                                    {runTypeChoices(runTypes, runData.run_type).map((type) => (
                                        <SelectItem key={type.value} value={type.value}>{type.label}</SelectItem>
                                    ))}
                                </SelectContent>
                            </Select>
                            <FormMessage />
                        </FormItem>
                    )}
                />
                <DialogFooter>
                    <Button variant="outline" type="button" onClick={onCancel}>Cancel</Button>
                    <Button type="submit" disabled={!!problem || saving}>{saving ? "Saving…" : "Save changes"}</Button>
                </DialogFooter>
            </form>
        </Form>
    )
}

interface ColumnsProps {
    onDataUpdate?: () => void;
    /** Alert events by run number: a run that had any is flagged. */
    alertsByRun?: Map<number, AlertEvent[]>;
    /** The run parameters of the experiment: one column each, and the edit form's inputs. */
    runFields?: RunField[];
    /** The kinds of run the experiment tells apart. */
    runTypes?: RunType[];
}

// Reusable sortable header with friendly label.
// Numbers are right-aligned in their cells, and so are their headers, so a
// header stands over its column's digits.
const sortableHeader = (label: string, align: "left" | "right" = "left") =>
    function SortableHeader({ column }: any) {
        const sorted = column.getIsSorted()
        const button = (
            <Button
                variant="ghost"
                size="sm"
                onClick={() => column.toggleSorting(sorted === "asc")}
                className={`${align === "right" ? "-mr-2 text-right" : "-ml-2 text-left"} h-auto min-h-8 whitespace-normal py-1 data-[state=open]:bg-accent`}
            >
                {label}
                <ArrowUpDown
                    className={`ml-2 h-3.5 w-3.5 ${sorted ? "opacity-100" : "opacity-40"}`}
                />
            </Button>
        )
        return align === "right" ? <div className="flex justify-end">{button}</div> : button
    }

/** "1h 05m", "4m 09s", "12s". */
function prettyDuration(seconds: number): string {
    const h = Math.floor(seconds / 3600)
    const m = Math.floor((seconds % 3600) / 60)
    const s = seconds % 60
    return h > 0
        ? `${h}h ${m.toString().padStart(2, "0")}m`
        : m > 0
            ? `${m}m ${s.toString().padStart(2, "0")}s`
            : `${s}s`
}

/** The run being taken has no end time yet: its duration is the live elapsed
 *  time, the same clock as the header's. */
function LiveDuration({ run }: { run: RunMetadata }) {
    const isRunning = useRunStatus((s) => s.isRunning)
    const current = useRunStatus((s) => s.runNumber)
    const saving = useRunStatus((s) => s.saving)
    const startTime = useRunStatus((s) => s.startTime)
    const now = { isRunning, runNumber: current, saving }
    const live = runRowState(run, now) === "live"
    const elapsed = useElapsed(live, startTime)
    if (!live) {
        // Not running and never ended: say why there is no duration.
        const note = runRowNote(run, now)
        return note
            ? <div className="text-right text-xs text-warning">{note}</div>
            : <div className="text-muted-foreground text-right">—</div>
    }
    return (
        <div className="text-right text-sm tabular-nums" title="Still running">
            <span className="font-mono">{formatElapsed(elapsed)}</span>
            <span className="ml-1 text-xs text-muted-foreground">running</span>
        </div>
    )
}

/** Runs that started today, yesterday or in the last 7 days, on the
 *  installation's clock (as the dates in the table are). */
export function startedWithin(start: string | null | undefined, range: string | undefined, now: Date = new Date()): boolean {
    if (!range || range === "all") return true
    if (!start) return false
    const t = new Date(start).getTime()
    if (Number.isNaN(t)) return false
    const today = todayMidnight(0, now).getTime()
    if (range === "today") return t >= today
    if (range === "yesterday") return t >= todayMidnight(-1, now).getTime() && t < today
    if (range === "7d") return t >= todayMidnight(-6, now).getTime()
    return true
}

export const COLUMN_LABELS: Record<string, string> = {
    run_number: "Run number",
    start_time: "Start time",
    end_time: "End time",
    duration: "Duration",
    accumulated_charge: "Accumulated charge",
    target_name: "Run name",
    run_type: "Run type",
    flag: "Flag",
    notes: "Notes",
    actions: "Actions",
}

/** The column id of a run parameter: a prefix keeps it clear of the fixed columns. */
export const parameterColumnId = (key: string) => `param_${key}`

// One column per run parameter of the experiment. A run that recorded the
// parameter under another unit than today's shows that unit next to its value.
const parameterColumns = (runFields: RunField[]): ColumnDef<RunMetadata>[] => runFields.map((field) => ({
    id: parameterColumnId(field.key),
    accessorFn: (row: RunMetadata) => row.parameters?.[field.key]?.value ?? null,
    meta: { label: fieldLabel(field) },
    header: sortableHeader(fieldLabel(field), field.type === "number" ? "right" : "left"),
    cell: ({ row }: { row: { original: RunMetadata } }) => {
        const entry = row.original.parameters?.[field.key]
        const otherUnit = entry?.unit && entry.unit !== field.unit ? ` ${entry.unit}` : ""
        return (
            <div className={field.type === "number" ? "text-right tabular-nums text-sm" : "text-sm"}>
                {entry?.value ?? "—"}{otherUnit}
            </div>
        )
    },
}))

export const createColumns = ({ onDataUpdate, alertsByRun, runFields = [], runTypes = [] }: ColumnsProps = {}): ColumnDef<RunMetadata>[] => [
    {
        accessorKey: "run_number",
        meta: { label: COLUMN_LABELS.run_number },
        header: sortableHeader("Run #"),
        cell: ({ row }) => {
            // A run during which an alert fired (a board failure, a stall…) is
            // marked: otherwise it reads as clean as any other.
            const alerts = alertsByRun?.get(row.original.run_number)?.length ?? 0
            // A run of demo or test mode: no hardware was read. Said in the
            // list too, where it would otherwise look like any measurement.
            const simulated = row.original.simulated === true
            const label = `Open run ${row.original.run_number}`
                + (simulated ? " (simulated)" : "")
                + (alerts ? ` (${alertCount(alerts)} during this run)` : "")
            return (
                <Button
                    asChild
                    variant="ghost"
                    size="sm"
                    className="h-8 w-full justify-center gap-1.5 px-2 font-mono"
                >
                    <Link
                        href={runHref(row.original.run_number)}
                        aria-label={label}
                        title={[simulated ? "Simulated data" : "",
                                alerts ? `${alertCount(alerts)} during this run` : ""].filter(Boolean).join(" · ") || undefined}
                    >
                        {alerts > 0 && <AlertTriangle className="h-3.5 w-3.5 text-destructive" aria-hidden="true" />}
                        {row.original.run_number}
                        {simulated && (
                            <span className="rounded border border-warning/50 bg-warning/10 px-1 font-sans text-[10px] font-medium uppercase leading-4 tracking-wide text-foreground">
                                sim
                            </span>
                        )}
                        <ArrowUpRight className="h-3.5 w-3.5" />
                    </Link>
                </Button>
            )
        },
        size: 80,
    },
    {
        accessorKey: "start_time",
        meta: { label: COLUMN_LABELS.start_time },
        header: sortableHeader("Start"),
        // Date filter (drives the date dropdown): local calendar days.
        filterFn: (row, columnId, value) => startedWithin(row.getValue(columnId) as string, value as string),
        cell: ({ row }) => {
            if (!row.original.start_time) return <div className="text-muted-foreground">—</div>
            // The installation's format, the date and the time apart: a split
            // of the whole text at spaces dropped "PM" and cut "22.10.2026, 21:45".
            const day = formatDate(row.original.start_time)
            const time = formatTime(row.original.start_time, { seconds: false })
            return (
                <div className="whitespace-nowrap text-sm tabular-nums">
                    {day}{" "}
                    <span className="text-muted-foreground">{time}</span>
                </div>
            )
        },
    },
    {
        accessorKey: "end_time",
        meta: { label: COLUMN_LABELS.end_time },
        header: sortableHeader("End"),
        cell: ({ row }) => {
            if (!row.original.end_time) return <div className="text-muted-foreground">—</div>
            // The installation's format, the date and the time apart: a split
            // of the whole text at spaces dropped "PM" and cut "22.10.2026, 21:45".
            const day = formatDate(row.original.end_time)
            const time = formatTime(row.original.end_time, { seconds: false })
            return (
                <div className="whitespace-nowrap text-sm tabular-nums">
                    {day}{" "}
                    <span className="text-muted-foreground">{time}</span>
                </div>
            )
        },
    },
    {
        id: "duration",
        meta: { label: COLUMN_LABELS.duration },
        header: sortableHeader("Duration", "right"),
        accessorFn: (row) => {
            if (!row.start_time || !row.end_time) return 0
            return Math.floor(
                (new Date(row.end_time).getTime() - new Date(row.start_time).getTime()) / 1000,
            )
        },
        cell: ({ row }) => {
            const start = row.original.start_time ? new Date(row.original.start_time) : null
            const end = row.original.end_time ? new Date(row.original.end_time) : null
            if (start && !end) return <LiveDuration run={row.original} />
            if (!start || !end) return <div className="text-muted-foreground text-right">—</div>
            const seconds = Math.max(0, Math.floor((end.getTime() - start.getTime()) / 1000))
            return <div className="text-right text-sm tabular-nums" title={prettyDuration(seconds)}>{seconds} s</div>
        },
    },
    {
        accessorKey: "accumulated_charge",
        meta: { label: COLUMN_LABELS.accumulated_charge },
        header: sortableHeader("Charge", "right"),
        // One unit for the whole column, by its largest charge (the rule of
        // lib/format-charge.ts), so rows do not mix mC and µC.
        cell: ({ row, table }) => (
            <div className="whitespace-nowrap text-right tabular-nums text-sm">
                {formatChargeIn(row.original.accumulated_charge, columnChargeUnit(table.getCoreRowModel().rows))}
            </div>
        ),
    },
    {
        accessorKey: "target_name",
        meta: { label: COLUMN_LABELS.target_name },
        header: sortableHeader("Run name"),
        cell: ({ row }) => (
            // A long run name wraps instead of pushing the flag off the
            // right edge of a 1440 px screen.
            <div className="min-w-[8rem] max-w-[15rem] whitespace-normal break-words text-sm font-medium">{row.original.target_name || "—"}</div>
        ),
    },
    // The flag and the notes right after the run name: the columns people
    // set and write in, in view without scrolling the table sideways.
    {
        accessorKey: "flag",
        meta: { label: COLUMN_LABELS.flag },
        header: sortableHeader("Flag"),
        filterFn: (row, columnId, value) =>
            !value || value === "all" ? true : (row.getValue(columnId) || "unknown") === value,
        cell: ({ row }) => {
            const [flag, setFlag] = useState(row.original.flag || "unknown")
            const viewer = !useAccount().canOperate

            useEffect(() => {
                setFlag(row.original.flag || "unknown")
            }, [row.original.flag])

            const handleFlagChange = async (newFlag: string) => {
                try {
                    await updateRunFlag(row.original.run_number, newFlag)
                    setFlag(newFlag)
                    onDataUpdate?.()
                } catch (error) {
                    console.error("Failed to update flag:", error)
                }
            }

            const flagClass =
                flag === "good"
                    ? "text-success bg-success/10 border-success"
                    : flag === "bad"
                        ? "text-destructive bg-destructive/10 border-destructive"
                        // "Unknown" is the default of every run, not a warning:
                        // neutral, so a real "Bad" (or an alert) stands out.
                        : "text-muted-foreground bg-muted/50 border-border"

            if (viewer) {
                return <span className={`inline-flex h-8 items-center rounded-md border px-2.5 text-sm ${flagClass}`}>
                    {flag === "good" ? "Good" : flag === "bad" ? "Bad" : "Not flagged"}</span>
            }
            return (
                <Select value={flag} onValueChange={handleFlagChange}>
                    <SelectTrigger className={`h-8 w-auto min-w-[6.5rem] gap-2 ${flagClass}`}
                                   aria-label={`Quality flag of run ${row.original.run_number}`}
                                   title="Data quality">
                        <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value="good" className="text-success">Good</SelectItem>
                        {/* Stored as "unknown": nobody has judged the run yet. */}
                        <SelectItem value="unknown">Not flagged</SelectItem>
                        <SelectItem value="bad" className="text-destructive">Bad</SelectItem>
                    </SelectContent>
                </Select>
            )
        },
    },
    {
        accessorKey: "notes",
        meta: { label: COLUMN_LABELS.notes, expand: true },
        // Notes is the wide column — simple "Notes" header, sorting wouldn't be useful.
        header: () => <div className="text-sm font-medium">Notes</div>,
        cell: ({ row }) => {
            const [notes, setNotes] = useState(row.original.notes || "")
            const [isEditing, setIsEditing] = useState(false)
            // What happened to the last edit, said next to the note: leaving
            // the box saves it, and that used to happen without a word.
            const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "failed">("idle")
            // A viewer reads the notes; the server would refuse their edit.
            const viewer = !useAccount().canOperate

            useEffect(() => {
                setNotes(row.original.notes || "")
            }, [row.original.notes])

            useEffect(() => {
                if (saveState !== "saved") return
                const id = setTimeout(() => setSaveState("idle"), 4000)
                return () => clearTimeout(id)
            }, [saveState])

            const handleNotesSubmit = async () => {
                if (notes === (row.original.notes || "")) {
                    setIsEditing(false)
                    return
                }
                setSaveState("saving")
                try {
                    await updateRunNotes(row.original.run_number, notes, row.original.notes || "")
                    setIsEditing(false)
                    setSaveState("saved")
                    onDataUpdate?.()
                } catch (error) {
                    console.error("Failed to update notes:", error)
                    setSaveState("failed")
                }
            }

            const handleKeyDown = (e: React.KeyboardEvent) => {
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault()
                    handleNotesSubmit()
                } else if (e.key === "Escape") {
                    setNotes(row.original.notes || "")
                    setIsEditing(false)
                }
            }

            return (
                // Wide enough to read a line of a note, narrow enough that the
                // flag and the other columns still fit at 1440 px.
                <div className="min-w-[11rem] w-full">
                    {viewer ? (
                        <div className="p-2 min-h-12 text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
                            {notes || <span className="text-muted-foreground">—</span>}
                        </div>
                    ) : isEditing ? (
                        <div className="grid gap-2">
                            <Textarea
                                value={notes}
                                onChange={(e) => setNotes(e.target.value)}
                                onBlur={handleNotesSubmit}
                                onKeyDown={handleKeyDown}
                                // Clear of the phone's run bar and keyboard when it scrolls into view.
                                className="min-h-32 scroll-mb-32 text-sm w-full resize-y"
                                placeholder="Add notes"
                                autoFocus
                            />
                            <div className="flex flex-wrap items-center gap-2">
                                {/* onMouseDown keeps the focus in the box, so the
                                    click is not first taken as "leave and save". */}
                                <Button type="button" size="sm" onMouseDown={(e) => e.preventDefault()}
                                        onClick={handleNotesSubmit} disabled={saveState === "saving"}>
                                    {saveState === "saving" ? "Saving…" : "Save"}
                                </Button>
                                <Button type="button" size="sm" variant="ghost" onMouseDown={(e) => e.preventDefault()}
                                        onClick={() => { setNotes(row.original.notes || ""); setIsEditing(false) }}>
                                    Cancel
                                </Button>
                                {/* Only where there is a keyboard to press it on. */}
                                <span className="hidden text-xs text-muted-foreground [@media(pointer:fine)]:inline">
                                    Ctrl/⌘+Enter saves, Esc cancels
                                </span>
                                {saveState === "failed" && (
                                    <span className="text-xs text-destructive" role="alert">Not saved</span>
                                )}
                            </div>
                        </div>
                    ) : (
                        <div
                            className="cursor-pointer rounded p-2 min-h-12 text-sm hover:bg-muted/50 whitespace-pre-wrap [overflow-wrap:anywhere]"
                            onClick={() => setIsEditing(true)}
                            title="Click to edit"
                        >
                            {notes || (
                                <span className="text-muted-foreground italic">
                                    Add notes…
                                </span>
                            )}
                            {saveState === "saved" && (
                                <span className="ml-2 text-xs not-italic text-success" role="status">Saved</span>
                            )}
                        </div>
                    )}
                </div>
            )
        },
    },
    ...parameterColumns(runFields),
    {
        accessorKey: "run_type",
        meta: { label: COLUMN_LABELS.run_type },
        header: sortableHeader("Type"),
        // Equality filter (drives the type dropdown)
        filterFn: (row, columnId, value) =>
            !value || value === "all" ? true : row.getValue(columnId) === value,
        cell: ({ row }) => {
            const type = row.original.run_type
            return (
                <div className="text-sm">{runTypeLabel(runTypes, type) || "—"}</div>
            )
        },
    },
    {
        id: "actions",
        meta: { label: COLUMN_LABELS.actions },
        enableHiding: false,
        cell: ({ row }) => {
            const data = row.original
            const [open, setOpen] = useState(false)
            const [editSaving, setEditSaving] = useState(false)
            const { toast } = useToast()
            const viewer = !useAccount().canOperate

            const handleEditSubmit = (formData: EditRunFormData) => {
                if (editSaving) return
                setEditSaving(true)
                addRunMetadata(
                    formData.run_number,
                    formData.target_name,
                    formData.run_type,
                    formData.parameters,
                )
                    .then((res) => {
                        const said = refusedText(runFields, res?.data?.refused)
                        if (said) toast({ title: `Run ${data.run_number}: partly saved`, description: said, variant: "destructive" })
                        setOpen(false)
                        onDataUpdate?.()
                    })
                    .catch((error) => {
                        toast({ title: `Run ${data.run_number} not saved`,
                                 description: serverMessage(error, "The server did not take it."), variant: "destructive" })
                    })
                    .finally(() => setEditSaving(false))
            }

            return (
                <>
                    <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                            <Button variant="ghost" className="h-8 w-8 p-0">
                                <span className="sr-only">Open menu</span>
                                <MoreHorizontal className="h-4 w-4" />
                            </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                            <DropdownMenuLabel>Actions</DropdownMenuLabel>
                            <DropdownMenuItem asChild>
                                <Link href={runHref(data.run_number)}>
                                    Open run page
                                </Link>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                                onClick={() =>
                                    navigator.clipboard.writeText(
                                        data.accumulated_charge?.toString() ?? "",
                                    )
                                }
                            >
                                Copy charge
                            </DropdownMenuItem>
                            {!viewer && <>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem onClick={() => setOpen(true)}>
                                Edit entry…
                            </DropdownMenuItem>
                            </>}
                        </DropdownMenuContent>
                    </DropdownMenu>

                    <Dialog open={open} onOpenChange={setOpen}>
                        <DialogContent className="sm:max-w-md">
                            <DialogHeader>
                                <DialogTitle>Edit run metadata</DialogTitle>
                                <DialogDescription>
                                    Run {data.run_number}
                                </DialogDescription>
                            </DialogHeader>
                            <EditRunForm
                                runData={data}
                                runFields={runFields}
                                runTypes={runTypes}
                                onSubmit={handleEditSubmit}
                                onCancel={() => setOpen(false)}
                                saving={editSaving}
                            />
                        </DialogContent>
                    </Dialog>
                </>
            )
        },
    },
]
