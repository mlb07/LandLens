import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(fileURLToPath(new URL('..', import.meta.url)))

function run(command, args, options = {}) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(command, args, { stdio: 'inherit', ...options })
    child.once('error', reject)
    child.once('exit', (code, signal) => {
      if (code === 0) resolveRun()
      else reject(new Error(`${command} failed${signal ? ` with signal ${signal}` : ` with exit code ${code}`}.`))
    })
  })
}

const toolDirectory = await mkdtemp(join(tmpdir(), 'landlens-drizzle-'))
try {
  await run('npm', [
    'install',
    '--prefix', toolDirectory,
    '--no-package-lock',
    '--ignore-scripts',
    '--no-audit',
    '--no-fund',
    'drizzle-kit@0.31.10',
    'drizzle-orm@0.45.2',
  ])
  await run(join(toolDirectory, 'node_modules', '.bin', 'drizzle-kit'), [
    'generate',
    '--config', join(projectRoot, 'config', 'drizzle.config.ts'),
  ], { cwd: projectRoot })
} finally {
  await rm(toolDirectory, { recursive: true, force: true })
}
