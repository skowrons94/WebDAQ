import { useQuery } from '@tanstack/react-query'
import { getMe, type Role } from '@/lib/api'
import useAuthStore from '@/store/auth-store'

/**
 * The signed-in account: its name and what it may do.
 *
 * Asked from the server rather than read out of the token, so a role an
 * administrator has just changed shows without logging in again. `role` is
 * undefined until the answer is in: hide what depends on it until then.
 *
 * `role` is the role in THIS experiment, which an experiment kept to its
 * members sets per person (Settings → Access); it is what every question
 * about the experiment asks. What belongs to the installation — the accounts,
 * its name and modules, the backups — asks `isInstallationAdmin` instead:
 * an administrator of one experiment is not one of the installation.
 */
export function useAccount() {
  const token = useAuthStore((s) => s.token)
  const { data } = useQuery({
    queryKey: ['me', token],
    queryFn: getMe,
    enabled: !!token,
    staleTime: 60_000,
  })
  const role: Role | undefined = data?.role ?? undefined
  return {
    id: data?.id,
    username: data?.username,
    role,
    /** The account's own role, the same in every experiment. */
    installationRole: data?.installation_role,
    /** Manages the accounts, the installation's settings and the backups. */
    isInstallationAdmin: data?.installation_role === 'admin',
    /** May change who can open this experiment: its administrators, and the installation's. */
    isExperimentAdmin: role === 'admin',
    /** The same as isExperimentAdmin, under the name it had before the two were told apart. */
    isAdmin: role === 'admin',
    /** May change things (start a run, edit settings): everyone but a viewer. */
    canOperate: role === 'operator' || role === 'admin',
    /** false: the account is good, but this experiment is not open to it. undefined until known. */
    member: data?.member,
    experiment: data?.experiment,
    /** Not a member: whom to ask (the experiment's administrators; may be empty). */
    ask: data?.ask,
  }
}
