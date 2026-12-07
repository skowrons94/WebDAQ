'use client'

import { useCallback, useEffect, useState } from 'react'
import { getSlowDevices, type SlowDevice } from '@/lib/api'

/** The devices and their readings, read every `everyMs` while the page is visible. */
export function useSlowDevices(everyMs = 2000) {
  const [devices, setDevices] = useState<SlowDevice[] | null>(null)
  const [failed, setFailed] = useState<string | null>(null)

  const load = useCallback(() => getSlowDevices()
    .then((d) => { setDevices(Array.isArray(d) ? d : []); setFailed(null) })
    .catch((e) => setFailed(e?.response?.data?.message ?? (e?.response ? 'The server refused.' : 'No answer from the server.'))), [])

  useEffect(() => {
    let id: ReturnType<typeof setInterval> | undefined
    const start = () => { if (!id) { void load(); id = setInterval(load, everyMs) } }
    const stop = () => { if (id) { clearInterval(id); id = undefined } }
    const onVisibility = () => (document.visibilityState === 'visible' ? start() : stop())
    onVisibility()
    document.addEventListener('visibilitychange', onVisibility)
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [load, everyMs])

  return { devices, failed, reload: load }
}
