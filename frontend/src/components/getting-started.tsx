'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { Cpu } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { useAccount } from '@/hooks/use-account'
import { useDemo } from '@/store/demo-store'
import { getBoardConfiguration, getSetupGuide, type GuideStatus } from '@/lib/api'
import { opensByItself } from '@/lib/setup-guide'
import { GUIDE_OPENED_KEY } from '@/components/setup-guide/setup-guide'

/**
 * On the dashboard of an experiment with no board: what to do first, instead
 * of run controls that cannot start anything. Also where an administrator of
 * a new installation is sent on to the setup guide, once per browser tab,
 * for as long as the guide is unfinished; nobody else is ever asked about it.
 */
export function GettingStarted() {
  const router = useRouter()
  const account = useAccount()
  const demo = useDemo()
  const [boards, setBoards] = useState<number | null>(null)
  const [guide, setGuide] = useState<GuideStatus | null>(null)

  useEffect(() => {
    let active = true
    getBoardConfiguration()
      .then((response) => { if (active) setBoards(Array.isArray(response.data) ? response.data.length : 0) })
      .catch(() => { /* the run controls say that the server does not answer */ })
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (account.isInstallationAdmin !== true) return
    let active = true
    getSetupGuide()
      .then((g) => {
        if (!active) return
        setGuide(g.status)
        let opened = false
        try { opened = sessionStorage.getItem(GUIDE_OPENED_KEY) === '1' } catch { /* private mode */ }
        if (opensByItself(g.status, true) && !opened) router.replace('/setup')
      })
      .catch(() => { /* a convenience: the dashboard works without it */ })
    return () => { active = false }
  }, [account.isInstallationAdmin, router])

  if (boards !== 0) return null

  const offerGuide = account.isInstallationAdmin && guide !== null && guide !== 'done'

  return (
    <EmptyState
      className="mb-4"
      icon={Cpu}
      title="No board yet"
      action={account.canOperate ? (
        <>
          {offerGuide && <Button asChild><Link href="/setup">Open the setup guide</Link></Button>}
          <Button asChild variant={offerGuide ? 'outline' : 'default'}><Link href="/board">Add a board</Link></Button>
        </>
      ) : undefined}
    >
      {demo.enabled
        ? 'This experiment is in demo mode. Add a simulated board on the Boards page, then start a run here.'
        : 'A run needs at least one digitizer. Add the boards that are connected to this computer; without hardware, the Boards page also offers a simulated one to try the program.'}
    </EmptyState>
  )
}
