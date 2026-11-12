import assert from 'node:assert/strict'
import { mkdtemp, writeFile, rm, realpath } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import ts from 'typescript'
import { createServer } from 'vite'

const desktop = fileURLToPath(new URL('../', import.meta.url))

function options(name) {
  const file = path.join(desktop, name)
  const config = ts.readConfigFile(file, ts.sys.readFile)
  assert.equal(config.error, undefined)
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, desktop)
  assert.deepEqual(parsed.errors, [])
  return parsed.options
}

test('renderer emits nothing; referenced Electron project can still emit declarations', async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'hermes-source-build-'))
  try {
    const source = path.join(dir, 'fixture.ts')
    await writeFile(source, 'export const value: number = 1\n')
    for (const [config, shouldEmit] of [
      ['tsconfig.json', false],
      ['tsconfig.electron.json', true]
    ]) {
      const writes = []
      const compilerOptions = { ...options(config), incremental: false, composite: false }
      const program = ts.createProgram([source], compilerOptions)
      program.emit(undefined, (file) => writes.push(file))
      assert.equal(writes.length > 0, shouldEmit, config)
      if (shouldEmit) assert.ok(writes.some(file => file.endsWith('.d.ts')))
    }
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})

test('Vite resolves current TS/TSX over stale JS and still supports JS-only modules', async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'hermes-source-resolve-'))
  let server
  try {
    for (const file of ['entry.ts', 'model.ts', 'model.js', 'view.tsx', 'view.js', 'legacy.js']) {
      await writeFile(path.join(dir, file), 'export const value = 1\n')
    }
    server = await createServer({
      configFile: path.join(desktop, 'vite.config.ts'),
      server: { middlewareMode: true, ws: false },
      appType: 'custom'
    })
    for (const [specifier, expected] of [
      ['./model', 'model.ts'], ['./view', 'view.tsx'], ['./legacy', 'legacy.js']
    ]) {
      const resolved = await server.pluginContainer.resolveId(specifier, path.join(dir, 'entry.ts'))
      assert.equal(resolved?.id, await realpath(path.join(dir, expected)))
    }
  } finally {
    await server?.close()
    await rm(dir, { recursive: true, force: true })
  }
})
