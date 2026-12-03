// node-gyp 12.4 uses the removed tar 7 writable-stream API for header downloads.
// Keep pipeline error/checksum handling, but consume its async iterable in tar 8.
const fs = require('node:fs')
const before = `              tar.extract({
                strip: 1,
                cwd: tarExtractDir,
                filter: isValid,
                onwarn
              })`
const after = `              async source => tar.extract({
                input: source,
                strip: 1,
                cwd: tarExtractDir,
                filter: isValid,
                onwarn
              })`

function adapt(source) {
  if (source.includes(after) && !source.includes(before)) return source
  if (source.split(before).length !== 2) throw new Error('Unknown node-gyp tar extraction source; review compatibility before installing')
  return source.replace(before, after)
}

if (require.main === module) {
  if (require('node-gyp/package.json').version !== '12.4.0') throw new Error('Unreviewed node-gyp version')
  if (!require('tar/package.json').version.startsWith('8.')) throw new Error('Expected security-updated tar 8')
  const file = require.resolve('node-gyp/lib/install')
  const source = fs.readFileSync(file, 'utf8')
  const patched = adapt(source)
  if (source !== patched) fs.writeFileSync(file, patched)
}
module.exports = { adapt }
