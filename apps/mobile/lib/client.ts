import * as SecureStore from 'expo-secure-store'
import { createAribhumiClient, type AribhumiClient } from '@aribhumi/api'
import { requireApiBaseUrl } from './config'

/**
 * Lazily-built shared API client for the mobile app.
 *
 * Built per call (cheap) rather than at module load so that a misconfigured
 * native build surfaces the clear ApiConfigError from requireApiBaseUrl()
 * when a screen actually makes a request — instead of crashing on import.
 * Token comes from Expo SecureStore (the same key the web app uses).
 */
export function getClient(): AribhumiClient {
  return createAribhumiClient({
    baseUrl: requireApiBaseUrl(),
    getToken: () => SecureStore.getItemAsync('aribhumi_token'),
    defaultTimeoutMs: 30_000,
  })
}
