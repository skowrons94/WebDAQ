"use client"

import { StatusBadge } from '@/components/ui/status-badge'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useRunStatus } from '@/hooks/use-run-status'
import { useState, useEffect, useCallback, useRef } from 'react'
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useForm } from "react-hook-form"
import { zodResolver } from "@hookform/resolvers/zod"
import * as z from "zod"
import {
  getBoardConfiguration, getDaqBoards, getDaqDrivers, addBoard, removeBoard, getBoardConnectivity,
  type DaqBoard, type DaqDriver, type DiscoveredBoard,
} from '@/lib/api'
import { useToast } from "@/components/ui/use-toast"
import { Cpu, Plus, SlidersHorizontal, Trash2 } from 'lucide-react'
import { GenericAddBoard } from '@/components/generic-add-board'
import { Label } from "@/components/ui/label"
import { brokenDrivers, connectionRows, driverLine, hasPage, isGeneric, offeredDrivers } from '@/lib/daq-drivers'
import { BoardScan } from '@/components/board-scan'
import { Sis3316AddBoard } from '@/components/sis3316/sis3316-add-board'
import { useSite } from '@/store/site-store'
import { boardLabel } from '@/lib/board-label'
import { useDemo } from '@/store/demo-store'
import { nextFreeBoardId, serverSaid } from '@/lib/setup-guide'
import Link from 'next/link'

const formSchema = z.object({
  id: z.string().min(1, "Board ID is required"),
  vme: z.string().min(1, "VME Address is required"),
  link_type: z.enum(["Optical", "USB", "A4818"]),
  link_num: z.string().min(1, "Link Number/PID is required"),
  dpp: z.enum(["DPP-PHA", "DPP-PSD"])
})

type BoardData = z.infer<typeof formSchema>
// A configured board as the server lists it: CAEN boards, or an SIS3316
// (vendor 'sis3316', IP address in link_num).
type ConfiguredBoard = Omit<BoardData, 'link_type' | 'dpp'> & {
  link_type: string
  dpp: string
  vendor?: string
  /** A board of demo mode: no hardware behind it. */
  simulated?: boolean
  /** Model, e.g. "V1725S", once the board has been opened. */
  name?: string
} & Partial<Pick<DaqBoard, 'driver' | 'driver_label' | 'driver_version' | 'driver_available' | 'driver_error'
  | 'pages' | 'generic' | 'capabilities' | 'connection' | 'chan'>>

// What "add a board" offers when the server's list of drivers cannot be read:
// the two kinds of board this page has always had a form for.
const KNOWN_DRIVERS: DaqDriver[] = [
  ['caen', 'CAEN digitizer', ['caen-registers', 'tuner']], ['sis3316', 'Struck SIS3316', ['sis3316']],
].map(([key, label, pages]) => ({
  key: key as string, label: label as string, description: '', version: '', builtin: true, source: 'built in',
  available: true, error: null, offered: true, pages: pages as string[], generic: false,
}))

type Connectivity = { connected: boolean; ready: boolean; failed: boolean }

