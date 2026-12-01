'use client'

import { useEffect, useState } from 'react'
import { ExternalLink, Loader2, RefreshCw } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Label } from '@/components/ui/label'
import { Card, CardContent } from '@/components/ui/card'
import { checkForUpdates, getUpdateStatus, type UpdateStatus } from '@/lib/api'
import { UpdateInstall } from '@/components/update-install'
import { checkedAtText, releaseNotesLink, updateSummary } from '@/lib/update-status'

/**
 * Settings → Installation → Updates (administrators): the version that runs,
 * the latest release, and the switch for the daily check. Asking downloads
 * and installs nothing; installing is the part below (UpdateInstall), and
 * only ever when someone presses the button.
 */
export function UpdateCheckSettings({ enabled, repository, busy, onEnabled, children }: {
  enabled: boolean
  repository: string
  busy: boolean
  onEnabled: (on: boolean) => void
  /** Other maintenance shown above the update check (the setup guide). */
  children?: React.ReactNode
}) {
  const [status, setStatus] = useState<UpdateStatus | null>(null)
  const [checking, setChecking] = useState(false)
  const [failed, setFailed] = useState(false)

  // Again when the switch changes: the server's answer says what it now does.
  useEffect(() => {
    let current = true
    getUpdateStatus()
      .then((data) => { if (current) { setStatus(data); setFailed(false) } })
      .catch(() => { if (current) setFailed(true) })
    return () => { current = false }
  }, [enabled])

  async function checkNow() {
    try {
      setChecking(true)
      setStatus(await checkForUpdates())
      setFailed(false)
    } catch {
      setFailed(true)
    } finally {
      setChecking(false)
    }
  }

  const summary = status ? updateSummary(status) : null
  const notes = status ? releaseNotesLink(status) : null
  const checkedAt = status ? checkedAtText(status.checked_at) : ''

  return (
    <Card>
      <CardContent className="space-y-3 pt-6">
        {/* What the daily check sends, and to whom, is said in the manual
            (Administration, Updates) and in the tooltip of the check box. */}
        <h3 className="text-sm font-semibold">Maintenance</h3>
        {children}
        <div className="flex items-start gap-3">
          <Checkbox id="update-check" className="mt-0.5" disabled={busy} checked={enabled}
            onCheckedChange={(checked) => onEnabled(checked === true)} />
          <Label htmlFor="update-check" className="font-normal"
            title={`Once a day the server asks api.github.com for the latest release of ${repository}`}>
            Check for new versions
          </Label>
        </div>
        <div className="rounded-md border bg-muted/30 p-3 text-sm" aria-live="polite">
          {failed && !status ? (
            <p className="text-muted-foreground">The server did not say which version it runs.</p>
          ) : !status || !summary ? (
            <p className="flex items-center gap-2 text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Asking the server…
            </p>
          ) : (
            <>
              <p>Running version: <span className="break-all font-mono">{status.running}</span></p>
              <p className={summary.tone === 'newer' ? 'font-medium' : summary.tone === 'muted' ? 'text-muted-foreground' : undefined}>
                {summary.text}{' '}
                {notes && (
                  <a href={notes} target="_blank" rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 underline underline-offset-2">
                    Release notes <ExternalLink className="h-3.5 w-3.5" />
                  </a>
                )}
              </p>
              {checkedAt && <p className="text-xs text-muted-foreground">Last asked {checkedAt}.</p>}
            </>
          )}
        </div>
        <Button variant="outline" disabled={busy || checking || !enabled} onClick={checkNow}>
          {checking ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1.5 h-4 w-4" />}
          Check now
        </Button>
        {status && <UpdateInstall status={status} onStatus={setStatus} />}
      </CardContent>
    </Card>
  )
}
