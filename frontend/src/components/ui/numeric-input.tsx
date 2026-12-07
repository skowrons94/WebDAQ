"use client"

import * as React from "react"
import { Tooltip } from "radix-ui"
import { Input } from "@/components/ui/input"
import { rangeText } from "@/lib/number-range"

export interface NumericInputProps
  extends Omit<React.InputHTMLAttributes<HTMLInputElement>, "value" | "onChange"> {
  /** Current committed value (shown when the field is not being edited). */
  value: number | string
  /** Called with the parsed number whenever the draft is a valid number. */
  onValueChange: (value: number) => void
  /** What a typed number is stored as, when that differs (e.g. "Saved as 0 ns"); null when it is stored as typed. */
  storedAs?: (value: number) => string | null
}

/**
 * A number input that lets the user type freely.
 *
 * A plain controlled `<input type="number">` bound to a numeric value rejects
 * intermediate states: clearing the field yields "" which parses to NaN, the
 * parent ignores it, and the old value snaps back — so you cannot replace a
 * "0" by typing (you press 2 and still see 0). This keeps an internal draft
 * string while focused, commits the parsed number on every valid keystroke,
 * and only re-syncs from the prop when the field is not focused. On blur an
 * empty/invalid draft falls back to the last committed value.
 */
const NumericInput = React.forwardRef<HTMLInputElement, NumericInputProps>(
  ({ value, onValueChange, storedAs, onBlur, onFocus, className, title, ...props }, ref) => {
    const [draft, setDraft] = React.useState<string>(String(value))
    const [focused, setFocused] = React.useState(false)
    // A number outside min..max is not committed: the field says so (red,
    // with the range) and goes back to the last value when left.
    const lo = props.min === undefined || props.min === "" ? -Infinity : Number(props.min)
    const hi = props.max === undefined || props.max === "" ? Infinity : Number(props.max)
    const inRange = (n: number) => n >= lo && n <= hi
    const draftNum = Number(draft)
    const outOfRange = draft.trim() !== "" && Number.isFinite(draftNum) && !inRange(draftNum)
    // Shown beside the field while typing, on touch too: the range when the
    // number is outside it, or what the number is stored as.
    const range = rangeText(props.min as number | string | undefined, props.max as number | string | undefined)
    // A number out of range is put back on leaving the field: say so for a moment.
    const [dropped, setDropped] = React.useState<string | null>(null)
    React.useEffect(() => {
      if (!dropped) return
      const id = setTimeout(() => setDropped(null), 4000)
      return () => clearTimeout(id)
    }, [dropped])
    const note = outOfRange
      ? range
      : dropped ?? (focused && draft.trim() !== "" && Number.isFinite(draftNum) && storedAs ? storedAs(draftNum) : null)

    // Mirror external updates only while the user isn't typing.
    React.useEffect(() => {
      if (!focused) setDraft(String(value))
    }, [value, focused])

    const input = (
      <Input
        {...props}
        ref={ref}
        type="number"
        value={draft}
        aria-invalid={outOfRange || undefined}
        title={outOfRange ? undefined : title}
        className={outOfRange ? `${className ?? ""} border-destructive focus-visible:ring-destructive` : className}
        onFocus={(e) => {
          setFocused(true)
          setDropped(null)
          onFocus?.(e)
        }}
        onChange={(e) => {
          const raw = e.target.value
          setDraft(raw)
          // Commit only when the draft is a real number; allow empty/"-"/"1."
          // to exist transiently without clobbering the parent state.
          if (raw.trim() !== "") {
            const num = Number(raw)
            if (Number.isFinite(num) && inRange(num)) onValueChange(num)
          }
        }}
        onBlur={(e) => {
          setFocused(false)
          const n = Number(e.target.value)
          if (e.target.value.trim() === "" || !Number.isFinite(n) || !inRange(n)) {
            if (e.target.value.trim() !== "" && Number.isFinite(n)) setDropped(`${e.target.value} not kept: ${range}`)
            setDraft(String(value))
          }
          onBlur?.(e)
        }}
      />
    )
    return (
      <Tooltip.Provider>
        <Tooltip.Root open={!!note}>
          <Tooltip.Trigger asChild>{input}</Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content side="bottom" sideOffset={4} collisionPadding={8}
              className={`z-[100] rounded-md border bg-popover px-2 py-1 text-xs shadow-md ${outOfRange || dropped ? "text-destructive" : "text-muted-foreground"}`}>
              {note}
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
    )
  },
)
NumericInput.displayName = "NumericInput"

export { NumericInput }
