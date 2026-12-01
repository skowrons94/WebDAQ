'use client'

import { useEffect, useState } from 'react'

import { useServerLink } from '@/store/server-link-store'

// Also the demo-mode banner: dismissed per browser and per experiment, like the reminders.
export function useNotificationReminderDismissal(place: 'overview' | 'notification-center' | 'demo-banner') {
  const directory = useServerLink((state) => state.directory)
  const storageKey = directory ? `${place}-notification-reminder-dismissed:${directory}` : null
  const [dismissedKey, setDismissedKey] = useState<string | null>(null)

  useEffect(() => {
    if (!storageKey) return
    try {
      setDismissedKey(window.localStorage.getItem(storageKey) === '1' ? storageKey : null)
    } catch { /* storage is optional */ }
  }, [storageKey])

  const dismiss = () => {
    if (!storageKey) return
    setDismissedKey(storageKey)
    try {
      window.localStorage.setItem(storageKey, '1')
    } catch { /* dismissal still applies while mounted */ }
  }

  return { canDismiss: storageKey !== null, dismissed: storageKey !== null && dismissedKey === storageKey, dismiss }
}
