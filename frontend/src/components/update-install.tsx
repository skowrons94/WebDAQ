'use client'

import { useEffect, useRef, useState } from 'react'
import { CalendarClock, Download, Loader2, Undo2, Upload } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import { useToast } from '@/components/ui/use-toast'
import {
  cancelPlannedUpdate, getUpdateStatus, goBackToPreviousVersion, installUpdate, planUpdate, setUpdateSettings,
  uploadUpdate, type UpdateStatus,
} from '@/lib/api'
import {
  jobText, lastChangeText, offer, planProblem, planText, sizeText, tonight, trustText, uploadProblem, whatWillHappen,
} from '@/lib/update-install'

const said = (error: unknown, fallback: string): string =>
  (error as { response?: { data?: { message?: string } } })?.response?.data?.message || fallback

/**
 * Settings → Installation → Updates, the part that installs: which releases
 * count, the notes of the one on offer, Install with what it will do, the
 * same at a chosen time, a release brought as a file, and going back.
 * Nothing here happens without a person pressing a button.
 */
export function UpdateInstall({ status, onStatus }: {
  status: UpdateStatus
  onStatus: (status: UpdateStatus) => void
}) {
  const { toast } = useToast()
  const install = status.install
  const [busy, setBusy] = useState(false)
  const [following, setFollowing] = useState(false)
  const [at, setAt] = useState(() => tonight(new Date()))
  const [pinned, setPinned] = useState(install?.settings.pinned ?? '')
  const [file, setFile] = useState<File | null>(null)
  const [sums, setSums] = useState<File | null>(null)
  const [signature, setSignature] = useState<File | null>(null)
  const keep = useRef(onStatus)
  keep.current = onStatus

  // While something is under way — and across the restart, when the server
  // does not answer for a while — ask again every few seconds.
  const working = install?.job.state === 'working' || !!install?.trial
  useEffect(() => {
    if (!working && !following) return
    let current = true
    const timer = setInterval(() => {
      getUpdateStatus()
        .then((next) => {
          if (!current) return
          keep.current(next)
          const still = next.install?.job.state === 'working' || !!next.install?.trial
          if (!still) setFollowing(false)
        })
        .catch(() => { /* restarting: the next turn asks again */ })
    }, 2500)
    return () => { current = false; clearInterval(timer) }
  }, [working, following])

  if (!install) return null

  const offered = offer(status)
  const job = jobText(install.job)
  const last = lastChangeText(install.last)
  const settings = install.settings

  async function act(action: () => Promise<UpdateStatus>, failed: string, done?: string, follow = false) {
    try {
      setBusy(true)
      onStatus(await action())
      if (follow) setFollowing(true)
      if (done) toast({ title: done })
    } catch (error) {
      toast({ title: failed, description: said(error, 'The server did not accept it.'), variant: 'destructive' })
    } finally {
      setBusy(false)
    }
  }

  const problem = planProblem(at, new Date())
  const fileProblem = file ? uploadProblem(file.name, install.platform) : null
  const canChange = install.kind === 'managed'

  return (
    <div className="space-y-4 border-t pt-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="update-channel">Which releases count</Label>
          <select id="update-channel" disabled={busy || !!settings.pinned}
            className="h-9 w-full rounded-md border border-input bg-background px-2 text-sm"
            value={settings.channel}
            onChange={(e) => act(() => setUpdateSettings({ channel: e.target.value as 'stable' | 'prerelease' }),
              'Not saved', 'Saved. Press "Check now" to look again.')}>
            <option value="stable">Releases only</option>
            <option value="prerelease">Releases and pre-releases (for testing)</option>
          </select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="update-pinned">Stay at one version (optional)</Label>
          <div className="flex gap-2">
            <Input id="update-pinned" placeholder="v6.1.0" value={pinned} disabled={busy}
              onChange={(e) => setPinned(e.target.value)} />
            <Button variant="outline" disabled={busy || (pinned.trim() || null) === settings.pinned}
              onClick={() => act(() => setUpdateSettings({ pinned: pinned.trim() || null }), 'Not saved',
                pinned.trim() ? `Only ${pinned.trim()} is offered from now on.` : 'Every new release is offered again.')}>
              Save
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            With a version written here, only that one is offered: newer releases are not.
          </p>
        </div>
      </div>

      {status.notes && status.latest && (
        <details className="rounded-md border p-3 text-sm">
          <summary className="cursor-pointer font-medium">What is new in {status.latest}</summary>
          <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words font-sans text-sm text-muted-foreground">{status.notes}</pre>
        </details>
      )}

      {last && (
        <p className={`rounded-md border p-3 text-sm ${last.tone === 'warning' ? 'border-amber-500/60 bg-amber-500/10' : 'text-muted-foreground'}`}
          role={last.tone === 'warning' ? 'alert' : undefined} data-last-change={install.last?.result}>
          {last.text}
        </p>
      )}

      {job && (
        <div className={`space-y-2 rounded-md border p-3 text-sm ${job.tone === 'failed' ? 'border-destructive/60' : ''}`}
          aria-live="polite" data-update-job={install.job.state}>
          <p className="flex items-center gap-2">
            {job.tone === 'working' && <Loader2 className="h-4 w-4 shrink-0 animate-spin" />}
            <span>{job.text}</span>
          </p>
          {job.percent !== null && <Progress value={job.percent} aria-label="Download" />}
        </div>
      )}
      {install.trial && !job && (
        <p className="flex items-center gap-2 rounded-md border p-3 text-sm" aria-live="polite">
          <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
          Version {install.trial.to} is starting. If it does not come up, {install.trial.from} is started again.
        </p>
      )}

      {offered.kind === 'commands' && (
        <div className="space-y-2 rounded-md border p-3 text-sm">
          <p>{offered.text}</p>
          <pre className="overflow-auto rounded bg-muted p-2 text-xs">{offered.commands.join('\n')}</pre>
        </div>
      )}
      {offered.kind === 'blocked' && (
        <p className="rounded-md border p-3 text-sm text-muted-foreground">{offered.text}</p>
      )}
      {offered.kind === 'install' && (
        <div className="space-y-3 rounded-md border p-3 text-sm">
          <p className="font-medium">
            Version {offered.version} can be installed from here
            {offered.download && install.target?.size ? ` (${sizeText(install.target.size)} to download)` : ''}.
          </p>
          <p className="text-muted-foreground">{trustText(install, status.repository)}</p>
          <div className="flex flex-wrap items-end gap-2">
            <ConfirmAction
              variant="default"
              title={`Install version ${offered.version}?`}
              description="The DAQ server restarts. It is refused while a run is going."
              confirmLabel={`Install ${offered.version}`}
              onConfirm={() => act(() => installUpdate(offered.version), 'Not installed', undefined, true)}
              trigger={<Button disabled={busy || working}><Download className="mr-1.5 h-4 w-4" />Install {offered.version}</Button>}>
              <ol className="list-decimal space-y-1 pl-5 text-sm">
                {whatWillHappen(offered.version, offered.download, settings.health_minutes, install.previous)
                  .map((step) => <li key={step}>{step}</li>)}
              </ol>
              <p className="text-sm text-muted-foreground">{trustText(install, status.repository)}</p>
            </ConfirmAction>
            <div className="flex flex-wrap items-end gap-2">
              <div className="space-y-1">
                <Label htmlFor="update-at" className="text-xs">or at a chosen time (the DAQ computer&apos;s clock)</Label>
                <Input id="update-at" type="datetime-local" className="w-56" value={at} disabled={busy}
                  onChange={(e) => setAt(e.target.value.slice(0, 16))} />
              </div>
              <Button variant="outline" disabled={busy || working || !!problem}
                onClick={() => act(() => planUpdate(offered.version, at), 'Not planned',
                  `Version ${offered.version} is installed on ${planText(at)}, if no run is going then.`)}>
                <CalendarClock className="mr-1.5 h-4 w-4" />Plan it
              </Button>
            </div>
          </div>
          {problem && <p className="text-xs text-muted-foreground">{problem}</p>}
        </div>
      )}

      {settings.schedule && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-sm" data-update-plan>
          <p>
            Planned: version {settings.schedule.version} is installed on {planText(settings.schedule.at)}
            {settings.schedule.by ? ` (asked by ${settings.schedule.by})` : ''}, if no run is going at that time.
            If one is, it is not installed and this plan ends.
          </p>
          <Button variant="outline" size="sm" disabled={busy}
            onClick={() => act(cancelPlannedUpdate, 'Not cancelled', 'The plan is cancelled.')}>Cancel the plan</Button>
        </div>
      )}
      {!settings.schedule && settings.schedule_result && (
        <p className="rounded-md border p-3 text-sm text-muted-foreground">
          The installation of {settings.schedule_result.version} planned for {planText(settings.schedule_result.at ?? '')}: {settings.schedule_result.message}
        </p>
      )}

      {canChange && install.previous && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-sm">
          <p>Version {install.previous}, in use before the last update, is still on this computer.</p>
          <ConfirmAction
            variant="default"
            title={`Go back to version ${install.previous}?`}
            description={`The DAQ server restarts with ${install.previous}; it is refused while a run is going. ` +
              `Records written since the update stay as they are. If ${install.previous} does not come up, ` +
              `${install.current ?? 'the version that runs now'} is started again by itself.`}
            confirmLabel={`Go back to ${install.previous}`}
            onConfirm={() => act(goBackToPreviousVersion, 'Not changed', undefined, true)}
            trigger={<Button variant="outline" size="sm" disabled={busy || working}><Undo2 className="mr-1.5 h-4 w-4" />Go back to {install.previous}</Button>} />
        </div>
      )}

      {canChange && (
        <details className="rounded-md border p-3 text-sm">
          <summary className="cursor-pointer font-medium">Install from a file (no internet on the DAQ computer)</summary>
          <div className="mt-3 space-y-3">
            <p className="text-muted-foreground">
              On a computer with internet, download two files from the release page: the release for this computer
              (webdaq-&lt;version&gt;-{install.platform}{install.platform.startsWith('windows') ? '.zip' : '.tar.gz'}) and
              SHA256SUMS{install.trust === 'signed' ? ', and SHA256SUMS.sig' : ''}. Bring them here. The file is compared with
              the list before anything is unpacked; installing it is the step after.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor="update-file">The release file</Label>
                <Input id="update-file" type="file" accept=".zip,.gz" disabled={busy}
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
              </div>
              <div className="space-y-1">
                <Label htmlFor="update-sums">SHA256SUMS</Label>
                <Input id="update-sums" type="file" disabled={busy} onChange={(e) => setSums(e.target.files?.[0] ?? null)} />
              </div>
              {install.trust === 'signed' && (
                <div className="space-y-1">
                  <Label htmlFor="update-signature">SHA256SUMS.sig</Label>
                  <Input id="update-signature" type="file" disabled={busy}
                    onChange={(e) => setSignature(e.target.files?.[0] ?? null)} />
                </div>
              )}
            </div>
            {fileProblem && <p className="text-sm text-destructive">{fileProblem}</p>}
            <Button variant="outline" disabled={busy || !file || !sums || !!fileProblem}
              onClick={() => act(async () => {
                const answer = await uploadUpdate(file!, sums!, signature)
                toast({ title: `Version ${answer.uploaded.version} is checked and unpacked`, description: 'It can now be installed above.' })
                return answer
              }, 'Not accepted')}>
              {busy ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Upload className="mr-1.5 h-4 w-4" />}
              Check and unpack
            </Button>
          </div>
        </details>
      )}
    </div>
  )
}
