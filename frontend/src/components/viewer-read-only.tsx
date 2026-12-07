'use client'

import type { ReactNode } from 'react'
import { useAccount } from '@/hooks/use-account'

/** Disables every control inside for a viewer (a disabled fieldset): the
 *  server refuses their changes anyway. */
export function ViewerReadOnly({ children, disabled }: { children: ReactNode; disabled?: boolean }) {
  const { role } = useAccount()
  // Off until the role is known: a viewer must not get a moment of live controls.
  const off = disabled ?? !(role === 'operator' || role === 'admin')
  return (
    <fieldset disabled={off} className="contents" title={off ? 'Viewers can look, not change' : undefined}>
      {children}
    </fieldset>
  )
}
