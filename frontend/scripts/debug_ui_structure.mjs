/**
 * 诊断：新 UI 结构下，Tab / 抽屉的实际 DOM 形态。
 * 用法：node scripts/debug_ui_structure.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9365
const APP = 'http://127.0.0.1:5173/'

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
  await sleep(9000)

  const ev = async (x) =>
    (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }))
      .result?.value

  console.log('store 有 __dshStore:', await ev(`typeof window.__dshStore !== 'undefined'`))

  const tabs = await ev(`(() => {
    const bs = [...document.querySelectorAll('button')];
    return bs.map(b => b.innerText.trim()).filter(t => t && t.length <= 14);
  })()`)
  console.log('短按钮:', JSON.stringify(tabs))

  // Tab 是 button 还是别的元素？
  const tabTags = await ev(`(() => {
    const out = [];
    for (const label of ['Plan','Sources','Report','Trace','记忆']) {
      const el = [...document.querySelectorAll('*')]
        .find(e => e.children.length === 0 && e.textContent.trim() === label);
      out.push({ label, found: !!el, tag: el ? el.tagName : null,
                 parentTag: el ? el.parentElement.tagName : null,
                 clickable: el ? el.parentElement.tagName : null });
    }
    return out;
  })()`)
  console.log('Tab 元素:', JSON.stringify(tabTags, null, 1))

  // 抽屉按钮
  const drawerBtn = await ev(`(() => {
    const bs = [...document.querySelectorAll('button')];
    const hit = bs.find(b => /模型|model|agnes/i.test(b.innerText));
    return hit ? { text: hit.innerText.trim().slice(0,40), tag: hit.tagName } : null;
  })()`)
  console.log('模型按钮:', JSON.stringify(drawerBtn))

  ws.close()
  chrome.kill()
}

main().catch((e) => { console.error('FAILED:', e.message); chrome.kill(); process.exit(1) })
  .finally(() => setTimeout(() => process.exit(0), 300))
