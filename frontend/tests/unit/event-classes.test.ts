import { describe, expect, it } from "vitest"
import { allViewsInclude, leftOutMark, spectrumQuery } from "@/lib/event-classes"

const every = { includePileup: true, includeSaturated: true }
const noPileup = { includePileup: false, includeSaturated: true }
const clean = { includePileup: false, includeSaturated: false }

describe("spectrumQuery", () => {
  it("asks for nothing special when every event is counted", () => {
    expect(spectrumQuery(every, true)).toEqual({})
  })
  it("names what is left out", () => {
    expect(spectrumQuery(noPileup, true)).toEqual({ pileup: 0 })
    expect(spectrumQuery(clean, true)).toEqual({ pileup: 0, saturated: 0 })
  })
  it("never asks a board that cannot split its spectra", () => {
    expect(spectrumQuery(clean, false)).toEqual({})
  })
})

describe("leftOutMark", () => {
  it("is empty when both are counted", () => {
    expect(leftOutMark(every, true)).toBe("")
  })
  it("says what is left out", () => {
    expect(leftOutMark(noPileup, true)).toBe("no pile-up")
    expect(leftOutMark({ includePileup: true, includeSaturated: false }, true)).toBe("no saturated")
    expect(leftOutMark(clean, true)).toBe("no pile-up, no saturated")
  })
  it("claims nothing for a board that gives every event anyway", () => {
    expect(leftOutMark(clean, false)).toBe("")
  })
})

describe("allViewsInclude", () => {
  it("is ticked only when every view counts the events", () => {
    expect(allViewsInclude([every, every], "includePileup")).toBe(true)
    expect(allViewsInclude([clean, noPileup], "includePileup")).toBe(false)
    expect(allViewsInclude([every, noPileup], "includePileup")).toBe(false)
    expect(allViewsInclude([every, noPileup], "includeSaturated")).toBe(true)
  })
})
