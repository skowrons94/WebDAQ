"use client"

import Link from "next/link"
import * as React from "react"
import { FileDown, FolderOutput, Search, X, Filter } from "lucide-react"
import {
    ColumnDef,
    ColumnFiltersState,
    SortingState,
    VisibilityState,
    flexRender,
    getCoreRowModel,
    getFilteredRowModel,
    getPaginationRowModel,
    useReactTable,
    getSortedRowModel,
    Row,
    FilterFn,
    RowSelectionState,
} from "@tanstack/react-table"

import {
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
} from "@/components/ui/table"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
    DropdownMenu,
    DropdownMenuCheckboxItem,
    DropdownMenuContent,
    DropdownMenuLabel,
    DropdownMenuSeparator,
    DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from "@/components/ui/select"
import { mkConfig, generateCsv, download } from "export-to-csv"
import { COLUMN_LABELS } from "./columns"
import type { RunParameters, RunType } from "@/lib/api"
import { useRunTypes } from "@/components/run-parameters"
import { runTypeLabel } from "@/lib/run-parameters"
import { isoWithOffset } from '@/lib/datetime'
import { Checkbox } from "@/components/ui/checkbox"
import { ExportDialog } from "@/components/export/export-dialog"
import { useAccount } from "@/hooks/use-account"

// A new experiment: say what fills the table, not that a filter hides it.
const NO_RUNS_YET = (
    <>
        No runs yet. Start one on the <Link href="/dashboard" className="font-medium underline underline-offset-2">Dashboard</Link> with
        saving on.
    </>
)

interface DataTableProps<TData extends { [k: string]: any;[k: number]: any }, TValue> {
    columns: ColumnDef<TData, TValue>[]
    data: TData[]
    onDataChange?: () => void
}

// Global filter: case-insensitive substring match across the most useful fields.
const globalFilter: FilterFn<any> = (row, _columnId, value) => {
    if (!value) return true
    const needle = String(value).toLowerCase()
    const haystack = [
        row.original.run_number,
        row.original.target_name,
        row.original.run_type,
        row.original.flag,
        row.original.notes,
        ...Object.values((row.original.parameters ?? {}) as RunParameters).map((p) => p.value),
    ]
        .map((v) => (v == null ? "" : String(v).toLowerCase()))
        .join(" ")
    return haystack.includes(needle)
}

const KEPT_FILTERS = "logbook-runs-filters"

/** The run table's filters this tab last used (storage may be unavailable). */
function kept(): { columns: ColumnFiltersState; search: string } {
    try {
        const saved = JSON.parse(sessionStorage.getItem(KEPT_FILTERS) ?? "null")
        if (saved && Array.isArray(saved.columns) && typeof saved.search === "string") {
            return {
                columns: saved.columns.filter((f: unknown) => !!f && typeof (f as { id?: unknown }).id === "string"),
                search: saved.search,
            }
        }
    } catch { /* none */ }
    return { columns: [], search: "" }
}

