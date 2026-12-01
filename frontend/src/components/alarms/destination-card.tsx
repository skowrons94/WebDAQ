'use client'

import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { StatusBadge } from '@/components/ui/status-badge'

/**
 * One way of sending alarms (Telegram, Zulip, e-mail, webhooks) in Settings →
 * Notifications. Not set up, it is one row — its name, its state and "Set
 * up" — and its fields open only when asked for: four empty forms in a row
 * buried the one that was in use.
 */
export function DestinationCard({ title, configured, enabled, canEdit, children }: {
  title: string
  configured: boolean
  enabled: boolean
  canEdit: boolean
  children: React.ReactNode
}) {
  const [open, setOpen] = useState(false)
  const badge = !configured
    ? <StatusBadge state="off" label="Not set up" />
    : enabled ? <StatusBadge state="ready" label="On" /> : <StatusBadge state="off" label="Off" />

  if (!configured && !open) {
    return (
      <Card>
        <CardContent className="flex flex-wrap items-center gap-3 p-4 sm:px-6">
          <h3 className="min-w-0 flex-1 font-semibold">{title}</h3>
          {badge}
          {canEdit && <Button variant="outline" size="sm" onClick={() => setOpen(true)}>Set up</Button>}
        </CardContent>
      </Card>
    )
  }
  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex flex-wrap items-center gap-3">
          <CardTitle className="min-w-0 flex-1 text-base">{title}</CardTitle>
          {badge}
          {!configured && (
            <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>Close</Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">{children}</CardContent>
    </Card>
  )
}
