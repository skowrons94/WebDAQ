"use client"

import { useEffect } from "react"
import { useParams, useRouter } from "next/navigation"
import { runHref } from "@/lib/run-rows"

// A run's page used to be /logbook/<number>. It is /logbook/run?n=<number> now
// (a fixed address, so the pages can also be built as plain files); links and
// bookmarks to the old one are sent on.
export default function OldRunAddress() {
  const params = useParams<{ run_number: string }>()
  const router = useRouter()
  useEffect(() => { router.replace(runHref(params.run_number)) }, [params.run_number, router])
  return null
}
