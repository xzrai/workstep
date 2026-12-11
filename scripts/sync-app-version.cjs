// Desktop package.json is the release version source; mirror Python package metadata.
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname, '..')
const version = JSON.parse(fs.readFileSync(path.join(root, 'apps/desktop/package.json'), 'utf8')).version
// 仅替换版本值，保留原换行和元数据字段，避免字符串捕获组歧义。
function mirrorVersion(_match, before, after) {
  return before + version + after
}
for (const [file, pattern] of [
  ['apps/daemon/pyproject.toml', /^(version = ")[^"]+("$)/m],
  ['apps/daemon/uv.lock', /(name = "workstep-daemon"\r?\nversion = ")[^"]+("$)/m],
]) {
  const target = path.join(root, file)
  const source = fs.readFileSync(target, 'utf8')
  if (!pattern.test(source)) throw new Error(`Missing version in ${file}`)
  fs.writeFileSync(target, source.replace(pattern, mirrorVersion))
}

if (process.argv.includes('--all-apps')) {
  // 所有应用共用桌面端声明的发布版本，共享库保留自己的版本。
  for (const app of ['web', 'gateway-web', 'landing']) {
    const target = path.join(root, 'apps', app, 'package.json')
    const data = JSON.parse(fs.readFileSync(target, 'utf8'))
    data.version = version
    fs.writeFileSync(target, JSON.stringify(data, null, 2) + '\n')
  }
  for (const [app, name] of [['gateway', 'workstep-gateway'], ['webrtc-signal', 'workstep-webrtc-signal-server']]) {
    const project = path.join(root, 'apps', app, 'pyproject.toml')
    const source = fs.readFileSync(project, 'utf8')
    if (!/^version = "[^"]+"$/m.test(source)) throw new Error(`Missing version in ${app}`)
    fs.writeFileSync(project, source.replace(/^(version = ")[^"]+("$)/m, mirrorVersion))
    const lock = path.join(root, 'apps', app, 'uv.lock')
    if (fs.existsSync(lock)) {
      const data = fs.readFileSync(lock, 'utf8')
      const pattern = new RegExp(`(name = "${name}"\\r?\\nversion = ")[^"]+("$)`, 'm')
      if (!pattern.test(data)) throw new Error(`Missing locked version for ${app}`)
      fs.writeFileSync(lock, data.replace(pattern, mirrorVersion))
    }
  }
}
