"use client"

// The settings of a board whose driver has no page of its own (a
// laboratory's plug-in, or the simulated board of demo mode). Everything is
// drawn from what the driver declares (server/app/boards/drivers/base.py): the
// board's fields under their headings, one row of fields per channel, and
// the files the board writes. A new driver needs no change here.
import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { TabLoading } from '@/components/ui/tab-loading'
import { SchemaControl, SchemaFields } from '@/components/schema-fields'
import { useRunStatus } from '@/hooks/use-run-status'
import {
  getDaqBoardSettings, getDaqBoards, getDaqDrivers, updateDaqBoardSettings,
  type DaqBoardSettings, type DaqField,
} from '@/lib/api'
import { boardLabel } from '@/lib/board-label'
import { moduleFieldLabel } from '@/lib/current-modules'
import {
  connectionRows, driverLine, groupFields, refusal, settingsChange, settingsForm, settingsProblem,
  type SettingsForm,
} from '@/lib/daq-drivers'
import { settingsSaveState, splitReader } from '@/lib/hardware-views'

type Refused = { status: number | undefined; message: string }

export function GenericBoardSettings({ boardId, context = 'daq' }: {
  boardId: string
  /** Where it is shown: the board's own page (/board/settings) or DAQ settings. */
  context?: 'board' | 'daq'
}) {
  const [data, setData] = useState<DaqBoardSettings | null>(null)
  const [refused, setRefused] = useState<Refused | null>(null)
  // What was read, and what the form holds now: only the difference is sent.
  const [read, setRead] = useState<SettingsForm>({ board: {}, channels: [] })
  const [form, setForm] = useState<SettingsForm>({ board: {}, channels: [] })
  const [connectionSchema, setConnectionSchema] = useState<DaqField[] | undefined>(undefined)
  const [saving, setSaving] = useState(false)
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const runKnown = useRunStatus((st) => st.known)
  const runGoing = useRunStatus((st) => st.isRunning)

  const take = useCallback((res: DaqBoardSettings) => {
    setData(res)
    const start = settingsForm(res.board_schema, res.channel_schema, res.settings)
    setRead(start)
    setForm(start)
  }, [])

  useEffect(() => {
    let cancelled = false
    setData(null)
    setRefused(null)
    setSaid(null)
    // A board whose driver has its own pages (CAEN, SIS3316) is not asked
    // here at all: it is set up under DAQ settings (asking only gets a 409).
    Promise.all([getDaqBoards(), getDaqDrivers()])
      .then(([list, drivers]) => {
        const board = list.boards.find((b) => String(b.id) === String(boardId))
        const own = board && drivers.drivers.find((d) => d.key === board.driver)?.pages?.length
        if (own) {
          const err = Object.assign(new Error('own pages'), {
            response: { status: 409, data: { message: `A ${board!.driver_label} is set up under DAQ settings.` } },
          })
          throw err
        }
        return getDaqBoardSettings(boardId)
      })
      .then((res) => { if (!cancelled) take(res) })
      .catch((error) => {
        if (cancelled) return
        setRefused({
          status: (error as { response?: { status?: number } })?.response?.status,
          message: refusal(error, 'Settings not read.'),
        })
      })
    return () => { cancelled = true }
  }, [boardId, take])

  // The names the driver gives the connection values; without them the keys are shown.
  const driverKey = data?.board.driver
  useEffect(() => {
    if (!driverKey) return
    let cancelled = false
    getDaqDrivers()
      .then((res) => { if (!cancelled) setConnectionSchema(res.drivers.find((d) => d.key === driverKey)?.connection_schema) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [driverKey])

  if (refused) {
    // 409: a CAEN or SIS3316 board (set up on its own page), or a board whose driver is missing.
    return (
      <Alert variant={refused.status === 409 ? 'default' : 'destructive'}>
        <AlertTitle>{refused.status === 404 ? 'No such board' : 'Not set up on this page'}</AlertTitle>
        <AlertDescription>
          <p role="alert">{refused.message}</p>
          <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
            {refused.status === 409 && (
              <Link href="/DAQ" className="underline underline-offset-2">Open DAQ settings</Link>
            )}
            <Link href="/board" className="underline underline-offset-2">Boards</Link>
          </p>
        </AlertDescription>
      </Alert>
    )
  }
  if (!data) return <TabLoading />

  const { board, board_schema: boardSchema, channel_schema: channelSchema } = data
  const running = runKnown ? runGoing : data.running
  const problem = settingsProblem(boardSchema, channelSchema, form)
  const change = problem ? null : settingsChange(boardSchema, channelSchema, read, form)
  const connection = connectionRows(board.connection, connectionSchema)
  const groups = groupFields(boardSchema)

  const setBoard = (key: string, value: string | boolean) => {
    setForm((old) => ({ ...old, board: { ...old.board, [key]: value } }))
    setSaid(null)
  }
  const setChannel = (n: number, key: string, value: string | boolean) => {
    setForm((old) => ({ ...old, channels: old.channels.map((values, i) => i === n ? { ...values, [key]: value } : values) }))
    setSaid(null)
  }

  const save = async () => {
    if (!change) return
    setSaving(true)
    setSaid(null)
    try {
      const res = await updateDaqBoardSettings(boardId, change)
      take(res)
      setSaid({ ok: true, text: res.message || 'Saved.' })
    } catch (error) {
      // The server's own sentence ("Channel 1: Threshold cannot be above …"),
      // next to the form: nothing was changed, the values stay to be corrected.
      setSaid({ ok: false, text: refusal(error, 'Not saved.') })
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="grid min-w-0 gap-6">
      {/* Who the board is, in one line under the page title: it was a card
          of its own. Connection details follow for a board that has them. */}
      <p className="min-w-0 break-words text-sm text-muted-foreground">
        <span className="font-medium text-foreground">{boardLabel(board)}</span>
        {[
          driverLine(board),
          board.chan != null ? `${board.chan} channels` : null,
          board.serial != null && board.serial !== '' ? `serial ${board.serial}` : null,
          board.firmware ? `firmware ${board.firmware}` : null,
          ...connection.map((row) => `${row.label.toLowerCase()} ${row.value}`),
        ].filter(Boolean).map((part) => ` · ${part}`).join('')}
        {/* The same settings, two entries: say so, and link the other. */}
        {context === 'board'
          ? <> · also under <Link href="/DAQ" className="underline underline-offset-2">DAQ settings</Link></>
          : <> · also under <Link href={`/board/settings?id=${encodeURIComponent(String(board.id))}`} className="underline underline-offset-2">Boards, Configure</Link></>}
      </p>

      {running && (
        <p className="text-sm text-warning" role="note">
          <span className="font-medium">Run in progress.</span>{' '}
          {data.online
            ? 'Changes apply at once.'
            : 'Changes apply from the next run.'}
        </p>
      )}

      {boardSchema.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Board-wide</CardTitle>
          </CardHeader>
          <CardContent className="space-y-6">
            {groups.map(({ group, fields }) => (
              <div key={group || 'general'} className="space-y-3">
                {group && <h3 className="text-sm font-semibold">{group}</h3>}
                {/* Fields as wide as a value needs, not a third of the page. */}
                <div className="grid grid-cols-[repeat(auto-fill,minmax(0,16rem))] gap-4">
                  <SchemaFields schema={fields} values={form.board} onChange={setBoard} idPrefix={`board-${boardId}`} />
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {channelSchema.length > 0 && form.channels.length > 0 && (
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle>Channels</CardTitle>
          </CardHeader>
          <CardContent>
            {/* From sm up a table, scrolling sideways inside the card when the
                driver has many fields; on a phone one block per channel. */}
            <div className="hidden overflow-x-auto sm:block">
              <table className="border-separate border-spacing-0 text-sm">
                <thead>
                  <tr>
                    <th scope="col" className="sticky left-0 z-10 border-b bg-card py-2 pr-3 text-left text-xs font-semibold text-muted-foreground">
                      Channel
                    </th>
                    {channelSchema.map((field) => (
                      <th key={field.key} scope="col" title={field.help || undefined}
                          className="whitespace-nowrap border-b px-2 py-2 text-left text-xs font-semibold text-muted-foreground">
                        {moduleFieldLabel(field)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {form.channels.map((values, n) => (
                    <tr key={n}>
                      <th scope="row" className="sticky left-0 z-10 border-b bg-card py-2 pr-3 text-left font-mono font-medium">{n}</th>
                      {channelSchema.map((field) => (
                        <td key={field.key} className="border-b px-2 py-2 align-middle">
                          {/* Sized to a value (about 8 characters), not stretched across the page. */}
                          <div className={field.type === 'boolean' ? '' : field.type === 'number' ? 'w-32' : 'w-48'}>
                          <SchemaControl
                            field={field}
                            id={`ch-${boardId}-${n}-${field.key}`}
                            label={`Channel ${n}: ${moduleFieldLabel(field)}`}
                            value={values[field.key]}
                            onChange={(value) => setChannel(n, field.key, value)}
                          />
                          </div>
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="grid gap-4 sm:hidden">
              {form.channels.map((values, n) => (
                <fieldset key={n} className="grid max-w-[16rem] gap-3">
                  <legend className="px-1 text-sm font-semibold">Channel {n}</legend>
                  <SchemaFields schema={channelSchema} values={values}
                                onChange={(key, value) => setChannel(n, key, value)}
                                idPrefix={`chm-${boardId}-${n}`} />
                </fieldset>
              ))}
            </div>
            {channelSchema.some((f) => f.help) && (
              <ul className="mt-3 hidden gap-0.5 text-xs text-muted-foreground sm:grid">
                {channelSchema.filter((f) => f.help).map((f) => (
                  <li key={f.key}><span className="font-medium">{f.label}:</span> {f.help}</li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      )}

      {boardSchema.length === 0 && channelSchema.length === 0 ? (
        <p className="text-sm text-muted-foreground">This board has no settings.</p>
      ) : (
        <div className="grid gap-2">
          {problem && <p className="text-sm text-destructive" role="alert">{problem}</p>}
          {said && !said.ok && <p className="text-sm text-destructive" role="alert">{said.text}</p>}
          {said?.ok && <p className="text-sm text-success" role="status">{said.text}</p>}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={save} disabled={saving || !change}>
              {saving ? 'Saving…' : 'Save settings'}
            </Button>
            {/* Discard and the save state only when there is something unsaved. */}
            {(change || problem) && (
              <Button variant="outline" onClick={() => { setForm(read); setSaid(null) }} disabled={saving}>
                Discard changes
              </Button>
            )}
            {change && !problem && !said && (
              <span className="text-xs font-medium" role="status">
                {settingsSaveState(change, { running, online: !!data.online })}
              </span>
            )}
          </div>
        </div>
      )}

      {data.data_formats.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Output files</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4">
            {data.data_formats.map((format) => (
              <div key={`${format.name}-${format.pattern}`} className="min-w-0 text-sm">
                <p className="font-medium">
                  {format.name}{' '}
                  {format.pattern && <span className="break-all font-mono text-xs font-normal text-muted-foreground">{format.pattern}</span>}
                </p>
                {(() => {
                  // What a physicist reads it with up front; module paths, byte
                  // order and field widths are for whoever writes a reader.
                  const reader = splitReader(format.reader ?? '')
                  return (<>
                    {reader.plain && (
                      <p className="mt-0.5 break-words text-muted-foreground">
                        <span className="font-medium text-foreground">Read with</span> {reader.plain}
                      </p>
                    )}
                    {(format.description || format.documentation || reader.code.length > 0) && (
                      <details className="mt-1 text-xs text-muted-foreground">
                        <summary className="cursor-pointer select-none rounded-sm hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Record layout</summary>
                        {format.description && <p className="mt-1 break-words">{format.description}</p>}
                        {reader.code.map((c) => <p key={c} className="mt-1 break-all font-mono">{c}</p>)}
                        {format.documentation && <p className="mt-1 break-all">Described in: {format.documentation}</p>}
                      </details>
                    )}
                  </>)
                })()}
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
