// Run from web/frontend against the read-only topology preview
// (`npm run demo:topology`), not a live site.
import { chromium } from 'playwright-core'
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'

const out = path.resolve('../../.impeccable/review/topology')
await mkdir(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--use-angle=metal'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'de-DE', deviceScaleFactor: 1 })
await context.addInitScript(() => {
  // Count actual submissions without a debug endpoint in the shipped app.
  // GPU object counts are not memory in bytes.
  const stats = { draws: 0, textures: 0, buffers: 0 }
  window.topologyStats = stats
  const gl = WebGL2RenderingContext.prototype
  for (const [method, key, delta] of [
    ['drawArrays', 'draws', 1], ['drawElements', 'draws', 1], ['drawArraysInstanced', 'draws', 1], ['drawElementsInstanced', 'draws', 1],
    ['createTexture', 'textures', 1], ['deleteTexture', 'textures', -1], ['createBuffer', 'buffers', 1], ['deleteBuffer', 'buffers', -1],
  ]) {
    const original = gl[method]
    gl[method] = function (...args) { stats[key] += delta; return original.apply(this, args) }
  }
})
const page = await context.newPage()
const errors = []
page.on('pageerror', e => errors.push(e.message))
page.on('console', m => { if (m.type() === 'error') errors.push(`${m.text()} ${m.location().url}`) })
const base = 'http://127.0.0.1:5483/probes?view=topology'
async function open(extra = '') {
  await page.goto(base + extra)
  await page.getByRole('button', { name: 'NATS-Hub', exact: true }).waitFor({ state: 'visible', timeout: 30000 })
  await page.waitForFunction(() => window.topologyStats.draws > 10)
  await page.evaluate(() => document.fonts.ready)
  await page.waitForTimeout(3600)
}
async function shot(name) { await page.screenshot({ path: path.join(out, `${name}.png`) }) }
async function measure() {
  return page.evaluate(async () => {
    const gl = document.querySelector('canvas').getContext('webgl2')
    const ext = gl.getExtension('WEBGL_debug_renderer_info')
    const start = performance.now(), calls = window.topologyStats.draws, times = []
    let last = await new Promise(requestAnimationFrame)
    while (performance.now() - start < 3600) {
      const now = await new Promise(requestAnimationFrame)
      times.push(now - last); last = now
    }
    const total = times.reduce((a, b) => a + b, 0)
    times.sort((a, b) => a - b)
    return { fps: +(times.length * 1000 / total).toFixed(1), p95Ms: +times[Math.floor(times.length * 0.95)].toFixed(1),
      drawsPerFrame: Math.round((window.topologyStats.draws - calls) / times.length), buffers: window.topologyStats.buffers,
      textures: window.topologyStats.textures, renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      pixels: [gl.drawingBufferWidth, gl.drawingBufferHeight] }
  })
}
const drawsIn = async (ms) => {
  const before = await page.evaluate(() => window.topologyStats.draws)
  await page.waitForTimeout(ms)
  return await page.evaluate(() => window.topologyStats.draws) - before
}
try {
  const result = { browser: browser.version(), fleets: {}, checks: [] }
  for (const count of [5, 20, 50, 120]) {
    await open(`&fleet=${count}`)
    assert.equal(await page.getByText(`${count} Probes`, { exact: true }).count(), 1)
    result.fleets[count] = await measure()
    await shot(`dark-${count}`)
  }
  await open()
  await page.getByRole('button', { name: /^Frankfurt,/ }).click()
  await page.getByRole('button', { name: 'Pfad verfolgen' }).click()
  await page.getByText('An NATS (Nachrichten/s)').waitFor()
  await shot('trace')
  await page.keyboard.press('Escape')
  assert.equal(await page.getByRole('button', { name: 'Pfad verfolgen' }).count(), 0)
  await page.getByRole('button', { name: 'Ansicht zurücksetzen' }).click()
  await page.getByRole('searchbox').fill('Hamburg')
  await page.getByText('1 Probe', { exact: true }).waitFor()
  await page.getByRole('button', { name: /^Hamburg,/ }).click()
  await page.getByRole('link', { name: 'Probe öffnen' }).click()
  await page.waitForURL(/probes\/site-004/)
  result.checks.push('Selection, route trace, measured traffic, Escape, search, detail navigation')
  await open()
  await page.getByRole('button', { name: 'Animation pausieren' }).click()
  await page.waitForTimeout(700)
  result.pausedDraws250ms = await drawsIn(250)
  // A poll of the fleet may still redraw once; a running loop would be
  // fifteen frames.
  assert.ok(result.pausedDraws250ms < 40)
  // Without measured traffic nothing moves, so nothing is drawn either.
  await open('&status=degraded')
  result.idleDraws250ms = await drawsIn(250)
  await page.evaluate(() => localStorage.setItem('prtg-nats-theme', 'light'))
  for (const count of [5, 50]) { await open(`&fleet=${count}`); await shot(`light-${count}`) }
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await open()
  assert.equal(await page.getByRole('button', { name: 'Animation pausieren' }).count(), 0)
  result.reducedDraws250ms = await drawsIn(250)
  await shot('mobile')
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
  await page.evaluate(() => document.querySelector('canvas').getContext('webgl2').getExtension('WEBGL_lose_context').loseContext())
  await page.getByText(/3D ist in diesem Browser nicht verfügbar/).waitFor()
  result.checks.push('Light theme, mobile width, reduced motion and WebGL loss fallback')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await open('&fleet=120&status=unreachable')
  await page.getByRole('button', { name: /Standort .*Nicht erreichbar/ }).first().click()
  await page.getByRole('button', { name: 'Pfad verfolgen' }).click()
  await page.waitForTimeout(1500)
  await shot('broken')
  result.checks.push('Critical status filter and broken path selection')
  result.errors = errors
  await writeFile(path.join(out, 'measurements.json'), JSON.stringify(result, null, 2))
  console.log(JSON.stringify(result, null, 1))
} finally { await browser.close() }
