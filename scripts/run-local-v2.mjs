import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { dirname } from 'node:path'
import {
  bootstrapLocalV2,
  localViteEnvironment,
  requireLocalPostgresUrl,
  requireLoopbackOrigin,
} from './local-v2-bootstrap.mjs'
import { LOCAL_V2_IDENTITY_HEADER } from '../shared/local-v2-dev.mjs'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const apiOrigin = requireLoopbackOrigin(process.env.LANDLENS_LOCAL_V2_API_URL || 'http://127.0.0.1:8000', 'LANDLENS_LOCAL_V2_API_URL')
const frontendOrigin = requireLoopbackOrigin(process.env.LANDLENS_LOCAL_FRONTEND_URL || 'http://127.0.0.1:5173', 'LANDLENS_LOCAL_FRONTEND_URL')
const children = new Set()

const v2Env = await readFile(resolve(root, 'v2', '.env'), 'utf8').catch((error) => {
  if (error?.code === 'ENOENT') return ''
  throw error
})
const configuredDatabaseUrl = process.env.LANDLENS_DATABASE_URL
  || v2Env.match(/^LANDLENS_DATABASE_URL\s*=\s*([^#\r\n]+)\s*$/m)?.[1]?.trim()
  || 'postgresql+asyncpg://landlens:landlens@localhost:5432/landlens'
const localDatabaseUrl = requireLocalPostgresUrl(configuredDatabaseUrl)

function start(command, args, options = {}) {
  const child = spawn(command, args, { stdio: 'inherit', ...options })
  children.add(child)
  child.once('exit', () => children.delete(child))
  return child
}

function stopAll(signal = 'SIGTERM') {
  for (const child of children) child.kill(signal)
}

process.once('SIGINT', () => { stopAll('SIGINT'); process.exitCode = 130 })
process.once('SIGTERM', () => { stopAll(); process.exitCode = 143 })
process.once('exit', () => stopAll())

const api = start('uv', [
  'run', 'uvicorn', 'landlens_v2.api.main:app', '--host', '127.0.0.1', '--port', new URL(apiOrigin).port || '8000',
], {
  cwd: resolve(root, 'v2'),
  env: {
    ...process.env,
    LANDLENS_DATABASE_URL: localDatabaseUrl,
    LANDLENS_TRUSTED_IDENTITY_HEADER: LOCAL_V2_IDENTITY_HEADER,
  },
})

async function waitForApi() {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    if (api.exitCode !== null) throw new Error(`The local FastAPI process exited with code ${api.exitCode}.`)
    try {
      const response = await fetch(`${apiOrigin}/health`)
      if (response.ok) return
    } catch {
      // The process may still be importing modules or waiting for PostGIS.
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 500))
  }
  throw new Error('FastAPI did not become healthy. Start the free local PostGIS database and apply the numbered V2 migrations.')
}

try {
  await waitForApi()
  const configured = await bootstrapLocalV2({ apiOrigin, frontendOrigin })
  console.log(`Local canonical workspace ready: ${configured.workspaceId}`)
  console.log(`LandLens will open at ${configured.frontendOrigin}`)
  const frontendUrl = new URL(configured.frontendOrigin)
  const frontend = start('npm', ['run', 'dev', '--', '--host', frontendUrl.hostname.replace(/^\[(.*)\]$/, '$1'), '--port', frontendUrl.port || '5173'], {
    cwd: root,
    env: localViteEnvironment(process.env, configured),
  })
  await new Promise((resolveExit, rejectExit) => {
    frontend.once('error', rejectExit)
    frontend.once('exit', (code, signal) => code === 0 || signal ? resolveExit() : rejectExit(new Error(`Vite exited with code ${code}.`)))
  })
} catch (error) {
  console.error(error instanceof Error ? error.message : error)
  process.exitCode = 1
} finally {
  stopAll()
}
