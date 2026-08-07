/**
 * One boundary for requests to third-party data providers.
 *
 * Production defaults to the same-origin Cloudflare worker route. Local
 * development stays direct unless VITE_DATA_PROXY_URL explicitly points at
 * the standalone proxy.
 */
export function externalRequest(url: string, init?: RequestInit): Promise<Response> {
  const configuredProxy = import.meta.env.VITE_DATA_PROXY_URL as string | undefined
  const proxyUrl = configuredProxy || (import.meta.env.PROD ? '/api/data' : undefined)
  if (!proxyUrl) return fetch(url, init)

  const separator = proxyUrl.includes('?') ? '&' : '?'
  return fetch(`${proxyUrl}${separator}url=${encodeURIComponent(url)}`, init)
}
