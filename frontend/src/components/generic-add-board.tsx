"use client"

// "Add a board" for a driver without a form of its own (a laboratory's
// plug-in): the fields are those the driver declares for reaching a board
// (its connection schema), so a new driver needs no change here.
import { useEffect, useState } from 'react'
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useToast } from "@/components/ui/use-toast"
import { Network, Plus, Radar, Search } from 'lucide-react'
import { SchemaFields } from '@/components/schema-fields'
import {
  addBoard, probeDaqDriver, scanDaqDriver,
  type DaqDriver, type DaqProbeResult, type DaqScanResult,
} from '@/lib/api'
import { moduleFormPayload, moduleFormProblem, moduleFormValues } from '@/lib/current-modules'
import { boardIdProblem, connectionRows, nextBoardId, refusal, scanFormValues } from '@/lib/daq-drivers'

type Props = {
  driver: DaqDriver
  boards: { id?: string | number | null }[]
  disabled?: boolean
  onAdded: () => void
}

export function GenericAddBoard({ driver, boards, disabled, onAdded }: Props) {
  const { toast } = useToast()
  const schema = driver.connection_schema ?? []
  const max = driver.max_board_id
  const suggested = nextBoardId(boards, max)
  const [id, setId] = useState(suggested == null ? '' : String(suggested))
  const [idEdited, setIdEdited] = useState(false)
  const [values, setValues] = useState(() => moduleFormValues(schema, undefined))
  const [probing, setProbing] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [adding, setAdding] = useState(false)
  const [answer, setAnswer] = useState<DaqProbeResult | null>(null)
  // What the server said when nothing answered or the board was refused: it
  // stays next to the form, where the values to correct are.
  const [said, setSaid] = useState<string | null>(null)
  const [found, setFound] = useState<DaqScanResult[] | null>(null)

  // The board list arrives after the first render, and changes when a board
  // is added: a suggested number that is now taken moves on to the next free one.
  const taken = boards.some((b) => String(b.id) === id.trim())
  useEffect(() => {
    if ((taken || id === '') && !idEdited && suggested != null) setId(String(suggested))
  }, [taken, id, idEdited, suggested])

  const set = (key: string, value: string | boolean) => {
    setValues((old) => ({ ...old, [key]: value }))
    setAnswer(null)
    setSaid(null)
  }
  const idProblem = boardIdProblem(id, boards, max)
  const problem = moduleFormProblem(schema, values)

  async function probe() {
    if (problem) return
    setProbing(true)
    setAnswer(null)
    setSaid(null)
    try {
      setAnswer(await probeDaqDriver(driver.key, moduleFormPayload(schema, values)))
    } catch (error) {
      setSaid(refusal(error, 'No answer.'))
    } finally {
      setProbing(false)
    }
  }

  async function scan() {
    setScanning(true)
    setSaid(null)
    try {
      setFound((await scanDaqDriver(driver.key)).found)
    } catch (error) {
      setFound(null)
      setSaid(refusal(error, `${driver.label}: search failed.`))
    } finally {
      setScanning(false)
    }
  }

  function use(entry: DaqScanResult) {
    setValues(scanFormValues(schema, entry.connection))
    setAnswer(null)
    setSaid(null)
  }

  async function add() {
    if (idProblem || problem) return
    setAdding(true)
    setSaid(null)
    try {
      await addBoard({ id: id.trim(), driver: driver.key, connection: moduleFormPayload(schema, values) })
      toast({ title: `Board ${id.trim()} added` })
      setAnswer(null)
      setFound(null)
      setIdEdited(false)
      // The next board is another one: not the same address again.
      setValues(moduleFormValues(schema, undefined))
      onAdded()
    } catch (error) {
      setSaid(refusal(error, 'Board not added.'))
    } finally {
      setAdding(false)
    }
  }

  return (
    <Card className="w-full mx-auto">
      <CardHeader>
        <CardTitle>Add a board: {driver.label}</CardTitle>
        <CardDescription>
          {driver.description && driver.description !== driver.label
            ? `${driver.description.replace(/\.$/, '')}.` : ''}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="generic-board-id">Board ID</Label>
            <Input id="generic-board-id" inputMode="numeric" value={id}
                   onChange={(e) => { setId(e.target.value); setIdEdited(true) }} />
            {max != null && <p className="text-xs text-muted-foreground">0 to {max}</p>}
          </div>
          <SchemaFields schema={schema} values={values} onChange={set} idPrefix={`add-${driver.key}`} />
        </div>

        {found && (
          <div className="rounded-lg border p-4 text-sm">
            <p className="font-medium">
              {found.length === 0 ? 'No board found.'
                : found.length === 1 ? '1 board found' : `${found.length} boards found`}
            </p>
            <ul className="mt-2 grid gap-2">
              {found.map((entry, index) => (
                <li key={index} className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/30 px-3 py-2">
                  <span className="min-w-0">
                    <span className="block break-words font-medium">{entry.label}</span>
                    <span className="block break-all text-xs text-muted-foreground">
                      {[entry.serial != null && entry.serial !== '' ? `serial ${entry.serial}` : null,
                        entry.channels != null ? `${entry.channels} channels` : null,
                        ...connectionRows(entry.connection, schema).map((row) => `${row.label}: ${row.value}`),
                      ].filter(Boolean).join(' · ')}
                    </span>
                  </span>
                  <Button type="button" size="sm" variant="outline" onClick={() => use(entry)}>Use</Button>
                </li>
              ))}
            </ul>
          </div>
        )}

        {answer && (
          <div className="rounded-lg border bg-muted/30 p-4 text-sm" role="status">
            <div className="flex items-center gap-2 font-medium">
              <Network className="h-4 w-4 shrink-0 text-primary" />
              {answer.model ?? 'Board found'}
            </div>
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
              <dt className="text-muted-foreground">Serial number</dt>
              <dd className="break-all font-mono">{answer.serial ?? '—'}</dd>
              <dt className="text-muted-foreground">Firmware</dt>
              <dd className="break-all font-mono">{answer.firmware ?? '—'}</dd>
              <dt className="text-muted-foreground">Channels</dt>
              <dd>{answer.channels ?? '—'}</dd>
            </dl>
          </div>
        )}

        {(idEdited && idProblem) || problem ? (
          <p className="text-xs text-destructive" role="alert">{(idEdited && idProblem) || problem}</p>
        ) : null}
        {said && <p className="text-sm text-destructive" role="alert">{said}</p>}

        <div className="flex flex-wrap gap-2">
          {driver.capabilities?.scan && (
            <Button type="button" variant="outline" onClick={scan} disabled={scanning || disabled}
                    title={disabled ? "Stop the run first" : undefined}>
              <Radar className="mr-1.5 h-4 w-4" />
              {scanning ? "Looking…" : "Find boards"}
            </Button>
          )}
          <Button type="button" variant="outline" onClick={probe} disabled={probing || disabled || !!problem}>
            <Search className="mr-1.5 h-4 w-4" />
            {probing ? "Checking…" : "Check connection"}
          </Button>
          <Button type="button" onClick={add}
                  disabled={adding || disabled || !!idProblem || !!problem}
                  title={disabled ? "Stop the run first" : undefined}>
            <Plus className="mr-1.5 h-4 w-4" />
            {adding ? "Adding…" : "Add board"}
          </Button>
        </div>
      </CardContent>
    </Card>
  )
}
