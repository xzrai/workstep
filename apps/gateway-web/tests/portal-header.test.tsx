import assert from 'node:assert/strict'
import test from 'node:test'
import { renderToString } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { PortalHeader } from '../src/PortalHeader'

test('portal navigation marks the current page and separates sign-in from workspace destinations', () => {
 const html = renderToString(<MemoryRouter initialEntries={['/']}><PortalHeader hasAdminAccess signedIn /></MemoryRouter>)
 assert.match(html, /aria-label="工作台导航"/)
 assert.match(html, /aria-current="page"[^>]*href="\/"/)
 assert.doesNotMatch(html, /href="\/devices"/)
 assert.match(html, /管理后台/)
 assert.match(html, /class="[^"]*\bgateway-portal-sign-in\b[^"]*"/)
})

test('portal navigation omits management access for a regular account', () => {
 const html = renderToString(<MemoryRouter><PortalHeader hasAdminAccess={false} /></MemoryRouter>)
 assert.doesNotMatch(html, /管理后台/)
 assert.doesNotMatch(html, /用户中心|我的 WorkStep|项目分享与添加/)
 assert.match(html, /登录 \/ 注册/)
})

 test('signed-in accounts see logout instead of registration', () => {
  const html = renderToString(<MemoryRouter><PortalHeader hasAdminAccess={false} signedIn /></MemoryRouter>)
  assert.match(html, /登出/)
  assert.doesNotMatch(html, /登录 \/ 注册/)
 })
