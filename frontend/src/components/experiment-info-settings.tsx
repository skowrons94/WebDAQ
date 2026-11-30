'use client'

import { useEffect, useState } from 'react'
import { AlertTriangle, ArrowDown, ArrowUp, Copy, Loader2, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Card, CardContent } from '@/components/ui/card'
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { useAccount } from '@/hooks/use-account'
import {
  getExperimentInfo, setExperimentInfo,
  type ExperimentCreator, type ExperimentDescription, type ExperimentInfo, type LicenseOption,
} from '@/lib/api'

// The licence select's two entries that are not a licence by name.
const NONE = '__none__'
const OTHER = '__other__'

/** The description as it is edited: lists as typed, one entry per line or comma. */
interface Draft {
  title: string
  description: string
  keywords: string
  creators: Required<ExperimentCreator>[]
  licenseChoice: string
  licenseText: string
  funding: string
  doi: string
  facility: string
}

const toDraft = (info: ExperimentInfo): Draft => {
  const offered = info.licenses.some((l) => l.id === info.license)
  return {
    title: info.title,
    description: info.description,
    keywords: info.keywords.join(', '),
    creators: info.creators.map((c) => ({
      name: c.name, orcid: c.orcid ?? '', affiliation: c.affiliation ?? '', ror: c.ror ?? '',
    })),
    licenseChoice: !info.license ? NONE : offered ? info.license : OTHER,
    licenseText: offered ? '' : info.license,
    funding: info.funding.join('\n'),
    doi: info.doi,
    facility: info.facility,
  }
}

const toDescription = (draft: Draft): ExperimentDescription => ({
  title: draft.title,
  description: draft.description,
  keywords: draft.keywords.split(/[,\n]/).map((k) => k.trim()).filter(Boolean),
  // A row left empty is a row not filled in, not a creator without a name.
  creators: draft.creators
    .filter((c) => c.name.trim() || c.orcid.trim() || c.affiliation.trim() || c.ror.trim())
    .map((c) => ({
      name: c.name, orcid: c.orcid.trim() || undefined,
      affiliation: c.affiliation.trim() || undefined, ror: c.ror.trim() || undefined,
    })),
  license: draft.licenseChoice === NONE ? '' : draft.licenseChoice === OTHER ? draft.licenseText : draft.licenseChoice,
  funding: draft.funding.split('\n').map((f) => f.trim()).filter(Boolean),
  doi: draft.doi,
  facility: draft.facility,
})

/**
 * Settings → Experiment description: what the experiment says about itself,
 * for whoever receives its data — who took them, under what licence they may
 * be reused, what paid for them — and the identifier its runs refer to.
 *
 * It belongs to the working directory, and is written into every run
 * directory (metadata.json and ro-crate-metadata.json) from the next change
 * of a run's record on.
 */
