import { AribhumiApiError, AribhumiNetworkError, AribhumiCancelledError } from '@aribhumi/api'

/**
 * Normalizes any thrown value into a short, user-displayable message. Handles
 * the two 422 detail shapes (via AribhumiApiError.displayMessage), network
 * failures, and cancellations.
 */
export function getApiError(error: unknown): string {
  if (error instanceof AribhumiApiError) return error.displayMessage
  if (error instanceof AribhumiNetworkError) {
    return 'Network error — could not reach the Aribhumi backend. Check your connection and the configured API URL.'
  }
  if (error instanceof AribhumiCancelledError) return 'Request was cancelled.'
  if (error instanceof Error) return error.message
  return 'An unexpected error occurred.'
}

/**
 * True when the error is the overloaded 404 (spec §5.3): resource missing,
 * flag-gated surface disabled, or cross-user access. The honest treatment is
 * "this isn't available" with no inference about why.
 */
export function isUnavailable(error: unknown): boolean {
  return error instanceof AribhumiApiError && error.isNotFoundOrUnavailable
}

export function isAuthError(error: unknown): boolean {
  return error instanceof AribhumiApiError && error.isAuthError
}

/** Copy for a feature that returned 404 (disabled / unavailable). */
export const FEATURE_UNAVAILABLE_MESSAGE =
  "This feature isn't available on your account or backend right now."
