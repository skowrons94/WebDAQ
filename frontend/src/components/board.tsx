"use client"

import { StatusBadge } from '@/components/ui/status-badge'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useRunStatus } from '@/hooks/use-run-status'
import { useState, useEffect, useCallback, useRef, type ReactNode } from 'react'
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useForm } from "react-hook-form"
import { zodResolver } from "@hookform/resolvers/zod"
import * as z from "zod"
import {
  getBoardConfiguration, getDaqBoards, getDaqDrivers, addBoard, removeBoard, resetBoard, confirmBoards, getBoardConnectivity,
  type DaqBoard, type DaqDriver, type DiscoveredBoard,
} from '@/lib/api'
import { useToast } from "@/components/ui/use-toast"
import { Cpu, Plus, RotateCcw, SlidersHorizontal, Trash2 } from 'lucide-react'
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
import { useAccount } from '@/hooks/use-account'
import { PageHeader } from '@/components/page-header'

const formSchema = z.object({
  id: z.string().min(1, "Required"),
  vme: z.string().min(1, "Required"),
  link_type: z.enum(["Optical", "USB", "A4818"]),
  link_num: z.string().min(1, "Required"),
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
  /** Rebuilt from its register file after a damaged settings file: to be checked. */
  rebuilt?: boolean
  /** Its VME address was not in the register file (an older one). */
  vme_unknown?: boolean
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

/** acquiring, between runs: the board still acquires (true) or did not answer (null). */
type Connectivity = { connected: boolean; ready: boolean; failed: boolean; acquiring?: boolean | null }

export function Board() {
  // Removing a board mid-run would pull it out from under the acquisition.
  // Unknown (no answer yet) counts as running.
  const runActive = useRunStatus((st) => st.isRunning || !st.known || st.unreachable)
  // A viewer sees the boards, not the buttons the server would refuse; nor
  // does anyone while the role is still loading (it may be a viewer).
  const viewer = !useAccount().canOperate
  const [boards, setBoards] = useState<ConfiguredBoard[]>([])
  // The node of a board picked from a scan for the form (not a form field).
  // The scanned board the form was filled from: its node is sent only while
  // the form still names that board (a failed add, then another board typed
  // in, must not inherit it).
  const [picked, setPicked] = useState<{ node: number; link_type: string; link_num: unknown; vme: unknown } | null>(null)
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
        title: "Could not read the board list",
        variant: "destructive",
      })
    }
  }

  async function onSubmit(values: BoardData & { node?: number }) {
    try {
      // A board picked from a scan is opened at the node it was found at.
      const samePicked = picked !== null && String(values.link_type) === String(picked.link_type)
        && String(values.link_num) === String(picked.link_num) && String(values.vme ?? '') === String(picked.vme ?? '')
      await addBoard(values.node === undefined && samePicked ? { ...values, node: picked!.node } : values)
      setPicked(null)
      // Reset first, so the re-read below moves the ID on to the next free one.
      form.reset()
      await fetchBoardConfiguration()
      fetchConnectivity()
      toast({ title: "Board added" })
    } catch (error) {
      console.error('Failed to add board:', error)
      // The server explains configuration problems (a duplicate board ID, say)
      // in terms the operator can act on — show that instead of a generic error.
      const serverMessage =
        (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({
        title: "Board not added",
        description: serverMessage,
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
      toast({ title: "Simulated board added" })
    } catch (error) {
      toast({
        title: "Simulated board not added",
        description: serverSaid(error, ""),
        variant: "destructive",
      })
    }
  }

  // A scan result fills the form rather than adding the board outright: the ID
  // and the DPP firmware are the operator's call (the DPP is only inferred from
  // the firmware code), and this way the settings are visible before committing.
  function handleUseDiscovered(board: DiscoveredBoard, suggestedId: string) {
    setPicked(typeof board.node === 'number'
      ? { node: board.node, link_type: board.link_type, link_num: board.link_num, vme: board.vme } : null)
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
        ? `Firmware ${board.amc_firmware} is ${board.dpp}.`
        : "Firmware unknown. Pick the DPP firmware.",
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
      ...(typeof board.node === 'number' ? { node: board.node } : {}),
    })
  }

  async function handleResetBoard(boardId: string) {
    try {
      await resetBoard(boardId)
      fetchConnectivity()
      toast({ title: "Board reset" })
    } catch (error) {
      toast({ title: "Board not reset", description: serverSaid(error, ""), variant: "destructive" })
    }
  }

  async function handleRemoveBoard(boardId: string) {
    try {
      await removeBoard(boardId)
      await fetchBoardConfiguration()
      fetchConnectivity()
      toast({ title: "Board removed" })
    } catch (error) {
      console.error('Failed to remove board:', error)
      toast({
        title: "Board not removed",
        variant: "destructive",
      })
    }
  }

  const offered = offeredDrivers(drivers, { sis3316: site.has('sis3316') })
  const broken = brokenDrivers(drivers)
  const chosen = offered.find((d) => d.key === driverChoice) ?? offered[0]
  // The add-a-board forms (scan, driver choice, manual entry) are opened from
  // the header; open by themselves while there is no board at all.
  const [adding, setAdding] = useState<boolean | null>(null)
  const showAdd = !demo.enabled && (adding ?? boards.length === 0)

  return (
    <div className="flex flex-col text-foreground gap-6">
        {/* The page's one add action sits by its title: in demo mode a
            simulated board (the server refuses real ones), otherwise the
            add-a-board forms below. */}
        <PageHeader
          title="Boards"
          className="mb-0"
          actions={viewer ? undefined : demo.enabled ? (
            <Button onClick={addSimulatedBoard} disabled={runActive} size="sm"
                    title={runActive ? "Stop the run first" : "Two detectors, channels 0 and 1"}>
              <Plus className="mr-1.5 h-4 w-4" />
              Add a simulated board
            </Button>
          ) : (
            <Button onClick={() => setAdding(!showAdd)} size="sm" variant={showAdd ? "outline" : "default"}
                    aria-expanded={showAdd}>
              <Plus className="mr-1.5 h-4 w-4" />
              {showAdd ? "Close" : "Add a board"}
            </Button>
          )}
        />
        {boards.some((b) => b.rebuilt) && (
          <div role="alert" className="mb-3 rounded-md border border-warning/60 bg-warning/10 p-3 text-sm">
            <p className="font-semibold">Rebuilt after a damaged settings file</p>
            <p className="mt-1">
              {boards.filter((b) => b.rebuilt).map((b) => `${b.name ?? 'Board'} ${b.id}`).join(', ')}: check
              each board&apos;s link{boards.some((b) => b.rebuilt && b.vme_unknown) ? ' and VME address (not known)' : ''},
              then confirm. Runs start once confirmed.
            </p>
            {!viewer && (
              <Button size="sm" className="mt-2" disabled={runActive} onClick={async () => {
                try {
                  await confirmBoards()
                  toast({ title: 'Boards confirmed' })
                  fetchBoardConfiguration()
                } catch (e: any) {
                  toast({ title: 'Not confirmed', description: e?.response?.data?.message ?? String(e), variant: 'destructive' })
                }
              }}>Confirm boards</Button>
            )}
          </div>
        )}
        {/* The board cards sit on the page itself: no card around cards. */}
            {boards.length === 0 ? (
              <div className="flex flex-col items-center justify-center gap-2 rounded-md border border-dashed py-10 text-center">
                <Cpu className="h-8 w-8 text-muted-foreground" />
                <p className="font-semibold">No boards yet</p>
                {!demo.enabled && (
                  <Link href="/settings?view=demo" className="text-sm underline underline-offset-2">Try it without hardware</Link>
                )}
              </div>
            ) : (
              <div className="grid gap-4 sm:grid-cols-[repeat(auto-fill,minmax(21rem,1fr))]">
                {/* Columns as wide as a card needs, not a count per breakpoint:
                    the sidebar takes 208 px, so at 1024 px three were too narrow. */}
                {boards.map((board) => {
                  const conn = connectivity[String(board.id)]
                  const status = conn?.failed
                    ? { label: "Failed", state: "error" as const }
                    : conn?.connected && conn.acquiring
                      ? { label: "Still acquiring", state: "warning" as const }
                    : conn?.connected && conn.acquiring === null
                      ? { label: "No answer", state: "error" as const }
                    : conn?.connected
                      ? { label: "Connected", state: "ready" as const }
                      : { label: "Disconnected", state: "off" as const }
                  // Transport and driver: needed to diagnose a connection, not
                  // to recognise a board, so they sit under Details.
                  const transport: [string, ReactNode][] = board.simulated
                    ? [['Link type', 'Simulated']]
                    : isGeneric(board) && !hasPage(board, 'sis3316') && board.vendor !== "sis3316"
                      ? connectionRows(board.connection, drivers.find((d) => d.key === board.driver)?.connection_schema)
                          .map((row) => [row.label, <span key={row.key} className="font-mono">{row.value}</span>])
                      : board.vendor === "sis3316" || hasPage(board, 'sis3316')
                        ? [['Link type', 'Ethernet'], ['IP address', <span key="ip" className="font-mono">{board.link_num}</span>]]
                        : [['VME address', <span key="vme" className="font-mono">{board.vme}</span>], ['Link type', board.link_type],
                           [board.link_type === "A4818" ? "PID" : "Link number", <span key="ln" className="font-mono">{board.link_num}</span>]]
                  const driver = driverLine(board)
                  if (driver) transport.push(['Driver', driver])
                  const channels = board.chan ?? (board.simulated ? 2 : null)
                  const configureHref = isGeneric(board)
                    ? `/board/settings?id=${encodeURIComponent(String(board.id))}`
                    : '/DAQ'
                  return (
                    <div
                      key={board.id}
                      className="relative rounded-md border bg-card p-4"
                    >
                      <p className="break-words font-semibold leading-tight">{boardLabel(board)}</p>
                      {/* A board of an added driver has no firmware to name: its
                          "dpp" is the driver's label, under Details. */}
                      {board.dpp && board.dpp !== board.driver_label && (
                        <p className="text-xs text-muted-foreground">
                          {board.dpp}{board.simulated && !/simulated/i.test(board.dpp ?? '') ? ' · Simulated' : ''}
                        </p>
                      )}
                      <dl className="mt-3 grid grid-cols-[max-content_1fr] items-center gap-x-3 gap-y-1.5 text-sm">
                        <dt className="text-muted-foreground">Connection</dt>
                        <dd className="justify-self-end"><StatusBadge state={status.state} label={status.label} /></dd>
                        {channels != null && (<>
                          <dt className="text-muted-foreground">Channels</dt>
                          <dd className="justify-self-end tabular-nums">{channels}</dd>
                        </>)}
                      </dl>

                      {board.driver_available === false && (
                        <p className="mt-3 rounded-sm border border-warning/50 bg-warning/5 px-2 py-1.5 text-xs" role="alert">
                          <span className="font-medium">Driver not loaded.</span>{' '}
                          {board.driver_error ?? 'The board takes no data.'}
                        </p>
                      )}

                      {transport.length > 0 && (
                        <details className="mt-2 text-xs">
                          <summary className="cursor-pointer select-none rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Details</summary>
                          <dl className="mt-1.5 grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1">
                            {transport.map(([label, value]) => (
                              <div key={label} className="contents">
                                <dt className="text-muted-foreground">{label}</dt>
                                <dd className="break-all text-right">{value}</dd>
                              </div>
                            ))}
                          </dl>
                        </details>
                      )}

                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        {board.driver_available !== false && (
                          <Button asChild size="sm" className="flex-1">
                            <Link href={configureHref}>
                              <SlidersHorizontal className="mr-1.5 h-3.5 w-3.5" />
                              Configure
                            </Link>
                          </Button>
                        )}
                      {!viewer && !board.simulated && <ConfirmAction
                        trigger={
                          <Button variant="ghost" size="sm" disabled={runActive}
                                  title={runActive ? "Stop the run first" : "Reopen its connection and reset it"}>
                            <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
                            Reset
                          </Button>
                        }
                        title={`Reset ${boardLabel(board)}?`}
                        description={
                          <p>
                            Reopens its connection. A CAEN board is also reset: its registers go to their
                            defaults until the next run start writes its settings.
                          </p>
                        }
                        confirmLabel={`Reset ${boardLabel(board)}`}
                        onConfirm={() => handleResetBoard(board.id)}
                      />}
                      {!viewer && <ConfirmAction
                        trigger={
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-destructive hover:text-destructive"
                            disabled={runActive}
                            title={runActive ? "Stop the run first" : undefined}
                          >
                            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                            Remove
                          </Button>
                        }
                        title={`Remove ${boardLabel(board)}?`}
                        description={
                          <p>
                            Deletes its energy calibration. The next run leaves it out.
                          </p>
                        }
                        confirmLabel={`Remove ${boardLabel(board)}`}
                        onConfirm={() => handleRemoveBoard(board.id)}
                      />}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

        {showAdd && (<>
        {/* Which kind of board: asked only when there is more than one kind,
            or an added driver that could not be loaded has to be explained. */}
        {(offered.length > 1 || broken.length > 0) && (
          <Card className="w-full mx-auto">
            <CardHeader>
              <CardTitle>Add a board</CardTitle>
              <CardDescription>
                Other hardware needs a driver, added in{' '}
                <Link href="/settings?view=drivers" className="underline underline-offset-2">Settings, Digitizer drivers</Link>.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {offered.length > 0 && (
                <div className="max-w-md space-y-2">
                  <Label htmlFor="board-driver">Kind of board</Label>
                  <Select value={chosen?.key ?? ''} onValueChange={setDriverChoice}>
                    <SelectTrigger id="board-driver">
                      <SelectValue placeholder="Choose" />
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
                        chosen.builtin ? 'built in' : 'added',
                      ].filter(Boolean).join(' · ')}
                    </p>
                  )}
                </div>
              )}
              {broken.length > 0 && (
                <div className="rounded-md border border-warning/50 bg-warning/5 px-3 py-2 text-sm">
                  <p className="font-medium">
                    {broken.length === 1 ? 'A driver did not load' : `${broken.length} drivers did not load`}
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
                    Settings, Digitizer drivers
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
                            <SelectValue placeholder="Select" />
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
                              placeholder="23456"
                              {...field}
                            />
                          </FormControl>
                        ) : (
                          <Select onValueChange={field.onChange} value={field.value}>
                            <FormControl>
                              <SelectTrigger>
                                <SelectValue placeholder="Select" />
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
                            <SelectValue placeholder="Select" />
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