export function DataTable<TData extends { [k: string]: any;[k: number]: any }, TValue>({
    columns: runColumns,
    data,
}: DataTableProps<TData, TValue>) {
    const { canOperate } = useAccount()
    // Runs ticked for an export. By run number, so that sorting, filtering
    // and reloading the table keep the ticks on the same runs.
    const [rowSelection, setRowSelection] = React.useState<RowSelectionState>({})
    const [exporting, setExporting] = React.useState(false)
    const columns = React.useMemo<ColumnDef<TData, TValue>[]>(() => [
        {
            id: "select",
            enableSorting: false,
            enableHiding: false,
            header: ({ table }) => (
                <Checkbox
                    aria-label="Tick all shown runs"
                    checked={table.getIsAllRowsSelected() ? true : table.getIsSomeRowsSelected() ? "indeterminate" : false}
                    onCheckedChange={(on) => table.toggleAllRowsSelected(on === true)}
                />
            ),
            cell: ({ row }) => (
                <Checkbox
                    aria-label={`Tick run ${row.original.run_number}`}
                    checked={row.getIsSelected()}
                    onCheckedChange={(on) => row.toggleSelected(on === true)}
                />
            ),
        } as ColumnDef<TData, TValue>,
        ...runColumns,
    ], [runColumns])
    const [sorting, setSorting] = React.useState<SortingState>([
        { id: "run_number", desc: true },
    ])
    // The search and filters survive a visit to a run's page and back (this
    // tab only): the reader returns to the runs they were looking at.
    const [columnFilters, setColumnFilters] = React.useState<ColumnFiltersState>(() => kept().columns)
    const [globalFilterValue, setGlobalFilterValue] = React.useState(() => kept().search)
    React.useEffect(() => {
        try {
            sessionStorage.setItem(KEPT_FILTERS, JSON.stringify({ columns: columnFilters, search: globalFilterValue }))
        } catch { /* not kept */ }
    }, [columnFilters, globalFilterValue])

    // Persist column visibility across sessions.
    // v2: terminal voltage joined the columns hidden by default, so that the
    // flag fits at 1440 px; a new key gives everyone that default once.
    const STORAGE_KEY = "logbookTable_columnVisibility_v2"
    const [columnVisibility, setColumnVisibility] = React.useState<VisibilityState>(() => {
        if (typeof window !== "undefined") {
            try {
                const saved = localStorage.getItem(STORAGE_KEY)
                if (saved) return JSON.parse(saved)
            } catch (e) {
                console.error("Failed to read column visibility:", e)
            }
        }
        // Sensible defaults: hide the less commonly used columns.
        // The run parameters are in each run's entry and in the Columns picker.
        return { end_time: false }
    })

    React.useEffect(() => {
        if (typeof window === "undefined") return
        try {
            localStorage.setItem(STORAGE_KEY, JSON.stringify(columnVisibility))
        } catch (e) {
            console.error("Failed to save column visibility:", e)
        }
    }, [columnVisibility])

    // The types to filter by: the experiment's, and any a listed run recorded
    // before the list changed.
    const runTypes = useRunTypes()
    const typeChoices = React.useMemo(() => {
        const choices: RunType[] = [...runTypes]
        for (const row of data) {
            const value = (row as { run_type?: string | null }).run_type
            if (value && !choices.some((t) => t.value === value)) {
                choices.push({ value, label: runTypeLabel(runTypes, value), beam: true })
            }
        }
        return choices
    }, [runTypes, data])

    // A run parameter's column is hidden until someone asks for it in the
    // Columns picker: the experiment may record many, and they arrive after
    // the saved choices were read.
    const effectiveVisibility = React.useMemo(() => {
        const visibility: VisibilityState = { ...columnVisibility }
        for (const column of columns) {
            if (column.id?.startsWith("param_") && !(column.id in visibility)) visibility[column.id] = false
        }
        return visibility
    }, [columnVisibility, columns])

    const table = useReactTable({
        data,
        columns,
        getCoreRowModel: getCoreRowModel(),
        getPaginationRowModel: getPaginationRowModel(),
        onSortingChange: setSorting,
        getSortedRowModel: getSortedRowModel(),
        onColumnFiltersChange: setColumnFilters,
        getFilteredRowModel: getFilteredRowModel(),
        onColumnVisibilityChange: setColumnVisibility,
        onGlobalFilterChange: setGlobalFilterValue,
        globalFilterFn: globalFilter,
        // Our globalFilter reads row.original directly, so every column is a
        // valid target. Forcing this on avoids TanStack disabling global search
        // when the first row's accessor values aren't strings/numbers.
        getColumnCanGlobalFilter: () => true,
        getRowId: (row) => String(row.run_number),
        // A flag or note saved reloads the rows: the page someone is on stays.
        autoResetPageIndex: false,
        onRowSelectionChange: setRowSelection,
        state: {
            rowSelection,
            sorting,
            columnFilters,
            columnVisibility: effectiveVisibility,
            globalFilter: globalFilterValue,
        },
    })

    const csvConfig = mkConfig({
        fieldSeparator: ",",
        filename: "Logbook",
        decimalSeparator: ".",
        useKeysAsHeaders: true,
    })

    const exportExcel = (rows: Row<TData>[]) => {
        const exportParameters: [string, string][] = []
        for (const row of rows) {
            for (const [key, p] of Object.entries((row.original.parameters ?? {}) as RunParameters)) {
                if (!exportParameters.some(([k]) => k === key)) {
                    exportParameters.push([key, p.unit ? `${p.label} (${p.unit})` : p.label])
                }
            }
        }
        const rowData = rows.map((row) => {
            const startTime = row.original.start_time ? new Date(row.original.start_time) : null
            const endTime = row.original.end_time ? new Date(row.original.end_time) : null
            const durationSeconds =
                startTime && endTime
                    ? Math.round((endTime.getTime() - startTime.getTime()) / 1000)
                    : ""
            return {
                "Run Number": row.original.run_number,
                // ISO 8601 with the offset from UTC: the file is opened
                // elsewhere, by programs, and must say which clock it is.
                "Start Time": isoWithOffset(startTime),
                "End Time": isoWithOffset(endTime),
                "Duration (s)": durationSeconds,
                "Run Name": row.original.target_name,
                "Run Type": row.original.run_type,
                // One column per parameter any exported run recorded, named
                // with its unit so the file says what the numbers are.
                ...Object.fromEntries(exportParameters.map(([key, name]) =>
                    [name, (row.original.parameters as RunParameters | undefined)?.[key]?.value ?? ""])),
                "Accumulated Charge": row.original.accumulated_charge,
                Flag: row.original.flag,
                // Demo or test mode: not measured data.
                Simulated: row.original.simulated ? "yes" : "",
                Notes: row.original.notes,
            }
        })
        const csv = generateCsv(csvConfig)(rowData as { [k: string]: any;[k: number]: any }[])
        download(csvConfig)(csv)
    }

    const runTypeFilter = (table.getColumn("run_type")?.getFilterValue() as string) ?? "all"
    const flagFilter = (table.getColumn("flag")?.getFilterValue() as string) ?? "all"
    const dateFilter = (table.getColumn("start_time")?.getFilterValue() as string) ?? "all"

    const totalRows = table.getCoreRowModel().rows.length
    const filteredRows = table.getFilteredRowModel().rows.length
    const filtersActive =
        Boolean(globalFilterValue) || runTypeFilter !== "all" || flagFilter !== "all" || dateFilter !== "all"

    const selectedRuns = Object.keys(rowSelection).filter((id) => rowSelection[id]).map(Number)
        .filter((n) => Number.isInteger(n)).sort((a, b) => a - b)
    // "All runs matching the current filter": offered when a filter is on.
    const filteredRuns = filtersActive
        ? table.getFilteredRowModel().rows.map((row) => Number(row.original.run_number)) : []

    const clearFilters = () => {
        setGlobalFilterValue("")
        table.getColumn("run_type")?.setFilterValue(undefined)
        table.getColumn("flag")?.setFilterValue(undefined)
        table.getColumn("start_time")?.setFilterValue(undefined)
    }

    return (
        <div className="space-y-3">
            {/* Toolbar */}
            <div className="flex flex-wrap items-center gap-2">
                <div className="relative flex-1 min-w-[14rem] max-w-md">
                    <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                    <Input
                        placeholder="Search runs and notes"
                        aria-label="Search runs"
                        value={globalFilterValue}
                        onChange={(e) => setGlobalFilterValue(e.target.value)}
                        className="pl-8 pr-8"
                    />
                    {globalFilterValue && (
                        <button
                            onClick={() => setGlobalFilterValue("")}
                            className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                            title="Clear search"
                            aria-label="Clear search"
                        >
                            <X className="h-3.5 w-3.5" />
                        </button>
                    )}
                </div>

                {/* Run type filter */}
                <Select
                    value={runTypeFilter}
                    onValueChange={(v) =>
                        table.getColumn("run_type")?.setFilterValue(v === "all" ? undefined : v)
                    }
                >
                    <SelectTrigger className="w-36 h-9" aria-label="Filter by run type">
                        <SelectValue placeholder="Run type" />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value="all">All types</SelectItem>
                        {typeChoices.map((type) => (
                            <SelectItem key={type.value} value={type.value}>{type.label}</SelectItem>
                        ))}
                    </SelectContent>
                </Select>

                {/* Flag filter */}
                <Select
                    value={flagFilter}
                    onValueChange={(v) =>
                        table.getColumn("flag")?.setFilterValue(v === "all" ? undefined : v)
                    }
                >
                    <SelectTrigger className="w-32 h-9" aria-label="Filter by quality flag">
                        <SelectValue placeholder="Flag" />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value="all">All flags</SelectItem>
                        <SelectItem value="good">Good</SelectItem>
                        <SelectItem value="unknown">Unknown</SelectItem>
                        <SelectItem value="bad">Bad</SelectItem>
                    </SelectContent>
                </Select>

                {/* Date filter: reviewing yesterday's shift without scrolling. */}
                <Select
                    value={dateFilter}
                    onValueChange={(v) =>
                        table.getColumn("start_time")?.setFilterValue(v === "all" ? undefined : v)
                    }
                >
                    <SelectTrigger className="w-36 h-9" aria-label="Filter by start date">
                        <SelectValue placeholder="Date" />
                    </SelectTrigger>
                    <SelectContent>
                        <SelectItem value="all">Any date</SelectItem>
                        <SelectItem value="today">Today</SelectItem>
                        <SelectItem value="yesterday">Yesterday</SelectItem>
                        <SelectItem value="7d">Last 7 days</SelectItem>
                    </SelectContent>
                </Select>

                {filtersActive && (
                    <Button variant="ghost" size="sm" onClick={clearFilters}>
                        <X className="h-3.5 w-3.5 mr-1" />
                        Clear
                    </Button>
                )}

                {/* Wraps on a phone instead of pushing the page sideways. */}
                <div className="ml-auto flex flex-wrap items-center gap-2">
                    <span className="text-xs text-muted-foreground tabular-nums hidden sm:inline">
                        {filteredRows === totalRows
                            ? `${totalRows} run${totalRows === 1 ? "" : "s"}`
                            : `${filteredRows} / ${totalRows}`}
                    </span>
                    <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                            <Button variant="outline" size="sm">
                                <Filter className="h-3.5 w-3.5 mr-1.5" />
                                Columns
                            </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                            <DropdownMenuLabel>Visible columns</DropdownMenuLabel>
                            <DropdownMenuSeparator />
                            {table
                                .getAllColumns()
                                .filter((column) => column.getCanHide())
                                .map((column) => {
                                    const meta = column.columnDef.meta as
                                        | { label?: string }
                                        | undefined
                                    const label =
                                        meta?.label ?? COLUMN_LABELS[column.id] ?? column.id
                                    return (
                                        <DropdownMenuCheckboxItem
                                            key={column.id}
                                            checked={column.getIsVisible()}
                                            onCheckedChange={(value) =>
                                                column.toggleVisibility(!!value)
                                            }
                                        >
                                            {label}
                                        </DropdownMenuCheckboxItem>
                                    )
                                })}
                        </DropdownMenuContent>
                    </DropdownMenu>
                    <Button
                        variant="outline"
                        size="sm"
                        onClick={() => exportExcel(table.getFilteredRowModel().rows)}
                    >
                        <FileDown className="h-3.5 w-3.5 mr-1.5" />
                        {filtersActive ? `Export run table, ${filteredRows} shown (CSV)` : "Export run table (CSV)"}
                    </Button>
                    {canOperate && (
                        <Button
                            variant={selectedRuns.length ? "default" : "outline"}
                            size="sm"
                            onClick={() => setExporting(true)}
                            title="As a dataset or a repository deposit"
                        >
                            <FolderOutput className="h-3.5 w-3.5 mr-1.5" />
                            {selectedRuns.length ? `Export ${selectedRuns.length} run${selectedRuns.length === 1 ? "" : "s"}…` : "Export data…"}
                        </Button>
                    )}
                </div>
            </div>

            {/* Phones: one card per run, every visible column labelled, instead
                of a table that showed only Run # and Start. */}
            <ul className="grid gap-3 sm:hidden" aria-label="Runs">
                {table.getRowModel().rows?.length ? (
                    table.getRowModel().rows.map((row) => {
                        const cells = row.getVisibleCells()
                        const head = cells.filter((c) => ["select", "run_number", "flag", "actions"].includes(c.column.id))
                        const rest = cells.filter((c) => !["select", "run_number", "flag", "actions"].includes(c.column.id))
                        return (
                            <li key={row.id} className="rounded-lg border bg-background p-3">
                                <div className="flex flex-wrap items-center gap-2">
                                    {head.map((cell) => (
                                        <div key={cell.id} className={cell.column.id === "actions" ? "ml-auto" : ""}>
                                            {flexRender(cell.column.columnDef.cell, cell.getContext())}
                                        </div>
                                    ))}
                                </div>
                                <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-sm">
                                    {rest.map((cell) => {
                                        const meta = cell.column.columnDef.meta as { label?: string } | undefined
                                        const raw = meta?.label ?? COLUMN_LABELS[cell.column.id] ?? cell.column.id
                                        // Sentence case on the card ("Start time"); acronyms and
                                        // units (TV, "(kV)", "(µC)") kept as they are.
                                        const label = raw.split(' ').map((w: string, i: number) =>
                                            i > 0 && /^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w).join(' ')
                                        return (
                                            <div key={cell.id} className="contents">
                                                <dt className="text-muted-foreground">{label}</dt>
                                                {/* Values wrap inside the card ("10/22/2026 12:15 AM" ran
                                                    past its edge): the table's nowrap is undone here. */}
                                                <dd className="min-w-0 break-words text-left [&>*]:!min-w-0 [&>*]:!w-auto [&_*]:!whitespace-normal [&_*]:!text-left [&_*]:!justify-start">
                                                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                                                </dd>
                                            </div>
                                        )
                                    })}
                                </dl>
                            </li>
                        )
                    })
                ) : (
                    <li className="rounded-lg border bg-background p-6 text-center text-sm text-muted-foreground">
                        {data.length === 0 ? NO_RUNS_YET : 'No match'}
                    </li>
                )}
            </ul>

            {/* Table */}
            <div className="hidden rounded-md border bg-background sm:block">
                <Table>
                    <TableHeader>
                        {table.getHeaderGroups().map((headerGroup) => (
                            <TableRow key={headerGroup.id}>
                                {headerGroup.headers.map((header) => (
                                    <TableHead
                                        key={header.id}
                                        // Long parameter names wrap at a space, so the
                                        // last column fits at 1440 px.
                                        className="break-normal bg-muted/30 [overflow-wrap:normal]"
                                    >
                                        {header.isPlaceholder
                                            ? null
                                            : flexRender(
                                                header.column.columnDef.header,
                                                header.getContext(),
                                            )}
                                    </TableHead>
                                ))}
                            </TableRow>
                        ))}
                    </TableHeader>
                    <TableBody>
                        {table.getRowModel().rows?.length ? (
                            table.getRowModel().rows.map((row) => (
                                <TableRow
                                    key={row.id}
                                    data-state={row.getIsSelected() && "selected"}
                                    className="align-top"
                                >
                                    {row.getVisibleCells().map((cell) => {
                                        const meta = cell.column.columnDef.meta as
                                            | { expand?: boolean }
                                            | undefined
                                        return (
                                            <TableCell
                                                key={cell.id}
                                                className={
                                                    meta?.expand
                                                        ? "w-full p-2 align-top"
                                                        : "whitespace-nowrap p-2 align-middle"
                                                }
                                            >
                                                {flexRender(
                                                    cell.column.columnDef.cell,
                                                    cell.getContext(),
                                                )}
                                            </TableCell>
                                        )
                                    })}
                                </TableRow>
                            ))
                        ) : (
                            <TableRow>
                                <TableCell
                                    colSpan={columns.length}
                                    className="h-24 text-center text-muted-foreground"
                                >
                                    {data.length === 0 ? NO_RUNS_YET : 'No match'}
                                </TableCell>
                            </TableRow>
                        )}
                    </TableBody>
                </Table>
            </div>

            <ExportDialog
                open={exporting}
                onOpenChange={setExporting}
                selected={selectedRuns}
                filtered={filteredRuns}
                chooseByFilter
                runTypes={typeChoices}
            />

            {/* Pagination */}
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs text-muted-foreground tabular-nums">
                    Page {table.getState().pagination.pageIndex + 1} of {Math.max(1, table.getPageCount())}
                </div>
                <div className="flex items-center gap-2">
                    <Select
                        value={String(table.getState().pagination.pageSize)}
                        onValueChange={(v) => table.setPageSize(Number(v))}
                    >
                        <SelectTrigger className="h-8 w-32" aria-label="Runs per page">
                            <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                            {[10, 20, 50, 100].map((s) => (
                                <SelectItem key={s} value={String(s)}>
                                    {s} / page
                                </SelectItem>
                            ))}
                        </SelectContent>
                    </Select>
                    <Button
                        variant="outline"
                        size="sm"
                        onClick={() => table.previousPage()}
                        disabled={!table.getCanPreviousPage()}
                    >
                        Previous
                    </Button>
                    <Button
                        variant="outline"
                        size="sm"
                        onClick={() => table.nextPage()}
                        disabled={!table.getCanNextPage()}
                    >
                        Next
                    </Button>
                </div>
            </div>
        </div>
    )
}