export function Board() {
  // Removing a board mid-run would pull it out from under the acquisition.
  // Unknown (no answer yet) counts as running.
  const runActive = useRunStatus((st) => st.isRunning || !st.known || st.unreachable)
  const [boards, setBoards] = useState<ConfiguredBoard[]>([])
  const [drivers, setDrivers] = useState<DaqDriver[]>(KNOWN_DRIVERS)
  // The driver whose form "add a board" shows; '' until one is picked (then the first offered).
  const [driverChoice, setDriverChoice] = useState('')
  const [connectivity, setConnectivity] = useState<Record<string, Connectivity>>({})
  const { toast } = useToast()
  const site = useSite()
  const demo = useDemo()
  const addFormRef = useRef<HTMLDivElement>(null)

  const form = useForm<BoardData>({
    resolver: zodResolver(formSchema),
    defaultValues: {
      id: "0",
      vme: "0",
      link_type: "Optical",
      link_num: "0",
      dpp: "DPP-PHA"
    },
  })

  const fetchConnectivity = useCallback(async () => {
    try {
      const data = await getBoardConnectivity()
      if (data && typeof data === 'object' && !data.error) {
        setConnectivity(data)
      }
    } catch (error) {
      // Server may be offline or boards not yet connected — leave status unknown.
      console.error('Failed to fetch board connectivity:', error)
    }
  }, [])

  useEffect(() => {
    fetchBoardConfiguration()
    fetchConnectivity()
    // Which kinds of board can be added. Unreadable (an older server): the two
    // this page knows by itself.
    getDaqDrivers().then((res) => { if (Array.isArray(res?.drivers)) setDrivers(res.drivers) }).catch(() => {})
    const interval = setInterval(fetchConnectivity, 5000)
    return () => clearInterval(interval)
  }, [fetchConnectivity])

  async function fetchBoardConfiguration() {
    try {
      // The list that says, for each board, which driver it belongs to and
      // what that driver offers; the plain list if that one cannot be read.
      const response = await getDaqBoards().then((res) => ({ data: res.boards as unknown as ConfiguredBoard[] }))
        .catch(() => getBoardConfiguration())
      setBoards(response.data)
      // The form starts on the next free ID rather than one already in use;
      // an ID the operator typed (or a scan suggested) is left alone unless
      // it is taken.
      const list: ConfiguredBoard[] = Array.isArray(response.data) ? response.data : []
      const taken = new Set(list.map((b) => String(b.id)))
      if (taken.has(String(form.getValues('id')))) {
        let next = 0
        while (taken.has(String(next))) next++
        form.setValue('id', String(next))
      }
    } catch (error) {
      console.error('Failed to fetch board configuration:', error)
      toast({
        title: "Error",
        description: "Failed to fetch board configuration. Please try again.",
        variant: "destructive",
      })
    }
  }

  async function onSubmit(values: BoardData) {
    try {
      await addBoard(values)
      // Reset first, so the re-read below moves the ID on to the next free one.
      form.reset()
      await fetchBoardConfiguration()
      fetchConnectivity()
      toast({
        title: "Success",
        description: "Board added successfully.",
      })
    } catch (error) {
      console.error('Failed to add board:', error)
      // The server explains configuration problems (a duplicate board ID, say)
      // in terms the operator can act on — show that instead of a generic error.
      const serverMessage =
        (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({
        title: serverMessage ? "Cannot add this board" : "Error",
        description: serverMessage ?? "Failed to add board. Please try again.",
        variant: "destructive",
      })
    }
  }

  // Demo mode: a board with no hardware behind it, on the next free number.
  async function addSimulatedBoard() {
    try {
      await addBoard({ id: String(nextFreeBoardId(boards)), simulated: true })
      await fetchBoardConfiguration()
      fetchConnectivity()
      demo.reload()
      toast({ title: "Simulated board added", description: "Start a run on the Dashboard to see its spectra fill." })
    } catch (error) {
      toast({
        title: "Cannot add a simulated board",
        description: serverSaid(error, "The server did not accept it."),
        variant: "destructive",
      })
    }
  }

  // A scan result fills the form rather than adding the board outright: the ID
  // and the DPP firmware are the operator's call (the DPP is only inferred from
  // the firmware code), and this way the settings are visible before committing.
  function handleUseDiscovered(board: DiscoveredBoard, suggestedId: string) {
    form.reset({
      id: suggestedId,
      vme: board.vme,
      link_type: board.link_type as BoardData["link_type"],
      link_num: board.link_num,
      dpp: (board.dpp ?? "DPP-PHA") as BoardData["dpp"],
    })
    addFormRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    toast({
      title: `${board.model} ready to add`,
      description: board.dpp
        ? `Firmware ${board.amc_firmware} looks like ${board.dpp}. Check the ID and firmware, then add it.`
        : "The DPP firmware could not be read from the board — pick it before adding.",
    })
  }

  // "Add this board" on a scan result: the same add as the form, with the
  // suggested ID and the DPP read from the firmware.
  async function handleAddDiscovered(board: DiscoveredBoard, suggestedId: string) {
    await onSubmit({
      id: suggestedId,
      vme: board.vme,
      link_type: board.link_type as BoardData["link_type"],
      link_num: board.link_num,
      dpp: (board.dpp ?? "DPP-PHA") as BoardData["dpp"],
    })
  }

  async function handleRemoveBoard(boardId: string) {
    try {
      await removeBoard(boardId)
      await fetchBoardConfiguration()
      fetchConnectivity()
      toast({
        title: "Success",
        description: "Board removed successfully.",
      })
    } catch (error) {
      console.error('Failed to remove board:', error)
      toast({
        title: "Error",
        description: "Failed to remove board. Please try again.",
        variant: "destructive",
      })
    }
  }

  const offered = offeredDrivers(drivers, { sis3316: site.has('sis3316') })
  const broken = brokenDrivers(drivers)
  const chosen = offered.find((d) => d.key === driverChoice) ?? offered[0]

  return (
    <div className="flex flex-col text-foreground gap-8">
        {/* Added boards — shown first, as a grid of status cards */}
        <Card className="w-full mx-auto">
          <CardHeader>
            <CardTitle>Added boards</CardTitle>
            <CardDescription>
              Configured digitizers and their live connection status.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {boards.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed py-10 text-center">
                <Cpu className="h-8 w-8 text-muted-foreground" />
                <p className="font-semibold">No boards yet</p>
                <p className="max-w-md px-4 text-sm text-muted-foreground">
                  {demo.enabled
                    ? 'This experiment is in demo mode: add a simulated board to try a run.'
                    : 'Scan for the digitizers that are connected, or enter one by hand below. Without hardware, switch on demo mode to try the program with a simulated board.'}
                </p>
                {demo.enabled ? (
                  <Button onClick={addSimulatedBoard} disabled={runActive}>
                    <Plus className="mr-1.5 h-4 w-4" />
                    Add a simulated board
                  </Button>
                ) : (
                  <Button asChild variant="outline">
                    <Link href="/settings?view=demo">Try it without hardware</Link>
                  </Button>
                )}
              </div>
            ) : (
              <div className="grid gap-4 sm:grid-cols-[repeat(auto-fill,minmax(17rem,1fr))]">
                {/* Columns as wide as a card needs, not a count per breakpoint:
                    the sidebar takes 208 px, so at 1024 px three were too narrow. */}
                {boards.map((board) => {
                  const conn = connectivity[String(board.id)]
                  const status = conn?.failed
                    ? { label: "Failed", state: "error" as const }
                    : conn?.connected
                      ? { label: "Connected", state: "ready" as const }
                      : { label: "Disconnected", state: "off" as const }
                  return (
                    <div
                      key={board.id}
                      className="relative rounded-lg border bg-card p-4 shadow-sm transition-colors hover:bg-muted/30"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-primary/10">
                            <Cpu className="h-5 w-5 text-primary" />
                          </div>
                          <div className="min-w-0">
                            <p className="break-words font-semibold leading-tight">{boardLabel(board)}</p>
                            {/* A board of an added driver has no firmware to name: its
                                "dpp" is the driver's label, said on the next line. */}
                            {board.dpp && board.dpp !== board.driver_label && (
                              <p className="text-xs text-muted-foreground">
                                {board.dpp}{board.simulated && !/simulated/i.test(board.dpp ?? '') ? ' · Simulated' : ''}
                              </p>
                            )}
                            {driverLine(board) && (
                              <p className="break-words text-xs text-muted-foreground">{driverLine(board)}</p>
                            )}
                          </div>
                        </div>
                        <StatusBadge state={status.state} label={status.label} />
                      </div>

                      {board.driver_available === false && (
                        <p className="mt-3 rounded-md border border-warning/50 bg-warning/5 px-2 py-1.5 text-xs" role="alert">
                          <span className="font-medium">Its driver is not loaded.</span>{' '}
                          {board.driver_error ?? 'The board cannot take data until the driver is back.'}
                        </p>
                      )}

                      {board.simulated ? (
                        <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs border-t pt-3">
                          <dt className="text-muted-foreground">Link type</dt>
                          <dd className="text-right font-medium">Simulated</dd>
                          <dt className="text-muted-foreground">Detectors</dt>
                          <dd className="text-right">channels 0 and 1</dd>
                        </dl>
                      ) : isGeneric(board) && !hasPage(board, 'sis3316') && board.vendor !== "sis3316" ? (
                        <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs border-t pt-3">
                          {connectionRows(board.connection, drivers.find((d) => d.key === board.driver)?.connection_schema)
                            .map((row) => (
                              <div key={row.key} className="contents">
                                <dt className="text-muted-foreground">{row.label}</dt>
                                <dd className="break-all text-right font-mono">{row.value}</dd>
                              </div>
                            ))}
                          {board.chan != null && (
                            <>
                              <dt className="text-muted-foreground">Channels</dt>
                              <dd className="text-right">{board.chan}</dd>
                            </>
                          )}
                        </dl>
                      ) : board.vendor === "sis3316" || hasPage(board, 'sis3316') ? (
                        <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs border-t pt-3">
                          <dt className="text-muted-foreground">Model</dt>
                          <dd className="text-right">Struck SIS3316</dd>
                          <dt className="text-muted-foreground">Link type</dt>
                          <dd className="text-right">Ethernet</dd>
                          <dt className="text-muted-foreground">IP address</dt>
                          <dd className="break-all text-right font-mono">{board.link_num}</dd>
                        </dl>
                      ) : (
                        <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs border-t pt-3">
                          <dt className="text-muted-foreground">VME address</dt>
                          <dd className="break-all text-right font-mono">{board.vme}</dd>
                          <dt className="text-muted-foreground">Link type</dt>
                          <dd className="text-right">{board.link_type}</dd>
                          <dt className="text-muted-foreground">
                            {board.link_type === "A4818" ? "PID" : "Link number"}
                          </dt>
                          <dd className="break-all text-right font-mono">{board.link_num}</dd>
                        </dl>
                      )}

                      {isGeneric(board) && board.driver_available !== false && (
                        <Button asChild variant="outline" size="sm" className="mt-3 w-full">
                          <Link href={`/board/settings?id=${encodeURIComponent(String(board.id))}`}>
                            <SlidersHorizontal className="mr-1.5 h-3.5 w-3.5" />
                            Settings
                          </Link>
                        </Button>
                      )}

                      <ConfirmAction
                        trigger={
                          <Button
                            variant="ghost"
                            size="sm"
                            className="mt-2 w-full text-destructive hover:text-destructive"
                            disabled={runActive}
                            title={runActive ? "Boards cannot be removed while a run is going" : undefined}
                          >
                            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                            Remove
                          </Button>
                        }
                        title={`Remove ${boardLabel(board)}?`}
                        description={
                          <p>
                            {boardLabel(board)} ({board.dpp}) leaves the DAQ configuration and the next
                            run does not read it. Its energy calibration file is deleted, so the
                            board has to be calibrated again if it is added back.
                          </p>
                        }
                        confirmLabel={`Remove ${boardLabel(board)}`}
                        onConfirm={() => handleRemoveBoard(board.id)}
                      />
                    </div>
                  )
                })}
              </div>
            )}
          </CardContent>
        </Card>

        {/* Demo mode: only simulated boards are added (the server refuses
            real ones), so the scan and the forms below would lead nowhere. */}
        {demo.enabled && (
          <Card className="w-full mx-auto">
            <CardHeader>
              <CardTitle>Add a simulated board</CardTitle>
              <CardDescription>
                This experiment is in demo mode. A simulated board has two detectors,
                on channels 0 and 1; its data are marked as simulated. To add real
                boards, switch demo mode off under{' '}
                <Link href="/settings?view=demo" className="underline underline-offset-2">Settings</Link>.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <Button onClick={addSimulatedBoard} disabled={runActive}>
                <Plus className="mr-1.5 h-4 w-4" />
                Add a simulated board
              </Button>
            </CardContent>
          </Card>
        )}

        {!demo.enabled && (<>
        {/* Which kind of board: asked only when there is more than one kind,
            or an added driver that could not be loaded has to be explained. */}
        {(offered.length > 1 || broken.length > 0) && (
          <Card className="w-full mx-auto">
            <CardHeader>
              <CardTitle>Add a board</CardTitle>
              <CardDescription>
                Choose the kind of board. Each kind is read by its own driver; a laboratory can add drivers
                for its own hardware under{' '}
                <Link href="/settings?view=drivers" className="underline underline-offset-2">Settings, Digitizer drivers</Link>.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {offered.length > 0 && (
                <div className="max-w-md space-y-2">
                  <Label htmlFor="board-driver">Kind of board</Label>
                  <Select value={chosen?.key ?? ''} onValueChange={setDriverChoice}>
                    <SelectTrigger id="board-driver">
                      <SelectValue placeholder="Choose the kind of board" />
                    </SelectTrigger>
                    <SelectContent>
                      {offered.map((d) => (
                        <SelectItem key={d.key} value={d.key}>{d.label}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {chosen && (
                    <p className="text-xs text-muted-foreground">
                      {[chosen.description && chosen.description !== chosen.label ? chosen.description : null,
                        chosen.version ? `Driver ${chosen.version}` : null,
                        chosen.builtin ? 'built in' : 'added to this installation',
                      ].filter(Boolean).join(' · ')}
                    </p>
                  )}
                </div>
              )}
              {broken.length > 0 && (
                <div className="rounded-md border border-warning/50 bg-warning/5 px-3 py-2 text-sm">
                  <p className="font-medium">
                    {broken.length === 1 ? 'One added driver could not be loaded' : `${broken.length} added drivers could not be loaded`}
                  </p>
                  <ul className="mt-1 grid gap-1 text-xs">
                    {broken.map((d) => (
                      <li key={d.key} className="break-words">
                        <span className="font-medium">{d.label || d.key}:</span>{' '}
                        <span className="text-muted-foreground">{d.error ?? 'no reason given'}</span>
                      </li>
                    ))}
                  </ul>
                  <Link href="/settings?view=drivers" className="mt-1 inline-block text-xs underline underline-offset-2">
                    See Settings, Digitizer drivers
                  </Link>
                </div>
              )}
            </CardContent>
          </Card>
        )}

        {chosen && chosen.key !== 'caen' && chosen.key !== 'sis3316' && (
          <GenericAddBoard
            key={chosen.key}
            driver={chosen}
            boards={boards}
            disabled={runActive}
            onAdded={() => { fetchBoardConfiguration(); fetchConnectivity() }}
          />
        )}

        {chosen?.key === 'caen' && (<>
        {/* Discover what is actually connected */}
        <BoardScan boards={boards as BoardData[]} onUse={handleUseDiscovered} onAdd={handleAddDiscovered} />

        {/* Add a new board */}
        <Card className="w-full mx-auto" ref={addFormRef}>
          <CardHeader>
            <CardTitle>Add a CAEN board</CardTitle>
            <CardDescription>Enter the details of the CAEN board you want to add.</CardDescription>
          </CardHeader>
          <CardContent>
            <Form {...form}>
              <form onSubmit={form.handleSubmit(onSubmit)} className="space-y-6">
                {/* Two columns from sm up, like the SIS3316 form below: one
                    column of 1100 px wide inputs was hard to read. */}
                <div className="grid gap-4 sm:grid-cols-2">
                <FormField
                  control={form.control}
                  name="id"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>Board ID</FormLabel>
                      <FormControl>
                        <Input placeholder="0" {...field} />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="vme"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>VME address</FormLabel>
                      <FormControl>
                        <Input placeholder="0" {...field} />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="link_type"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>Link type</FormLabel>
                      <Select onValueChange={field.onChange} value={field.value}>
                        <FormControl>
                          <SelectTrigger>
                            <SelectValue placeholder="Select link type" />
                          </SelectTrigger>
                        </FormControl>
                        <SelectContent>
                          <SelectItem value="Optical">Optical</SelectItem>
                          <SelectItem value="USB">USB</SelectItem>
                          <SelectItem value="A4818">A4818</SelectItem>
                        </SelectContent>
                      </Select>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                <FormField
                  control={form.control}
                  name="link_num"
                  render={({ field }) => {
                    const linkType = form.watch("link_type")
                    const isA4818 = linkType === "A4818"

                    return (
                      <FormItem>
                        <FormLabel>{isA4818 ? "PID" : "Link number"}</FormLabel>
                        {isA4818 ? (
                          <FormControl>
                            <Input
                              placeholder="Enter PID (e.g., 23456)"
                              {...field}
                            />
                          </FormControl>
                        ) : (
                          <Select onValueChange={field.onChange} value={field.value}>
                            <FormControl>
                              <SelectTrigger>
                                <SelectValue placeholder="Select link number" />
                              </SelectTrigger>
                            </FormControl>
                            <SelectContent>
                              {["0", "1", "2", "3"].map((num) => (
                                <SelectItem key={num} value={num}>{num}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        )}
                        <FormMessage />
                      </FormItem>
                    )
                  }}
                />
                <FormField
                  control={form.control}
                  name="dpp"
                  render={({ field }) => (
                    <FormItem>
                      <FormLabel>DPP firmware</FormLabel>
                      <Select onValueChange={field.onChange} value={field.value}>
                        <FormControl>
                          <SelectTrigger>
                            <SelectValue placeholder="Select DPP firmware" />
                          </SelectTrigger>
                        </FormControl>
                        <SelectContent>
                          <SelectItem value="DPP-PHA">DPP-PHA</SelectItem>
                          <SelectItem value="DPP-PSD">DPP-PSD</SelectItem>
                        </SelectContent>
                      </Select>
                      <FormMessage />
                    </FormItem>
                  )}
                />
                </div>
                <Button type="submit">
                  <Plus className="mr-1.5 h-4 w-4" />
                  Add board
                </Button>
              </form>
            </Form>
          </CardContent>
        </Card>

        </>)}

        {/* Struck SIS3316 over Ethernet: no CAEN link, found by IP address */}
        {chosen?.key === 'sis3316' && site.has('sis3316') && (
          <Sis3316AddBoard
            existingIds={boards.map((b) => String(b.id))}
            existingHosts={boards.filter((b) => b.vendor === "sis3316").map((b) => String(b.link_num))}
            disabled={runActive}
            onAdded={() => { fetchBoardConfiguration(); fetchConnectivity() }}
          />
        )}
        </>)}
    </div>
  )
}