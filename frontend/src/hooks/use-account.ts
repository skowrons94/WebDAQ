import { useQuery } from '@tanstack/react-query'
import { getMe, type Role } from '@/lib/api'
import useAuthStore from '@/store/auth-store'

/**
 * The signed-in account: its name and what it may do.
 *
 * Asked from the server rather than read out of the token, so a role an
 * administrator has just changed shows without logging in again. `role` is
 * undefined until the answer is in: hide what depends on it until then.
 */
export function useAccount() {
  const token = useAuthStore((s) => s.token)
  const { data } = useQuery({
    queryKey: ['me', token],
    queryFn: getMe,
    enabled: !!token,
    staleTime: 60_000,
  })
  const role: Role | undefined = data?.role
  return {
    id: data?.id,
    username: data?.username,
    role,
    isAdmin: role === 'admin',
    /** May change things (start a run, edit settings): everyone but a viewer. */
    canOperate: role === 'operator' || role === 'admin',
  }
}
