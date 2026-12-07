'use client'

/**
 * Saved analyses on the Analysis page: the list (left panel), the head of an
 * open report (results panel), and saving a finished result as a report or as
 * the next version of one.
 */

import { useEffect, useState } from 'react'
import { AlertTriangle, FileText, Pencil, Play, Trash2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import {
  addAnalysisReportVersion, createAnalysisReport, getAnalysisReport, updateAnalysisReport,
  type AnalysisReport, type AnalysisReportKind, type AnalysisReportSummary,
} from '@/lib/api'
import { formatDateTime } from '@/lib/datetime'
import { CompareChart } from './results'

export const KIND_LABELS: Record<AnalysisReportKind, string> = {
  yield: 'Yield', target_scan: 'Target scan', efficiency: 'Efficiency', calibration: 'Calibration', other: 'Other',
}
const KINDS = Object.keys(KIND_LABELS) as AnalysisReportKind[]

/** "12", "12–15", "12, 14–16, 20". */
export function runList(runs: number[]): string {
  const sorted = Array.from(new Set(runs)).sort((a, b) => a - b)
  const parts: string[] = []
  for (let i = 0; i < sorted.length; i++) {
    let j = i
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++
    parts.push(j > i ? `${sorted[i]}–${sorted[j]}` : String(sorted[i]))
    i = j
  }
  return parts.join(', ')
}

const SELECT = 'h-9 w-full rounded-md border bg-background px-2 text-sm'

export function ReportList({ reports, openId, filter, onFilter, onOpen, checked, onCheck, onCompare }: {
  reports: AnalysisReportSummary[]; openId: string | null; filter: string
  onFilter: (v: string) => void; onOpen: (r: AnalysisReportSummary) => void
  /** Ticked for Compare. */
  checked: string[]; onCheck: (id: string, on: boolean) => void; onCompare: () => void
}) {
  const shown = reports.filter((r) => `${r.name} ${KIND_LABELS[r.kind]} ${r.note} ${r.author}`.toLowerCase().includes(filter.toLowerCase()))
  return <>
    <Input aria-label="Search reports" placeholder="Search reports…" value={filter} onChange={(e) => onFilter(e.target.value)} />
    {!reports.length && <p className="py-4 text-sm text-muted-foreground">No saved analyses yet. Run a workflow, then Save as report.</p>}
    {reports.length > 1 && (
      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>Tick two or more to compare their scans</span>
        <Button size="sm" variant="outline" className="h-7" disabled={checked.length < 2} onClick={onCompare}>Compare{checked.length > 1 ? ` (${checked.length})` : ''}</Button>
      </div>
    )}
    {shown.map((r) => (
      <div key={r.id} className={`flex items-start gap-2 rounded-lg border p-3 transition-colors hover:border-primary hover:bg-primary/5 ${openId === r.id ? 'border-primary bg-primary/5' : ''}`}>
      {reports.length > 1 && <input type="checkbox" aria-label={`Compare ${r.name}`} className="mt-1 h-4 w-4 shrink-0 accent-primary"
                                    checked={checked.includes(r.id)} onChange={(e) => onCheck(r.id, e.target.checked)} />}
      <button type="button" onClick={() => onOpen(r)} className="min-w-0 flex-1 text-left">
        <span className="flex items-start justify-between gap-2">
          <span className="min-w-0 break-words text-sm font-medium">{r.name}</span>
          <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">{KIND_LABELS[r.kind]}</span>
        </span>
        <span className="mt-1 block text-xs text-muted-foreground">
          v{r.latest}{r.runs.length ? ` · runs ${runList(r.runs)}` : ''} · {r.latest_author || r.author}, {formatDateTime(r.latest_at)}
        </span>
      </button>
      </div>
    ))}
  </>
}

export function ReportHead({ report, canEdit = true, canDelete, busy, onVersion, onOpenWorkflow, onChanged, onDelete, onClose }: {
  report: AnalysisReport; canEdit?: boolean; canDelete: boolean; busy: boolean
  onVersion: (v: number) => void; onOpenWorkflow: () => void
  onChanged: (r: AnalysisReport) => void; onDelete: () => void; onClose: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [name, setName] = useState(report.name)
  const [kind, setKind] = useState<AnalysisReportKind>(report.kind)
  const [note, setNote] = useState(report.note)
  const [error, setError] = useState('')
  useEffect(() => { setName(report.name); setKind(report.kind); setNote(report.note) }, [report])
  const v = report.version
  const save = async () => {
    setError('')
    try {
      await updateAnalysisReport(report.id, { name, kind, note })
      // The version being looked at stays the one shown.
      onChanged(await getAnalysisReport(report.id, report.version.version)); setEditing(false)
    }
    catch (e) { setError((e as { response?: { data?: { message?: string } } })?.response?.data?.message || 'Not saved.') }
  }
  return <section className="space-y-3 border-b pb-4" aria-label="Saved analysis">
    <div className="flex items-start justify-between gap-2">
      <div className="min-w-0">
        <h2 className="flex items-center gap-2 break-words font-semibold"><FileText size={16} className="shrink-0 text-muted-foreground" />{report.name}</h2>
        <p className="text-xs text-muted-foreground">{KIND_LABELS[report.kind]} · saved by {report.author}</p>
      </div>
      <div className="flex shrink-0">
        {canEdit && <Button size="icon" variant="ghost" aria-label="Edit name, kind and note" onClick={() => setEditing(true)}><Pencil size={15} /></Button>}
        {canDelete && <Button size="icon" variant="ghost" aria-label="Delete report" disabled={busy} onClick={onDelete}><Trash2 size={15} /></Button>}
        <Button size="icon" variant="ghost" aria-label="Close report" onClick={onClose}><X size={15} /></Button>
      </div>
    </div>
    {report.note && <p className="whitespace-pre-wrap break-words text-sm">{report.note}</p>}
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <label className="flex items-center gap-1.5">Version
        <select aria-label="Version" className="h-8 rounded-md border bg-background px-2 text-sm" value={v.version}
                onChange={(e) => onVersion(Number(e.target.value))}>
          {[...report.history].reverse().map((h) => <option key={h.version} value={h.version}>v{h.version} · {formatDateTime(h.created_at)}</option>)}
        </select>
      </label>
      <span className="text-muted-foreground">{v.author}{v.runs.length ? ` · runs ${runList(v.runs)}` : ''}</span>
    </div>
    {v.note && <p className="text-xs text-muted-foreground">{v.note}</p>}
    {v.out_of_date.length > 0 && (
      <div role="status" className="space-y-1 rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
        <p className="flex items-center gap-1.5 font-medium"><AlertTriangle size={14} />Out of date: run it again for a new version.</p>
        <ul className="list-disc pl-5">{v.out_of_date.slice(0, 6).map((r) => <li key={r}>{r}</li>)}</ul>
      </div>
    )}
    <Button size="sm" variant="outline" disabled={busy} onClick={onOpenWorkflow}><Play size={14} className="mr-2" />Open its workflow</Button>
    <Dialog open={editing} onOpenChange={setEditing}><DialogContent>
      <DialogHeader><DialogTitle>Report</DialogTitle></DialogHeader>
      <label className="space-y-1 text-sm">Name<Input maxLength={120} value={name} onChange={(e) => setName(e.target.value)} /></label>
      <label className="space-y-1 text-sm">Kind<select className={SELECT} value={kind} onChange={(e) => setKind(e.target.value as AnalysisReportKind)}>{KINDS.map((k) => <option key={k} value={k}>{KIND_LABELS[k]}</option>)}</select></label>
      <label className="space-y-1 text-sm">Note<Textarea maxLength={5000} value={note} onChange={(e) => setNote(e.target.value)} /></label>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <DialogFooter><Button disabled={!name.trim()} onClick={() => void save()}>Save</Button></DialogFooter>
    </DialogContent></Dialog>
  </section>
}

/** Save the finished result: as a new report, or as the next version of the
 *  report whose workflow was opened. */
export function SaveReportDialog({ open, onOpenChange, jobId, base, defaultName, onSaved }: {
  open: boolean; onOpenChange: (o: boolean) => void; jobId: string | null
  base: { id: string; name: string; next: number } | null; defaultName: string
  onSaved: (r: AnalysisReport) => void
}) {
  const [asVersion, setAsVersion] = useState(!!base)
  const [name, setName] = useState(defaultName)
  const [kind, setKind] = useState<AnalysisReportKind>('yield')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (open) { setAsVersion(!!base); setName(defaultName); setNote(''); setError('') } }, [open, base, defaultName])
  const save = async () => {
    if (!jobId) return
    setBusy(true); setError('')
    try {
      onSaved(asVersion && base
        ? await addAnalysisReportVersion(base.id, { job_id: jobId, note })
        : await createAnalysisReport({ name, kind, note, job_id: jobId }))
      onOpenChange(false)
    } catch (e) {
      setError((e as { response?: { data?: { message?: string } } })?.response?.data?.message || 'Not saved.')
    } finally { setBusy(false) }
  }
  return <Dialog open={open} onOpenChange={onOpenChange}><DialogContent>
    <DialogHeader><DialogTitle>Save as report</DialogTitle></DialogHeader>
    {base && (
      <div className="grid gap-2 text-sm">
        <label className="flex items-center gap-2"><input type="radio" checked={asVersion} onChange={() => setAsVersion(true)} />Version {base.next} of “{base.name}”</label>
        <label className="flex items-center gap-2"><input type="radio" checked={!asVersion} onChange={() => setAsVersion(false)} />A new report</label>
      </div>
    )}
    {!(asVersion && base) && <>
      <label className="space-y-1 text-sm">Name<Input aria-label="Report name" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} placeholder="7Be(p,γ) yield, 2026 scan" /></label>
      <label className="space-y-1 text-sm">Kind<select aria-label="Report kind" className={SELECT} value={kind} onChange={(e) => setKind(e.target.value as AnalysisReportKind)}>{KINDS.map((k) => <option key={k} value={k}>{KIND_LABELS[k]}</option>)}</select></label>
    </>}
    <label className="space-y-1 text-sm">{asVersion && base ? 'What changed' : 'Note'}<Textarea aria-label="Report note" maxLength={asVersion && base ? 2000 : 5000} value={note} onChange={(e) => setNote(e.target.value)}
      placeholder={asVersion && base ? 'Runs 19–22 added' : 'Target, detector, what the numbers are for'} /></label>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <DialogFooter><Button disabled={busy || !jobId || (!(asVersion && base) && !name.trim())} onClick={() => void save()}>Save</Button></DialogFooter>
  </DialogContent></Dialog>
}

