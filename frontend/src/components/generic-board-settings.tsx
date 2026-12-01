"use client"

// The settings of a board whose driver has no page of its own (a
// laboratory's plug-in, or the simulated board of demo mode). Everything is
// drawn from what the driver declares (server/app/hardware/daq/base.py): the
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
  getDaqBoardSettings, getDaqDrivers, updateDaqBoardSettings,
  type DaqBoardSettings, type DaqField,
} from '@/lib/api'
import { boardLabel } from '@/lib/board-label'
import { moduleFieldLabel } from '@/lib/current-modules'
import {
  connectionRows, driverLine, groupFields, refusal, settingsChange, settingsForm, settingsProblem,
  type SettingsForm,
} from '@/lib/daq-drivers'
import { settingsSaveState } from '@/lib/hardware-views'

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
    getDaqBoardSettings(boardId)
      .then((res) => { if (!cancelled) take(res) })
      .catch((error) => {
        if (cancelled) return
        setRefused({
          status: (error as { response?: { status?: number } })?.response?.status,
          message: refusal(error, 'The settings of this board could not be read.'),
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
        <AlertTitle>{refused.status === 404 ? 'No such board' : 'These settings are not shown here'}</AlertTitle>
        <AlertDescription>
          <p role="alert">{refused.message}</p>
          <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
            {refused.status === 409 && (
              <Link href="/DAQ" className="underline underline-offset-2">Open Board settings</Link>
            )}
            <Link href="/board" className="underline underline-offset-2">Back to the boards</Link>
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
      setSaid({ ok: false, text: refusal(error, 'The settings could not be saved.') })
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="grid min-w-0 gap-6">
      <Card>
        <CardHeader>
          <CardTitle className="break-words">{boardLabel(board)}</CardTitle>
          <CardDescription className="break-words">
            {driverLine(board)}
            {/* The same settings, two entries: say so, and link the other. */}
            {context === 'board'
              ? <> · also under <Link href="/DAQ" className="underline underline-offset-2">DAQ settings</Link></>
              : <> · also under <Link href={`/board/settings?id=${encodeURIComponent(String(board.id))}`} className="underline underline-offset-2">Boards, Configure</Link></>}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-[max-content_minmax(0,1fr)]">
            <dt className="text-muted-foreground">Board ID</dt>
            <dd>{String(board.id)}</dd>
            {board.chan != null && (<>
              <dt className="text-muted-foreground">Channels</dt>
              <dd>{board.chan}</dd>
            </>)}
            {board.serial != null && board.serial !== '' && (<>
              <dt className="text-muted-foreground">Serial number</dt>
              <dd className="break-all font-mono">{String(board.serial)}</dd>
            </>)}
            {board.firmware && (<>
              <dt className="text-muted-foreground">Firmware</dt>
              <dd className="break-all font-mono">{board.firmware}</dd>
            </>)}
            {connection.map((row) => (
              <div key={row.key} className="contents">
                <dt className="text-muted-foreground">{row.label}</dt>
                <dd className="break-all font-mono">{row.value}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>

      {running && (
        <p className="rounded-md border border-warning/50 bg-warning/5 px-3 py-2 text-sm" role="note">
          <span className="font-medium">A run is going.</span>{' '}
          {data.online
            ? 'What you save here applies at once, to the running acquisition.'
            : 'What you save here is kept and applies from the next run.'}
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
                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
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
              <table className="w-full border-separate border-spacing-0 text-sm">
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
                        <td key={field.key} className={`border-b px-2 py-2 align-middle ${field.type === 'boolean' ? '' : 'min-w-[8rem]'}`}>
                          <SchemaControl
                            field={field}
                            id={`ch-${boardId}-${n}-${field.key}`}
                            label={`Channel ${n}: ${moduleFieldLabel(field)}`}
                            value={values[field.key]}
                            onChange={(value) => setChannel(n, field.key, value)}
                          />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="grid gap-4 sm:hidden">
              {form.channels.map((values, n) => (
                <fieldset key={n} className="grid gap-3 rounded-lg border p-3">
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
            <Button variant="outline" onClick={() => { setForm(read); setSaid(null) }}
                    disabled={saving || (!change && !problem)}>
              Discard changes
            </Button>
            {!problem && !said && (
              <span className={`text-xs ${change ? 'font-medium text-foreground' : 'text-muted-foreground'}`} role="status">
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
                {format.reader && (
                  <p className="mt-0.5 break-words text-muted-foreground">
                    <span className="font-medium text-foreground">Read with</span> {format.reader}
                  </p>
                )}
                {/* Byte order and field widths: for whoever writes a reader. */}
                {(format.description || format.documentation) && (
                  <details className="mt-1 text-xs text-muted-foreground">
                    <summary className="cursor-pointer select-none rounded-sm hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">Record layout</summary>
                    {format.description && <p className="mt-1 break-words">{format.description}</p>}
                    {format.documentation && <p className="mt-1 break-all">Described in: {format.documentation}</p>}
                  </details>
                )}
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  )
}
