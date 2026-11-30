import { badgeClass } from "@/lib/logbook"
import { cn } from "@/lib/utils"

/** The kind of an entry, in its colour and in words. */
export function TypeBadge({ label, color, className }: { label: string; color: string; className?: string }) {
  return (
    <span className={cn("inline-flex shrink-0 items-center rounded-md border px-1.5 py-0.5 text-xs font-semibold",
                        badgeClass(color), className)}>
      {label}
    </span>
  )
}
