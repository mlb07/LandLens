import { LOCAL_V2_IDENTITY_HEADER, LOCAL_V2_IDENTITY_SUBJECT } from '../shared/local-v2-dev.mjs'

interface MutableProxyRequest {
  removeHeader(name: string): void
  setHeader(name: string, value: string): void
}

export function localV2BridgeEnabled(raw: string | undefined): boolean {
  return raw === '1'
}

export function localV2DevTarget(raw = 'http://127.0.0.1:8000'): string {
  const url = new URL(raw)
  if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
    throw new Error('LANDLENS_LOCAL_V2_API_URL must be an HTTP loopback origin.')
  }
  if (url.pathname !== '/' || url.search || url.hash || url.username || url.password) {
    throw new Error('LANDLENS_LOCAL_V2_API_URL must contain only a loopback origin.')
  }
  return url.origin
}

/**
 * Apply the single-user development identity at the local Vite trust boundary.
 * The removal must happen before insertion so a browser-supplied assertion can
 * never survive the proxy hop.
 */
export function applyLocalV2Identity(request: MutableProxyRequest): void {
  request.removeHeader(LOCAL_V2_IDENTITY_HEADER)
  request.setHeader(LOCAL_V2_IDENTITY_HEADER, LOCAL_V2_IDENTITY_SUBJECT)
}
