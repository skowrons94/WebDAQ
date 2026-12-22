import {
  Activity, Atom, FlaskConical, Moon, MoonStar, Orbit, Radiation, Satellite, Sparkles, Star, Sun, Telescope,
  Waves, Zap, type LucideIcon,
} from 'lucide-react'

/**
 * The marks that can stand next to the installation's name (Settings →
 * Installation), by the key the server keeps (server/app/services/site.py
 * SYMBOLS; a test there checks every key is here). An uploaded logo replaces it.
 */
export const SITE_SYMBOLS: Record<string, { icon: LucideIcon; label: string }> = {
  'activity': { icon: Activity, label: 'Signal' },
  'moon-star': { icon: MoonStar, label: 'Moon and star' },
  'moon': { icon: Moon, label: 'Moon' },
  'star': { icon: Star, label: 'Star' },
  'sparkles': { icon: Sparkles, label: 'Sparkles' },
  'sun': { icon: Sun, label: 'Sun' },
  'atom': { icon: Atom, label: 'Atom' },
  'orbit': { icon: Orbit, label: 'Orbit' },
  'radiation': { icon: Radiation, label: 'Radiation' },
  'telescope': { icon: Telescope, label: 'Telescope' },
  'satellite': { icon: Satellite, label: 'Satellite' },
  'waves': { icon: Waves, label: 'Waves' },
  'zap': { icon: Zap, label: 'Lightning' },
  'flask': { icon: FlaskConical, label: 'Flask' },
}

export const DEFAULT_SITE_SYMBOL = 'activity'

/** The icon for a key; an unknown one (an older or newer server) is the default. */
export const siteSymbol = (key: string | null | undefined): LucideIcon =>
  (SITE_SYMBOLS[key ?? ''] ?? SITE_SYMBOLS[DEFAULT_SITE_SYMBOL]).icon
