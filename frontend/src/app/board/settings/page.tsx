"use client"

import { AuthGate } from '@/components/auth-gate'
import { Suspense } from "react"
import Link from "next/link"
import { useSearchParams } from "next/navigation"
import { ArrowLeft } from "lucide-react"

import { Layout } from "@/components/dashboard-layout"
import { PageHeader } from "@/components/page-header"
import { Button } from "@/components/ui/button"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { GenericBoardSettings } from "@/components/generic-board-settings"

// The settings of one board of an added driver: /board/settings?id=<board>.
// The board is in the query, not the path, so this is one fixed page
// whichever board it shows (the static build has no pages made on request).
function BoardSettingsPageContent() {
  const id = useSearchParams().get("id")
  const valid = id !== null && /^\d+$/.test(id)

  return (
    <Layout>
      <Button asChild variant="ghost" size="sm" className="-ml-3 mb-1">
        <Link href="/board">
          <ArrowLeft className="mr-2 h-4 w-4" />
          Back to the boards
        </Link>
      </Button>
      <PageHeader
        title="Board settings"
        description="The settings this board's driver offers, for the board and for each channel."
      />
      {valid ? (
        <GenericBoardSettings key={id} boardId={id} />
      ) : (
        <Alert variant="destructive">
          <AlertTitle>No board chosen</AlertTitle>
          <AlertDescription>
            This address does not name a board. Open the settings from the board&apos;s card on the Boards page.
          </AlertDescription>
        </Alert>
      )}
    </Layout>
  )
}

// AuthGate: rendered only after hydration and only with a token (see
// components/auth-gate.tsx); it also provides the app's one QueryClient.
export default function BoardSettingsPage() {
  return (
    <AuthGate>
      <Suspense fallback={null}>
        <BoardSettingsPageContent />
      </Suspense>
    </AuthGate>
  )
}