export function ExperimentInfoSettings() {
  const { toast } = useToast()
  const { canOperate } = useAccount()

  const [info, setInfo] = useState<ExperimentInfo | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)

  useEffect(() => {
    getExperimentInfo()
      .then((data) => { setInfo(data); setDraft(toDraft(data)) })
      .catch(() => setFailed('The experiment description could not be loaded.'))
  }, [])

  if (failed) {
    return <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{failed}</p>
  }
  if (info === null || draft === null) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Loading the experiment description…
      </p>
    )
  }

  const change = (patch: Partial<Draft>) => {
    setDirty(true)
    setDraft((d) => ({ ...d!, ...patch }))
  }

  const changeCreator = (index: number, patch: Partial<ExperimentCreator>) =>
    change({ creators: draft.creators.map((c, i) => (i === index ? { ...c, ...patch } : c)) })

  const moveCreator = (index: number, by: number) => {
    const next = [...draft.creators]
    const [row] = next.splice(index, 1)
    next.splice(index + by, 0, row)
    change({ creators: next })
  }

  const copy = async () => {
    const text = info.identifier_uri ?? ''
    try {
      await navigator.clipboard.writeText(text)
      toast({ title: 'Identifier copied', description: text })
    } catch {
      toast({ title: 'Could not copy', description: 'Select the identifier and copy it by hand.', variant: 'destructive' })
    }
  }

  async function handleSave() {
    if (!draft) return
    try {
      setSaving(true)
      const saved = await setExperimentInfo(toDescription(draft))
      setInfo(saved)
      setDraft(toDraft(saved))
      setDirty(false)
      toast({ title: 'Experiment description saved', description: 'It is written into a run directory the next time that run is started, stopped or edited.' })
    } catch (error) {
      const message = (error as { response?: { data?: { message?: string } } })?.response?.data?.message
      toast({ title: 'Not saved', description: message || 'The server did not accept the description.', variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  const chosen: LicenseOption | undefined = info.licenses.find((l) => l.id === draft.licenseChoice)

  return (
    <>
      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Identifier</h3>
            <p className="text-sm text-muted-foreground">
              What this experiment is called outside this directory. It was made once and never
              changes; every run says it belongs to it.
            </p>
          </div>
          {info.identifier_uri ? (
            <div className="flex items-start gap-2 rounded-md border bg-muted/40 px-2 py-1.5">
              <code className="min-w-0 flex-1 break-all text-sm" aria-label="Experiment identifier">{info.identifier_uri}</code>
              <Button variant="ghost" size="icon" className="-my-0.5 h-7 w-7 shrink-0" onClick={copy}
                aria-label="Copy the experiment identifier" title="Copy">
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </div>
          ) : (
            <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">
              No identifier could be made: the server cannot write to <code>conf/experiment.json</code> in
              the working directory.
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <h3 className="text-sm font-semibold">Description</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="experiment-title">Title</Label>
              <Input id="experiment-title" value={draft.title} disabled={!canOperate}
                onChange={(e) => change({ title: e.target.value })}
                placeholder="What is measured, in one line" />
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="experiment-description">Description</Label>
              <Textarea id="experiment-description" value={draft.description} disabled={!canOperate} rows={4}
                onChange={(e) => change({ description: e.target.value })}
                placeholder="What the experiment is for, and what someone reading the data should know" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="experiment-keywords">Keywords</Label>
              <Input id="experiment-keywords" value={draft.keywords} disabled={!canOperate}
                onChange={(e) => change({ keywords: e.target.value })}
                placeholder="nuclear astrophysics, CNO cycle" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="experiment-facility">Facility or institution</Label>
              <Input id="experiment-facility" value={draft.facility} disabled={!canOperate}
                onChange={(e) => change({ facility: e.target.value })}
                placeholder="Where the experiment is carried out" />
            </div>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <div>
            <h3 className="text-sm font-semibold">Creators</h3>
            <p className="text-sm text-muted-foreground">
              The people to be named when the data are cited, in the order they are to be named.
              An ORCID iD says which person of that name is meant.
            </p>
          </div>
          {draft.creators.length === 0 && (
            <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">
              Nobody is named as a creator of these data yet.
            </p>
          )}
          <ul className="space-y-3">
            {draft.creators.map((creator, index) => {
              const id = `creator-${index}`
              return (
                <li key={index} className="rounded-md border p-3">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-name`}>Name</Label>
                      <Input id={`${id}-name`} value={creator.name} disabled={!canOperate}
                        onChange={(e) => changeCreator(index, { name: e.target.value })} placeholder="Given and family name" />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-orcid`}>ORCID iD (optional)</Label>
                      <Input id={`${id}-orcid`} value={creator.orcid} disabled={!canOperate} className="font-mono"
                        onChange={(e) => changeCreator(index, { orcid: e.target.value })} placeholder="0000-0002-1825-0097" />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-affiliation`}>Affiliation (optional)</Label>
                      <Input id={`${id}-affiliation`} value={creator.affiliation} disabled={!canOperate}
                        onChange={(e) => changeCreator(index, { affiliation: e.target.value })} placeholder="University or institute" />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor={`${id}-ror`}>ROR id of the affiliation (optional)</Label>
                      <Input id={`${id}-ror`} value={creator.ror} disabled={!canOperate} className="font-mono"
                        onChange={(e) => changeCreator(index, { ror: e.target.value })} placeholder="https://ror.org/…" />
                    </div>
                  </div>
                  {canOperate && (
                    <div className="mt-3 flex justify-end gap-1">
                      <Button variant="ghost" size="sm" className="h-9" disabled={index === 0}
                        onClick={() => moveCreator(index, -1)} aria-label={`Move ${creator.name || 'this creator'} up`}>
                        <ArrowUp className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" className="h-9" disabled={index === draft.creators.length - 1}
                        onClick={() => moveCreator(index, 1)} aria-label={`Move ${creator.name || 'this creator'} down`}>
                        <ArrowDown className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" className="h-9 text-destructive"
                        onClick={() => change({ creators: draft.creators.filter((_, i) => i !== index) })}
                        aria-label={`Remove ${creator.name || 'this creator'}`}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
          {canOperate && (
            <Button variant="outline"
              onClick={() => change({ creators: [...draft.creators, { name: '', orcid: '', affiliation: '', ror: '' }] })}>
              <Plus className="mr-1.5 h-4 w-4" />
              Add a creator
            </Button>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="space-y-4 pt-6">
          <h3 className="text-sm font-semibold">Licence, funding and DOI</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="experiment-license">Licence</Label>
              <Select value={draft.licenseChoice} disabled={!canOperate}
                onValueChange={(value) => change({ licenseChoice: value })}>
                <SelectTrigger id="experiment-license"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value={NONE}>Not chosen</SelectItem>
                  {info.licenses.map((l) => <SelectItem key={l.id} value={l.id}>{l.id}</SelectItem>)}
                  <SelectItem value={OTHER}>Another licence…</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {draft.licenseChoice === OTHER && (
              <div className="space-y-1.5">
                <Label htmlFor="experiment-license-text">Its web address, or its terms in a sentence</Label>
                <Input id="experiment-license-text" value={draft.licenseText} disabled={!canOperate}
                  onChange={(e) => change({ licenseText: e.target.value })} placeholder="https://…" />
              </div>
            )}
            <div className="sm:col-span-2">
              {draft.licenseChoice === NONE ? (
                <p role="status" className="flex items-start gap-2 rounded-md border border-amber-500/50 bg-amber-500/10 p-3 text-sm">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" aria-hidden="true" />
                  <span>
                    No licence is chosen: nobody but the creators may reuse these data, wherever they
                    are deposited. Choose one before the data are shared.
                  </span>
                </p>
              ) : chosen ? (
                <p className="text-sm text-muted-foreground">
                  {chosen.name}. {chosen.summary}{' '}
                  <a href={chosen.url} target="_blank" rel="noreferrer" className="underline underline-offset-2">Its text</a>
                </p>
              ) : null}
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="experiment-funding">Funding</Label>
              <Textarea id="experiment-funding" value={draft.funding} disabled={!canOperate} rows={2}
                onChange={(e) => change({ funding: e.target.value })}
                placeholder="One line per grant: the funder, the programme and the grant number" />
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="experiment-doi">DOI of the experiment (optional)</Label>
              <Input id="experiment-doi" value={draft.doi} disabled={!canOperate} className="font-mono"
                onChange={(e) => change({ doi: e.target.value })} placeholder="10.5281/zenodo.1234567"
                aria-describedby="experiment-doi-hint" />
              <p id="experiment-doi-hint" className="text-xs text-muted-foreground">
                Given by the repository the data were deposited in (Zenodo, for instance). WebDAQ
                records it; it does not make DOIs or publish anything. A single run&apos;s DOI is
                entered on that run&apos;s page.
              </p>
            </div>
          </div>

          {canOperate && (
            <div className="flex flex-wrap items-center gap-3">
              <Button onClick={handleSave} disabled={saving || !dirty}>
                {saving ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : null}
                Save
              </Button>
              {dirty && <span className="text-sm text-muted-foreground">Not saved yet.</span>}
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            Written into every run directory, in <code>metadata.json</code> and in{' '}
            <code>ro-crate-metadata.json</code>, which repositories and other tools read. Runs
            already taken get it the next time their record changes.
          </p>
        </CardContent>
      </Card>
    </>
  )
}
