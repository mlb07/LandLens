import { describe, expect, it, vi } from 'vitest'
import { LOCAL_V2_IDENTITY_HEADER, LOCAL_V2_IDENTITY_SUBJECT } from '../shared/local-v2-dev.mjs'
import {
  applyLocalV2Identity,
  localV2BridgeEnabled,
  localV2DevTarget,
} from './local-v2-proxy'

describe('local V2 development proxy identity', () => {
  it('is enabled only by the dedicated local V2 runner', () => {
    expect(localV2BridgeEnabled('1')).toBe(true)
    expect(localV2BridgeEnabled(undefined)).toBe(false)
    expect(localV2BridgeEnabled('true')).toBe(false)
  })

  it('refuses non-loopback proxy targets', () => {
    expect(localV2DevTarget('http://localhost:8000')).toBe('http://localhost:8000')
    expect(() => localV2DevTarget('https://example.com')).toThrow(/loopback/)
    expect(() => localV2DevTarget('http://127.0.0.1:8000/api/v2')).toThrow(/only a loopback origin/)
  })

  it('removes a spoofed assertion before inserting the fixed local subject', () => {
    const calls: string[] = []
    const removeHeader = vi.fn((name: string) => calls.push(`remove:${name}`))
    const setHeader = vi.fn((name: string, value: string) => calls.push(`set:${name}:${value}`))

    applyLocalV2Identity({ removeHeader, setHeader })

    expect(calls).toEqual([
      `remove:${LOCAL_V2_IDENTITY_HEADER}`,
      `set:${LOCAL_V2_IDENTITY_HEADER}:${LOCAL_V2_IDENTITY_SUBJECT}`,
    ])
  })
})
