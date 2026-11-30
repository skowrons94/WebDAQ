import { useQuery } from '@tanstack/react-query'
import { getCurrentModuleType } from '@/lib/api'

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
