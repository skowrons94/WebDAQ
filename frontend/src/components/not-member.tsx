'use client'

import { useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import { Lock } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { MyAccountSettings } from '@/components/account-settings'
import { useAccount } from '@/hooks/use-account'
import { NOT_MEMBER_EVENT } from '@/lib/api'
import useAuthStore from '@/store/auth-store'

/** "ana", "ana or ben", "ana, ben or cleo" — or "an administrator" where the list names none. */
export function whomToAsk(names: string[] | undefined): string {
  if (!names || names.length === 0) return 'an administrator'
  if (names.length === 1) return names[0]
  return `${names.slice(0, -1).join(', ')} or ${names[names.length - 1]}`
}

/**
 * Shows the pages to an account that may open this experiment, and one plain
 * screen to an account that may not.
 *
 * Accounts belong to the installation, so someone from another group can log
 * in while an experiment that is kept to its members is running. Every request
 * of theirs is refused (403, code not_member); without this they would see
 * pages that load nothing and say nothing.
 *
 * The pages are shown until the server has said "not a member": waiting for
 * the answer first would hold back every page, for everybody, on every load.
 */
export function NotMemberGate({ children }: { children: React.ReactNode }) {
  const account = useAccount()
  const queryClient = useQueryClient()

  // A request was refused as "not a member" (lib/api.ts): the list may have
  // changed since /me was last asked. Ask again now rather than in a minute.
  useEffect(() => {
    let last = 0
    const onRefused = () => {
      const now = Date.now()
      if (now - last < 2000) return     // a page's worth of requests fails at once
      last = now
      queryClient.invalidateQueries({ queryKey: ['me'] })
    }
    window.addEventListener(NOT_MEMBER_EVENT, onRefused)
    return () => window.removeEventListener(NOT_MEMBER_EVENT, onRefused)
  }, [queryClient])

  if (account.member !== false) return <>{children}</>
  return <NotMemberScreen />
}

function NotMemberScreen() {
  const account = useAccount()
  const queryClient = useQueryClient()
  const clearToken = useAuthStore((s) => s.clearToken)
  const router = useRouter()
  const [showAccount, setShowAccount] = useState(false)
  const name = account.experiment?.title || account.experiment?.directory

  const logOut = () => {
    clearToken()
    router.push('/')
  }

  return (
    <main className="mx-auto grid min-h-screen w-full max-w-2xl content-center gap-6 px-4 py-10">
      <div className="grid gap-3">
        <Lock className="h-8 w-8 text-muted-foreground" aria-hidden="true" />
        <h1 className="text-xl font-semibold">This experiment is open to its members only</h1>
        <p role="alert" className="text-sm">
          You have an account on this installation{account.username ? <> (<span className="font-medium">{account.username}</span>)</> : null},
          but not access to the experiment{name ? <> <span className="font-medium">{name}</span></> : null}.
          Ask {whomToAsk(account.ask)}.
        </p>
        <p className="text-sm text-muted-foreground">
          Nothing is wrong with your account or your password. Once you are on the
          experiment&apos;s list, this page opens without logging in again.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => queryClient.invalidateQueries({ queryKey: ['me'] })}>Try again</Button>
        <Button variant="outline" onClick={() => setShowAccount((shown) => !shown)} aria-expanded={showAccount}>
          My account
        </Button>
        <Button variant="outline" onClick={logOut}>Log out</Button>
      </div>
      {showAccount && <MyAccountSettings />}
    </main>
  )
}
