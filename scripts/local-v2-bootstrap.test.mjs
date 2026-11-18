import { describe, expect, it, vi } from 'vitest'
import {
  configuredWorkspaceId,
  ensureLocalWorkspace,
  localViteEnvironment,
  requireLocalPostgresUrl,
  requireLoopbackOrigin,
  updateLocalEnv,
} from './local-v2-bootstrap.mjs'

const WORKSPACE_ID = '11111111-1111-4111-8111-111111111111'

describe('local V2 bootstrap', () => {
  it('accepts only plain HTTP loopback origins', () => {
    expect(requireLoopbackOrigin('http://127.0.0.1:8000', 'API')).toBe('http://127.0.0.1:8000')
    expect(() => requireLoopbackOrigin('https://api.example.com', 'API')).toThrow(/loopback/)
    expect(() => requireLoopbackOrigin('http://localhost:8000/api', 'API')).toThrow(/only a loopback origin/)
    expect(() => requireLoopbackOrigin('http://user:pass@localhost:8000', 'API')).toThrow(/only a loopback origin/)
  })

  it('accepts only a database on this computer', () => {
    expect(requireLocalPostgresUrl('postgresql+asyncpg://landlens:local@localhost:5432/landlens'))
      .toBe('postgresql+asyncpg://landlens:local@localhost:5432/landlens')
    expect(() => requireLocalPostgresUrl('postgresql+asyncpg://user:pass@db.example.com/landlens'))
      .toThrow(/this computer/)
    expect(() => requireLocalPostgresUrl('https://localhost/landlens')).toThrow(/PostgreSQL/)
  })

  it('updates only canonical keys and preserves unrelated local settings', () => {
    const original = `VITE_CENSUS_API_KEY=free-key\nVITE_V2_API_URL=http://old.test\nVITE_V2_WORKSPACE_ID=${WORKSPACE_ID}\n`
    const output = updateLocalEnv(original, 'http://127.0.0.1:5173', WORKSPACE_ID)
    expect(output).toContain('VITE_CENSUS_API_KEY=free-key')
    expect(output).toContain('VITE_V2_API_URL=http://127.0.0.1:5173')
    expect(configuredWorkspaceId(output)).toBe(WORKSPACE_ID)
  })

  it('overrides inherited production V2 settings for the local Vite child', () => {
    expect(localViteEnvironment(
      { VITE_V2_API_URL: 'https://paid.example', VITE_V2_WORKSPACE_ID: 'wrong' },
      {
        apiOrigin: 'http://127.0.0.1:8000',
        frontendOrigin: 'http://127.0.0.1:5173',
        workspaceId: WORKSPACE_ID,
      },
    )).toMatchObject({
      LANDLENS_ENABLE_LOCAL_V2_BRIDGE: '1',
      LANDLENS_LOCAL_V2_API_URL: 'http://127.0.0.1:8000',
      VITE_V2_API_URL: 'http://127.0.0.1:5173',
      VITE_V2_WORKSPACE_ID: WORKSPACE_ID,
    })
  })

  it('reuses an accessible local workspace with the fixed trusted identity', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response('{"items":[]}', { status: 200 }))
    await expect(ensureLocalWorkspace('http://127.0.0.1:8000', WORKSPACE_ID, fetchImpl)).resolves.toBe(WORKSPACE_ID)
    expect(fetchImpl).toHaveBeenCalledOnce()
    expect(fetchImpl.mock.calls[0][1].headers).toMatchObject({
      'X-LandLens-User-Subject': 'landlens-local-development-user',
    })
  })

  it('fails closed when FastAPI does not trust the local identity header', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response('{"detail":"Authentication required"}', {
      status: 401,
      headers: { 'Content-Type': 'application/json' },
    }))
    await expect(ensureLocalWorkspace('http://127.0.0.1:8000', WORKSPACE_ID, fetchImpl)).rejects.toThrow(/without the trusted local identity/)
  })
})
