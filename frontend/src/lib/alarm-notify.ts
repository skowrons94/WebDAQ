// Ringing for a critical alarm in the open page: a browser notification
// and a short sound. Both are off until the person switches them on (on the
// Alerts page), and the browser is asked for its permission only then — never
// by a page that was merely opened.
//
// The choice is this browser's own (localStorage), not the account's: the
// control-room computer rings, the laptop at home does not have to.

const NOTIFY_KEY = 'webdaq.alarms.notify'
const SOUND_KEY = 'webdaq.alarms.sound'
const KNOWN_KEY = 'webdaq.alarms.announced'

function read(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

function write(key: string, on: boolean) {
  try {
    if (on) window.localStorage.setItem(key, '1')
    else window.localStorage.removeItem(key)
  } catch {
    // Private mode: the choice lasts for this page only, which is acceptable.
  }
}

export type NotifySupport = 'granted' | 'denied' | 'default' | 'unsupported'

export function notifySupport(): NotifySupport {
  if (typeof window === 'undefined' || !('Notification' in window)) return 'unsupported'
  return Notification.permission as NotifySupport
}

export const notifyWanted = () => typeof window !== 'undefined' && read(NOTIFY_KEY)
export const soundWanted = () => typeof window !== 'undefined' && read(SOUND_KEY)
export const setSoundWanted = (on: boolean) => write(SOUND_KEY, on)

/**
 * Switch browser notifications on or off. Switching on asks the browser for
 * its permission; the answer is what is returned.
 */
export async function setNotifyWanted(on: boolean): Promise<NotifySupport> {
  if (!on) {
    write(NOTIFY_KEY, false)
    return notifySupport()
  }
  let support = notifySupport()
  if (support === 'default') {
    try {
      support = (await Notification.requestPermission()) as NotifySupport
    } catch {
      support = 'denied'
    }
  }
  write(NOTIFY_KEY, support === 'granted')
  return support
}

/** The alarms already rung for, kept for the tab so a reload does not ring again. */
export function announcedIds(): Set<string> {
  try {
    const stored = JSON.parse(window.sessionStorage.getItem(KNOWN_KEY) ?? '[]')
    return new Set(Array.isArray(stored) ? stored.filter((id) => typeof id === 'string') : [])
  } catch {
    return new Set()
  }
}

export function rememberAnnounced(ids: Iterable<string>) {
  try {
    window.sessionStorage.setItem(KNOWN_KEY, JSON.stringify(Array.from(ids).slice(-200)))
  } catch {
    // Nothing to do: the worst case is a second ring after a reload.
  }
}

export function showNotification(title: string, body: string, tag: string) {
  if (notifySupport() !== 'granted') return
  try {
    const notification = new Notification(title, { body, tag })
    notification.onclick = () => {
      window.focus()
      notification.close()
    }
  } catch {
    // Some browsers only allow notifications from a service worker; the
    // sound and the header still say it.
  }
}

/** Three short tones. Silent where the browser will not play without a click. */
export function playAlarmSound() {
  try {
    const AudioContextClass = window.AudioContext
      ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioContextClass) return
    const context = new AudioContextClass()
    const start = context.currentTime
    for (let i = 0; i < 3; i++) {
      const oscillator = context.createOscillator()
      const gain = context.createGain()
      oscillator.type = 'sine'
      oscillator.frequency.value = 880
      gain.gain.setValueAtTime(0.0001, start + i * 0.35)
      gain.gain.exponentialRampToValueAtTime(0.25, start + i * 0.35 + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, start + i * 0.35 + 0.25)
      oscillator.connect(gain).connect(context.destination)
      oscillator.start(start + i * 0.35)
      oscillator.stop(start + i * 0.35 + 0.27)
    }
    window.setTimeout(() => { void context.close().catch(() => undefined) }, 1500)
  } catch {
    // No sound is not worth an error.
  }
}
