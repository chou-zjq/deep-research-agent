/**
 * 查 artifactTab 状态与面板实际内容，定位「点 Tab 无反应」。
 * 用法：node scripts/debug_artifact_state.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9359
const APP = 'http://127.0.0.1:5173/'
const RUN = 'r_fb4721773d7b'

const chrome = spawn(CHROME, [
  '--headless=new', '--disable-gpu', `--remote-debugging-port=${PORT}`,
  '--window-size=1600,1000', 'about:blank',
], { stdio: 'ignore' })

const getJson = async (p) => (await fetch(`http://127.0.0.1:${PORT}${p}`)).json()

async function main() {
  let target = null
  for (let i = 0; i < 60; i++) {
    try {
      const l = await getJson('/json/list')
      target = l.find((t) => t.type === 'page')
      if (target) break
    } catch {}
    await sleep(200)
  }

  const ws = new WebSocket(target.webSocketDebuggerUrl)
  const pending = new Map()
  let id = 0
  const send = (m, p = {}) =>
    new Promise((res, rej) => {
      const i = ++id
      pending.set(i, { res, rej })
      ws.send(JSON.stringify({ id: i, method: m, params: p }))
    })
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j })
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data)
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id)
      pending.delete(m.id)
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result)
    }
  }

  await send('Page.enable')
  await send('Runtime.enable')
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  })
  await send('Page.navigate', { url: APP })
  await sleep(8000)

  const ev = async (x) =>
    (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }))
      .result?.value

  await ev(`window.__dshStore.getState().selectRun('${RUN}')`)
  await sleep(5000)

  console.log('artifactTab =', await ev(`window.__dshStore.getState().artifactTab`))
  console.log('artifactOpen =', await ev(`window.__dshStore.getState().artifactOpen`))

  // 右栏面板宽度
  const panel = await ev(`(() => {
    const asides = [...document.querySelectorAll('aside, div')]
      .filter(e => e.getBoundingClientRect().width > 300 && e.getBoundingClientRect().width < 900)
      .map(e => ({ w: Math.round(e.getBoundingClientRect().width), x: Math.round(e.getBoundingClientRect().left) }));
    return asides.slice(0, 8);
  })()`)
  console.log('wide blocks =', JSON.stringify(panel))

  // 找到 Tab 容器
  const tabInfo = await ev(`(() => {
    const el = [...document.querySelectorAll('button')].find(b => b.innerText.trim() === 'Report');
    if (!el) return 'no Report button';
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
  })()`)
  console.log('Report tab rect =', JSON.stringify(tabInfo))

  // 直接调 store 切 tab
  await ev(`window.__dshStore.getState().setArtifactTab('report')`)
  await sleep(2000)
  console.log('after setArtifactTab(report): artifactTab =',
    await ev(`window.__dshStore.getState().artifactTab`))
  const t2 = await ev(`document.querySelectorAll('table').length`)
  console.log('tables =', t2)

  ws.close()
  chrome.kill()
}

main().catch((e) => { console.error('FAILED:', e.message); chrome.kill(); process.exit(1) })
  .finally(() => setTimeout(() => process.exit(0), 300))