/** Several reports side by side: their scans on one chart (latest versions). */
export function CompareView({ reports, onClose }: { reports: AnalysisReport[]; onClose: () => void }) {
  const sets = reports.flatMap((r) => {
    const scans = r.version.result.plots.filter((p): p is Exclude<typeof p, { kind: 'histogram' }> => p.kind !== 'histogram' && p.kind !== 'time')
    return scans.map((plot) => ({ name: scans.length > 1 ? `${r.name} · ${plot.title}` : r.name, plot }))
  })
  const without = reports.filter((r) => !r.version.result.plots.some((p) => p.kind !== 'histogram' && p.kind !== 'time'))
  return <section className="space-y-3" aria-label="Comparison">
    <div className="flex items-start justify-between gap-2">
      <div className="min-w-0"><h2 className="font-semibold">Comparison</h2>
        <p className="text-xs text-muted-foreground">{reports.map((r) => `${r.name} v${r.version.version}`).join(' · ')}</p></div>
      <Button size="icon" variant="ghost" aria-label="Close comparison" onClick={onClose}><X size={15} /></Button>
    </div>
    {sets.length ? <CompareChart sets={sets} /> : <p className="text-sm text-muted-foreground">None of these has a scan to compare (a Plot Series node).</p>}
    {without.length > 0 && sets.length > 0 && <p className="text-xs text-muted-foreground">No scan in: {without.map((r) => r.name).join(', ')}.</p>}
    {reports.some((r) => r.version.out_of_date.length) && (
      <p className="text-xs text-warning">Out of date: {reports.filter((r) => r.version.out_of_date.length).map((r) => r.name).join(', ')}. Open it for why.</p>
    )}
  </section>
}
