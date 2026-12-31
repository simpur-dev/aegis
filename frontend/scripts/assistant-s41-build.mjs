/** Rebuild the assistant-only production preview without map downloads or local .env. */
import { cp, mkdir, readdir, realpath } from 'node:fs/promises'
import { randomBytes } from 'node:crypto'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'

const app = fileURLToPath(new URL('../', import.meta.url))
const root = resolve(app, '..')
const scratch = join(root, '.tmp-verify', 'assistant-s41')
await mkdir(scratch, { recursive: true })
if (await realpath(scratch) !== scratch) throw Error('Use the private workspace directory')
const outDir = join(scratch, 'ui-' + randomBytes(4).toString('hex'))
await mkdir(outDir)
for (const key of Object.keys(process.env)) {
  if (/^(VITE_|AEGIS_)/i.test(key)) delete process.env[key]
}
await build({ root: app, envDir: false, logLevel: 'error', build: { outDir, emptyOutDir: false, copyPublicDir: false, sourcemap: false } })
const assets = join(app, 'public')
for (const name of await readdir(assets)) {
  if (name.startsWith('aegis-wordmark') || ['backgrounds', 'mascot'].includes(name)) {
    await cp(join(assets, name), join(outDir, name), { recursive:true })
  }
}
console.log(outDir)
