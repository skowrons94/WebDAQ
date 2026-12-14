import { useQuery } from '@tanstack/react-query'
import { getConnectedCurrent, getCurrentModuleType } from '@/lib/api'

/**
 * How this experiment measures the beam current: 'tetramm', 'rbd9103',
 * 'graphite', or 'none' for a set-up that does not. Undefined until the server
 * has answered — nothing is hidden on a guess.
 */
export function useCurrentModuleType(): string | undefined {
  const { data } = useQuery({
    queryKey: ['current-module-type'],
    queryFn: getCurrentModuleType,
    staleTime: 30_000,
  })
  return data?.module_type
}

// Modules whose meter has answered since this page was opened.
const seenConnected = new Set<string>()

/**
 * The current module is in use: its meter is connected, or has been since the
 * page was opened. The overview shows the beam panel and the picoammeter card
 * only then, rather than empty ones for a meter that is not there. Once it
 * has answered they stay, so a meter that drops out shows as disconnected
 * instead of disappearing.
 */
export function useCurrentInUse(): boolean {
  const moduleType = useCurrentModuleType()
  const measured = moduleType !== undefined && moduleType !== 'none'
  const { data: connected } = useQuery({
    queryKey: ['current-connected', moduleType],
    queryFn: () => getConnectedCurrent().then(Boolean),
    enabled: measured,
    refetchInterval: 3000,
  })
  if (!measured) return false
  if (connected) seenConnected.add(moduleType)
  return seenConnected.has(moduleType)
}
