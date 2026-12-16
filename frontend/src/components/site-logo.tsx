'use client'

import { serverAddress } from '@/lib/api'
import { useSite } from '@/store/site-store'
import { siteSymbol } from '@/lib/site-symbols'

/**
 * The mark next to the installation's name: the laboratory's own logo where
 * it uploaded one (Settings → Installation), the symbol it chose otherwise.
 * Decorative: the name is always written next to it.
 */
export function SiteLogo({ className = 'h-7 w-7' }: { className?: string }) {
  const site = useSite()
  if (site.logo) {
    // A plain <img>: the file comes from the DAQ server, which the page
    // optimiser of the framework neither knows nor needs to.
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={serverAddress(site.logo)} alt="" aria-hidden="true" className={`${className} object-contain`} />
  }
  const Symbol = siteSymbol(site.symbol)
  return <Symbol className={`${className} text-primary`} aria-hidden="true" />
}
