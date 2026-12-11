import { readFile, readdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const appDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const distDir = path.join(appDir, 'dist')

function requiredMatch(html, pattern, label) {
  const match = html.match(pattern)
  if (!match) throw new Error(`Could not find ${label} in the build artifacts`)
  return match
}

function assetPath(reference) {
  return path.join(distDir, 'assets', path.basename(reference))
}

export function inlineDocument({ html, javascript, stylesheet, favicon, brandMark }) {
  const brandMarkData = `data:image/svg+xml;base64,${Buffer.from(brandMark).toString('base64')}`
  const faviconData = `data:image/svg+xml;base64,${Buffer.from(favicon).toString('base64')}`
  const safeStylesheet = stylesheet
    .replace(/url\((['"]?)[^)]*brand-mark\.svg\1\)/g, `url("${brandMarkData}")`)
    .replace(/<\/style/gi, '<\\/style')
  // Imported media URLs were relative to the entry bundle in assets/. Keep
  // that base after moving the code into index.html, including under file://.
  const scriptReference = requiredMatch(html, /<script\s+type="module"(?:\s+crossorigin)?\s+src="([^"]+)"><\/script>/, '入口脚本')[1]
  const moduleBase = `new URL(${JSON.stringify(`./assets/${path.basename(scriptReference)}`)}, document.baseURI).href`
  const safeJavascript = javascript.replace(/\bimport\.meta\.url\b/g, moduleBase).replace(/<\/script/gi, '<\\/script')

  const output = html
    .replace(
      /<link\s+rel="icon"[^>]*>/,
      () => `<link rel="icon" type="image/svg+xml" href="${faviconData}">`,
    )
    .replace(
      /<script\s+type="module"(?:\s+crossorigin)?\s+src="[^"]+"><\/script>/,
      '',
    )
    .replace(
      /<link\s+rel="stylesheet"(?:\s+crossorigin)?\s+href="[^"]+">/,
      () => `<style>${safeStylesheet}</style>`,
    )
    .replace('</body>', () => `<script type="module">${safeJavascript}</script>\n  </body>`)

  const externalBuildResources = [
    ['入口脚本', /<script\s+type="module"(?:\s+crossorigin)?\s+src="[^"]+"><\/script>/i],
    ['样式表', /<link\s+rel="stylesheet"(?:\s+crossorigin)?\s+href="[^"]+">/i],
    ['favicon', /<link\b[^>]*\brel="icon"[^>]*\bhref=(?!"data:)/i],
    ['品牌图标', /url\((['"]?)[^)]*brand-mark\.svg\1\)/i],
  ]
  const remaining = externalBuildResources
    .filter(([, pattern]) => pattern.test(output))
    .map(([label]) => label)
  if (remaining.length > 0) {
    throw new Error(`Build artifacts still contain external resources that cannot be loaded via file://: ${remaining.join('、')}`)
  }
  if (output.lastIndexOf('<script type="module">') < output.indexOf('<div id="root">')) {
    throw new Error('Application scripts must execute after the React root node')
  }

  return output
}

async function main() {
  const indexPath = path.join(distDir, 'index.html')
  const html = await readFile(indexPath, 'utf8')
  const scriptReference = requiredMatch(
    html,
    /<script\s+type="module"(?:\s+crossorigin)?\s+src="([^"]+)"><\/script>/,
    '入口脚本',
  )[1]
  const stylesheetReference = requiredMatch(
    html,
    /<link\s+rel="stylesheet"(?:\s+crossorigin)?\s+href="([^"]+)">/,
    '样式表',
  )[1]

  if (process.env.LANDING_WEB_BUILD === '1') {
    const stylesheet = await readFile(assetPath(stylesheetReference), 'utf8')
    await writeFile(indexPath, html.replace(
      /<link\s+rel="stylesheet"(?:\s+crossorigin)?\s+href="[^"]+">/,
      () => `<style>${stylesheet.replace(/<\/style/gi, '<\\/style')}</style>`,
    ))
    return
  }

  const [javascript, stylesheet, favicon, brandMark] = await Promise.all([
    readFile(assetPath(scriptReference), 'utf8'),
    readFile(assetPath(stylesheetReference), 'utf8'),
    readFile(path.join(appDir, 'public', 'favicon.svg'), 'utf8'),
    readFile(path.join(appDir, 'public', 'brand-mark.svg'), 'utf8'),
  ])

  // file:// cannot fetch JSON. Provide a classic-script equivalent beside each locale.
  const localeDir = path.join(appDir, 'src/manual/locales')
  const locales = (await readdir(localeDir)).filter(name => name.endsWith('.json')).map(name => path.basename(name, '.json'))
  for (const name of await readdir(path.join(distDir, 'assets'))) {
    if (!name.endsWith('.json') || !locales.some(locale => name.startsWith(locale + '-'))) continue
    const json = await readFile(assetPath(name), 'utf8')
    await writeFile(assetPath(name + '.js'), `document.currentScript.chapters=${JSON.stringify(JSON.parse(json))}\n`)
  }
  const output = inlineDocument({ html, javascript, stylesheet, favicon, brandMark })
  await writeFile(indexPath, output)
  console.log(`单文件页面已生成：dist/index.html (${Math.ceil(Buffer.byteLength(output) / 1024)} KiB)`)
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await main()
