/**
 * 诊断 README 截图脚本：确认点 Tab 后右栏内容真的变了。
 * 用法：node scripts/debug_tabs.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9357
const APP = 'http://127.0.0.1:5173/'
const RUN = 'r_fb4721773d7b'

const chrome = spawn(
  CHROME,
  ['--headless=new', '--disable-gpu', `--remote-debugging-port=${PORT}`, '--window-size=1600,1000', 'about:blank'],
  { stdio: 'ignore' },
)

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
  await new Promise((r, j) => {
    ws.onopen = r
    ws.onerror = j
  })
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

  const tabs = await ev(`(() => {
    const btns = [...document.querySelectorAll('button')];
    return btns.map(b => b.innerText.trim()).filter(t => t && t.length < 12);
  })()`)
  console.log('short buttons =', JSON.stringify(tabs))

  const before = await ev(`document.body.innerText.length`)
  console.log('text length before =', before)

  // 试着点 Report
  const clicked = await ev(`(() => {
    const el = [...document.querySelectorAll('button')]
      .find(b => b.innerText.trim().startsWith('Report'));
    if (!el) return 'not found';
    el.click();
    return 'clicked';
  })()`)
  console.log('Report click =', clicked)
  await sleep(2500)

  const after = await ev(`document.body.innerText.length`)
  const hasTable = await ev(`document.querySelectorAll('table').length`)
  const snippet = await ev(`document.body.innerText.slice(0, 300)`)
  console.log('text length after =', after, '| tables =', hasTable)
  console.log('snippet =', JSON.stringify(snippet))

  ws.close()
  chrome.kill()
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  chrome.kill()
  process.exit(1)
}).finally(() => setTimeout(() => process.exit(0), 300))
