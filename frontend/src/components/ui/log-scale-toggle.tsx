"use client"

import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { cn } from "@/lib/utils"

/** Y scale of a plot, Lin | Log. Both choices are in sight, so the state is
 *  never mistaken for the action. `sm` sits beside a plot title. */
export function LogScaleToggle({ log, onChange, size = "default", className }: {
  log: boolean
  onChange: (log: boolean) => void
  size?: "default" | "sm"
  className?: string
}) {
  const item = size === "sm" ? "h-6 min-w-0 px-1.5 text-xs" : "h-8 min-w-0 px-2.5 text-xs"
  return (
    <ToggleGroup type="single" value={log ? "log" : "lin"} onValueChange={(v) => v && onChange(v === "log")}
                 aria-label="Y scale" className={cn("gap-0.5 rounded-md border p-0.5", className)}>
      <ToggleGroupItem value="lin" aria-label="Linear scale" className={item}>Lin</ToggleGroupItem>
      <ToggleGroupItem value="log" aria-label="Log scale" className={item}>Log</ToggleGroupItem>
    </ToggleGroup>
  )
}
