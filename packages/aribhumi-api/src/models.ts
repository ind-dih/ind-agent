/**
 * Client-facing Aribhumi model catalog.
 * Source: API Integration Specification §8.
 *
 * Staging verified (2026-11-10): only these four IDs complete on staging.
 * The spec's §8 table also lists legacy IDs (gpt-4o, gpt-4o-mini,
 * gemini-flash, gemini-pro) that validate but fail in-stream on staging
 * (no provider keys configured there). Per the Phase-4 directive
 * ("Do not expose unsupported legacy model identifiers"), this package's
 * public catalog intentionally contains ONLY the four supported tiers —
 * the legacy IDs are not exported from here.
 */
export const ARIBHUMI_MODEL_IDS = ['aribhumi-ultra', 'aribhumi-pro', 'aribhumi-fast', 'aribhumi-auto'] as const

export type AribhumiModelId = (typeof ARIBHUMI_MODEL_IDS)[number]

export function isAribhumiModelId(value: string): value is AribhumiModelId {
  return (ARIBHUMI_MODEL_IDS as readonly string[]).includes(value)
}

/** Default model id used when a request omits one (spec §8: all four default-bearing schemas use this). */
export const DEFAULT_ARIBHUMI_MODEL_ID: AribhumiModelId = 'aribhumi-pro'
