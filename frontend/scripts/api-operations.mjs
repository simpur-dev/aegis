// Read URL expressions from the API adapters without executing any application code.
// Substitute one placeholder for each dynamic path segment. Compare names on the
// server by position, not by the local spelling of a JS variable.
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const src = fileURLToPath(new URL('../src', import.meta.url))
const calls = []
function scan(file) {
  const tree = ts.createSourceFile(file, readFileSync(join(src, file), 'utf8'), ts.ScriptTarget.Latest, true)
  const constants = new Map()
  let base = ''
  const field = (obj, name) => obj?.properties?.find(p => p.name?.getText() === name)?.initializer
  function resolve(node) {
    if (!node) return undefined
    if (ts.isStringLiteralLike(node)) return node.text
    if (ts.isArrowFunction(node)) return resolve(node.body)
    if (ts.isCallExpression(node)) return constants.get(node.expression.getText()) ?? '{}'
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      return (resolve(node.left) ?? '{}') + (resolve(node.right) ?? '{}')
    }
    if (ts.isTemplateExpression(node)) {
      return node.head.text + node.templateSpans.map(s => (resolve(s.expression) ?? '{}') + s.literal.text).join('')
    }
    return constants.get(node.getText())
  }
  function add(node, url, method, params, data) {
    const path = resolve(url)
    if (path === undefined) return
    const full = path.startsWith('/api/') ? path : base + path
    if (!/^\/(?:api\/v1\/|healthz|readyz)/.test(full)) return
    const query = params && ts.isObjectLiteralExpression(params)
      ? params.properties.map(p => p.name?.getText()).filter(Boolean) : []
    const body = data && ts.isObjectLiteralExpression(data) && !data.properties.some(ts.isSpreadAssignment)
      ? data.properties.map(p => p.name?.getText()).filter(Boolean) : null
    const line = tree.getLineAndCharacterOfPosition(node.getStart()).line + 1
    calls.push({ file, line, method: method.toLowerCase(), path: full, query, body })
  }
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.initializer) {
      const name = node.name.getText()
      const init = ts.isAsExpression(node.initializer) ? node.initializer.expression : node.initializer
      if (ts.isObjectLiteralExpression(init)) {
        for (const prop of init.properties) {
          if (prop.name) constants.set(name + '.' + prop.name.getText(), resolve(prop.initializer))
        }
      } else if (ts.isStringLiteralLike(init) || ts.isArrowFunction(init)) {
        constants.set(name, resolve(init))
      }
    }
    if (ts.isObjectLiteralExpression(node)) {
      base = resolve(field(node, 'baseURL')) ?? base
      if (field(node, 'url')) add(node, field(node, 'url'), resolve(field(node, 'method')) ?? 'get', field(node, 'params'), field(node, 'data'))
    }
    if (ts.isCallExpression(node)) {
      const expr = node.expression.getText()
      const method = /^(?:instance|http)\.(get|post|put|delete|patch)$/.exec(expr)?.[1]
      const [url, options] = node.arguments
      if (method) {
        const config = method === 'get' ? options : node.arguments[2]
        add(node, url, method, field(config, 'params'), method === 'get' ? undefined : options)
      }
      if (['fetch', 'doFetch', 'fetchImpl'].includes(expr)) add(node, url, resolve(field(options, 'method')) ?? 'get')
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
}
for (const name of readdirSync(join(src, 'api'), { recursive: true })) {
  if (name.endsWith('.ts') && !name.endsWith('.spec.ts')) scan(join('api', name))
}
scan('composables/useEventStream.ts')
process.stdout.write(JSON.stringify(calls))
