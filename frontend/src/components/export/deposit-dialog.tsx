'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { AlertTriangle, ArrowLeft, Loader2, Plus, Trash2, Upload } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { useToast } from '@/components/ui/use-toast'
import { createDeposit, prefillDeposit } from '@/lib/api'
import {
  cleanDepositForm, depositFormProblems, formatSize, orcidProblem, repositoryName, runCount, runListText,
  type Deposit, type DepositForm, type DepositPrefill, type ExportSelection,
} from '@/lib/export'
import { serverMessage } from '@/lib/logbook'

const NONE = '-'
const OTHER = '+'

export interface DepositDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  selection: ExportSelection
  contents: string[]
  /** A published deposit this is a new version of. */
  versionOf?: string | null
  /** Back to the export dialog this was opened from. */
  onBack?: () => void
  onStarted?: (deposit: Deposit) => void
}

/**
 * Deposit runs in the experiment's repository: what the record will say,
 * filled in from the experiment description, and "Create draft". The draft is
 * not public; publishing is a separate step, on the repository or under
 * Logbook, Exports.
 */
export function DepositDialog({ open, onOpenChange, selection, contents, versionOf = null, onBack, onStarted }: DepositDialogProps) {
  const { toast } = useToast()
  const [prefill, setPrefill] = useState<DepositPrefill | null>(null)
  const [form, setForm] = useState<DepositForm | null>(null)
  const [licenseChoice, setLicenseChoice] = useState(NONE)
  const [failed, setFailed] = useState('')
  const [busy, setBusy] = useState(false)
  const [made, setMade] = useState<Deposit | null>(null)
  const key = JSON.stringify([selection, contents, versionOf])

  useEffect(() => {
    if (!open) return
    setPrefill(null); setForm(null); setFailed(''); setMade(null)
    prefillDeposit(selection, contents, versionOf)
      .then((found) => {
        setPrefill(found)
        setForm(found.form)
        const license = found.form.license
        setLicenseChoice(!license ? NONE : found.licenses.some((l) => l.id === license) ? license : OTHER)
      })
      .catch((e) => setFailed(serverMessage(e, 'The server did not answer.')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, key])

  const change = (patch: Partial<DepositForm>) => setForm((f) => (f ? { ...f, ...patch } : f))
  const problems = form ? depositFormProblems(form) : []
  const noToken = prefill ? !prefill.repository.has_token : false
  const where = prefill ? repositoryName(prefill.repository.base_url) : 'the repository'

  const create = async () => {
    if (!form) return
    setBusy(true)
    try {
      const deposit = await createDeposit({ selection, contents, form: cleanDepositForm(form), version_of: versionOf })
      setMade(deposit)
      onStarted?.(deposit)
    } catch (e) {
      toast({ title: 'No draft was made', description: serverMessage(e, 'The repository did not make the draft.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        {made ? (
          <>
            <DialogHeader>
              <DialogTitle>The draft is made</DialogTitle>
              <DialogDescription>
                {where} reserved the DOI <span className="font-mono">{made.doi}</span> for it. Nothing is
                public yet.
              </DialogDescription>
            </DialogHeader>
            <ol className="list-decimal space-y-1.5 pl-5 text-sm">
              <li>The dataset is being written and sent now. This goes on if you close the page; how far it is shows under Logbook, Exports.</li>
              <li>When everything has arrived, read the draft on the repository{made.html_url ? <> (<a className="underline underline-offset-2" href={made.html_url} target="_blank" rel="noreferrer">open it</a>)</> : ''}.</li>
              <li>Publish it there, or with <strong>Publish</strong> under Logbook, Exports. Only then does the DOI work, and is written to the runs.</li>
            </ol>
            <DialogFooter>
              <Button asChild variant="outline"><Link href="/logbook?tab=exports">Go to Exports</Link></Button>
              <Button onClick={() => onOpenChange(false)}>Close</Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle>{versionOf ? 'Deposit a new version' : 'Deposit in a repository'}</DialogTitle>
              <DialogDescription>
                {prefill
                  ? <>A draft record on <strong>{where}</strong> with {runCount(prefill.runs.length)} ({runListText(prefill.runs, 5)}), about {formatSize(prefill.total_bytes)}. A draft is not public: nothing is published until someone says so.</>
                  : 'What the record will say. It is filled in from the experiment description.'}
              </DialogDescription>
            </DialogHeader>

            {failed && <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>}
            {!failed && (!prefill || !form) && (
              <p className="flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Reading the experiment description…</p>
            )}

            {prefill && form && (
              <>
                {prefill.repository.test ? (
                  <p role="note" className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
                    <strong>{where} is for trying out.</strong> A record there is not kept, and its DOI is not a real one.
                    The repository is chosen under <Link className="underline underline-offset-2" href="/settings?view=repository">Settings, Data repository</Link>.
                  </p>
                ) : (
                  <p role="note" className="rounded-md border p-3 text-sm">
                    This goes to <strong>{where}</strong>, which gives real DOIs. A draft can still be discarded; a published record cannot.
                  </p>
                )}
                {noToken && (
                  <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">
                    No access token is set for {where}. Enter one under <Link className="underline underline-offset-2" href="/settings?view=repository">Settings, Data repository</Link> first.
                  </p>
                )}
                {prefill.version_of && (
                  <p className="text-sm text-muted-foreground">
                    A new version of “{prefill.version_of.title}” ({prefill.version_of.doi}). The earlier version stays as it is.
                  </p>
                )}
                {prefill.warnings.map((warning) => (
                  <p key={warning} className="flex items-start gap-2 text-sm text-amber-700 dark:text-amber-400">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /> {warning}
                  </p>
                ))}

                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="grid gap-1.5 sm:col-span-2">
                    <Label htmlFor="deposit-title">Title</Label>
                    <Input id="deposit-title" value={form.title} onChange={(e) => change({ title: e.target.value })}
                      placeholder="What these data are, in one line" />
                  </div>
                  <div className="grid gap-1.5 sm:col-span-2">
                    <Label htmlFor="deposit-description">Description</Label>
                    <Textarea id="deposit-description" rows={4} value={form.description}
                      onChange={(e) => change({ description: e.target.value })}
                      placeholder="What was measured and how, and what someone reading the data should know" />
                  </div>
                </div>

                <fieldset className="grid gap-2">
                  <legend className="mb-1 text-sm font-medium">Creators, in the order they are cited</legend>
                  {form.creators.map((creator, index) => {
                    const wrong = orcidProblem(creator.orcid ?? '')
                    return (
                      <div key={index} className="grid gap-2 rounded-md border p-2 sm:grid-cols-[1fr_11rem_1fr_auto]">
                        <Input aria-label={`Name of creator ${index + 1}`} value={creator.name} placeholder="Given and family name"
                          onChange={(e) => change({ creators: form.creators.map((c, i) => i === index ? { ...c, name: e.target.value } : c) })} />
                        <Input aria-label={`ORCID iD of creator ${index + 1}`} value={creator.orcid ?? ''} placeholder="ORCID iD"
                          className={`font-mono text-xs ${wrong ? 'border-destructive' : ''}`} title={wrong || undefined}
                          onChange={(e) => change({ creators: form.creators.map((c, i) => i === index ? { ...c, orcid: e.target.value } : c) })} />
                        <Input aria-label={`Affiliation of creator ${index + 1}`} value={creator.affiliation ?? ''} placeholder="Affiliation"
                          onChange={(e) => change({ creators: form.creators.map((c, i) => i === index ? { ...c, affiliation: e.target.value } : c) })} />
                        <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${creator.name || 'this creator'}`}
                          onClick={() => change({ creators: form.creators.filter((_, i) => i !== index) })}>
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    )
                  })}
                  <div>
                    <Button type="button" variant="outline" size="sm" onClick={() => change({ creators: [...form.creators, { name: '' }] })}>
                      <Plus className="mr-1.5 h-4 w-4" /> Add a creator
                    </Button>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    The repository asks for family and given name apart: “Maria Rossi” is split at the last
                    space. Write “Rossi Bianchi, Maria” where that would be wrong.
                  </p>
                </fieldset>

                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-license">Licence</Label>
                    <Select value={licenseChoice} onValueChange={(value) => {
                      setLicenseChoice(value)
                      change({ license: value === NONE || value === OTHER ? '' : value })
                    }}>
                      <SelectTrigger id="deposit-license"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NONE}>Not chosen</SelectItem>
                        {prefill.licenses.map((l) => <SelectItem key={l.id} value={l.id}>{l.id}</SelectItem>)}
                        <SelectItem value={OTHER}>Another licence…</SelectItem>
                      </SelectContent>
                    </Select>
                    <p className="text-xs text-muted-foreground">
                      {prefill.licenses.find((l) => l.id === licenseChoice)?.summary
                        ?? (licenseChoice === NONE ? 'Without a licence nobody else may reuse the data.' : 'Its web address, or a sentence.')}
                    </p>
                    {licenseChoice === OTHER && (
                      <Input aria-label="The licence" value={form.license} onChange={(e) => change({ license: e.target.value })}
                        placeholder="https://… or a sentence" />
                    )}
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-keywords">Keywords</Label>
                    <Input id="deposit-keywords" value={form.keywords.join(', ')}
                      onChange={(e) => change({ keywords: e.target.value.split(',').map((k) => k.trimStart()) })}
                      placeholder="nuclear astrophysics, CNO cycle" />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-date">Publication date</Label>
                    <Input id="deposit-date" type="date" value={form.publication_date}
                      onChange={(e) => change({ publication_date: e.target.value })} />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-version">Version (optional)</Label>
                    <Input id="deposit-version" value={form.version} onChange={(e) => change({ version: e.target.value })}
                      placeholder="1.0" />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-from">Data taken from</Label>
                    <Input id="deposit-from" type="date" value={form.collected_from}
                      onChange={(e) => change({ collected_from: e.target.value })} />
                  </div>
                  <div className="grid gap-1.5">
                    <Label htmlFor="deposit-to">to</Label>
                    <Input id="deposit-to" type="date" value={form.collected_to}
                      onChange={(e) => change({ collected_to: e.target.value })} />
                  </div>
                </div>

                <fieldset className="grid gap-2">
                  <legend className="mb-1 text-sm font-medium">Related works (optional)</legend>
                  {form.related.map((item, index) => (
                    <div key={index} className="grid gap-2 sm:grid-cols-[12rem_1fr_auto]">
                      <Select value={item.relation}
                        onValueChange={(relation) => change({ related: form.related.map((r, i) => i === index ? { ...r, relation } : r) })}>
                        <SelectTrigger aria-label={`How work ${index + 1} relates`}><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {Object.entries(prefill.relations).map(([id, label]) => <SelectItem key={id} value={id}>This {label}</SelectItem>)}
                        </SelectContent>
                      </Select>
                      <Input aria-label={`DOI or address of work ${index + 1}`} value={item.identifier} className="font-mono text-xs"
                        placeholder="10.1103/PhysRevC… or https://…"
                        onChange={(e) => change({ related: form.related.map((r, i) => i === index ? { ...r, identifier: e.target.value } : r) })} />
                      <Button type="button" variant="ghost" size="icon" aria-label="Remove this related work"
                        onClick={() => change({ related: form.related.filter((_, i) => i !== index) })}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  ))}
                  <div>
                    <Button type="button" variant="outline" size="sm"
                      onClick={() => change({ related: [...form.related, { identifier: '', relation: 'issupplementto' }] })}>
                      <Plus className="mr-1.5 h-4 w-4" /> Add a paper, a proposal or another dataset
                    </Button>
                  </div>
                </fieldset>

                {form.funding.length > 0 && (
                  <p className="text-xs text-muted-foreground">Funding, added to the description: {form.funding.join('; ')}</p>
                )}
                {problems.length > 0 && (
                  <ul role="alert" className="list-disc space-y-0.5 pl-5 text-sm text-destructive">
                    {problems.map((problem) => <li key={problem}>{problem}</li>)}
                  </ul>
                )}
              </>
            )}

            <DialogFooter className="gap-2 sm:justify-between">
              {onBack
                ? <Button type="button" variant="ghost" onClick={onBack}><ArrowLeft className="mr-1.5 h-4 w-4" /> What goes in</Button>
                : <span />}
              <div className="flex gap-2">
                <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
                <Button type="button" onClick={create} disabled={busy || !form || problems.length > 0 || noToken || !!failed}>
                  {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Upload className="mr-1.5 h-4 w-4" />}
                  Create draft
                </Button>
              </div>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
