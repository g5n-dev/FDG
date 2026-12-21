// Inspect the locked tree without importing packages or running their commands.
import { accessSync, constants, readFileSync, realpathSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join, resolve } from 'node:path'

const root = resolve(import.meta.dirname, '..')
const read = (file) => JSON.parse(readFileSync(join(root, file), 'utf8'))
const require = createRequire(import.meta.url)

function checkFile(file, executable = false) {
  const stat = statSync(file)
  if (!stat.isFile() || (executable && !stat.size)) throw Error(file)
  if (executable) accessSync(file, constants.X_OK)
}

// Some packages publish a legacy main that is not shipped when exports is set.
function checkExports(dir, target) {
  if (typeof target === 'string') checkFile(join(dir, target))
  else if (Array.isArray(target)) target.forEach((entry) => checkExports(dir, entry))
  else if (target) {
    for (const key of ['node', 'require', 'import', 'default']) checkExports(dir, target[key])
  }
}

function checkPackage(path, locked) {
  const dir = join(root, path)
  const pkg = read(path + '/package.json')
  const name = locked.name || path.split('node_modules/').at(-1)
  if (pkg.name !== name || pkg.version !== locked.version) throw Error(path + '/package.json')
  if (pkg.exports) checkExports(dir, pkg.exports['.'] ?? pkg.exports)
  else if (pkg.main) checkFile(require.resolve(resolve(dir, pkg.main)))
  if (pkg.types) checkFile(join(dir, pkg.types))

  const commands = locked.bin ?? pkg.bin
  const bin = typeof commands === 'string' ? { [pkg.name.split('/').pop()]: commands } : commands
  const modules = path.slice(0, path.lastIndexOf('node_modules/') + 'node_modules/'.length)
  for (const [command, target] of Object.entries(bin || {})) {
    const link = join(root, modules, '.bin', command)
    checkFile(link, true)
    if (realpathSync(link) !== realpathSync(join(dir, target))) throw Error(link)
  }
}

try {
  const pkg = read('package.json')
  const { packages } = read('package-lock.json')
  for (const name of Object.keys({ ...pkg.dependencies, ...pkg.devDependencies })) {
    if (!packages['node_modules/' + name]) throw Error(name)
  }
  // npm omits optional binaries for other platforms. Check the ones it actually installed.
  const entries = Object.entries(packages).filter(([path]) => path.startsWith('node_modules/'))
  const installed = entries.length ? read('node_modules/.package-lock.json').packages : {}
  for (const [path, entry] of entries) {
    if (entry.optional && !installed[path]) continue
    checkPackage(path, entry.link ? packages[entry.resolved] : entry)
  }
} catch (err) {
  console.error('前端依赖未就绪', err.message)
  process.exitCode = 1
}
