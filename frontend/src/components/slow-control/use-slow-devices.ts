'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { getSlowDevices, type SlowDevice } from '@/lib/api'

/** The devices and their readings, read every `everyMs` while the page is visible. */
export function useSlowDevices(everyMs = 2000) {
  const [devices, setDevices] = useState<SlowDevice[] | null>(null)
  const [failed, setFailed] = useState<string | null>(null)

  // One read in flight at a time; a reload asked meanwhile (after an action)
  // is a newer read, and an older answer landing after it is dropped.
  const busy = useRef(false)
  const latest = useRef(0)
  const load = useCallback((force = true) => {
    if (busy.current && !force) return Promise.resolve()
    busy.current = true
    const mine = ++latest.current
    return getSlowDevices()
      .then((d) => { if (mine === latest.current) { setDevices(Array.isArray(d) ? d : []); setFailed(null) } })
      .catch((e) => { if (mine === latest.current) setFailed(e?.response?.data?.message ?? (e?.response ? 'The server refused.' : 'No answer from the server.')) })
      .finally(() => { if (mine === latest.current) busy.current = false })
  }, [])

  useEffect(() => {
    let id: ReturnType<typeof setInterval> | undefined
    const start = () => { if (!id) { void load(); id = setInterval(() => { void load(false) }, everyMs) } }
    const stop = () => { if (id) { clearInterval(id); id = undefined } }
    const onVisibility = () => (document.visibilityState === 'visible' ? start() : stop())
    onVisibility()
    document.addEventListener('visibilitychange', onVisibility)
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [load, everyMs])

  return { devices, failed, reload: () => load(true) }
}
