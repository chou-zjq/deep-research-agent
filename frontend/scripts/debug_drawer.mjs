/**
 * 诊断：模型 chip 到底长什么样、点它能不能开抽屉。
 * 用法：node scripts/debug_drawer.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9367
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

  // 列出所有带 svg 的短按钮
  const cands = await ev(`(() => {
    return [...document.querySelectorAll('button')].map((b,i) => ({
      i, text: b.innerText.trim().slice(0,30),
      hasSvg: !!b.querySelector('svg'),
      cls: b.className.slice(0,60),
      visible: b.offsetParent !== null,
    })).filter(x => x.hasSvg && x.visible && x.text.length <= 30);
  })()`)
  console.log('带 svg 的可见短按钮:')
  cands.forEach(c => console.log(`  [${c.i}] "${c.text}" cls=${c.cls}`))

  // 直接看 store
  console.log()
  console.log('drawerOpen 初始 =', await ev(`window.__dshStore.getState().drawerOpen`))
  console.log('models 数量 =', await ev(`(window.__dshStore.getState().models||[]).length`))
  console.log('backendStatus =', await ev(`window.__dshStore.getState().backendStatus`))

  // 直接用 store 打开
  await ev(`window.__dshStore.getState().setDrawerOpen(true)`)
  await sleep(1200)
  console.log('setDrawerOpen(true) 后 =', await ev(`window.__dshStore.getState().drawerOpen`))
  const txt = await ev(`document.body.innerText`)
  console.log('含「模型设置」:', String(txt).includes('模型设置'))
  console.log('含「测试连通性」:', String(txt).includes('测试连通性'))
  console.log('含掩码 •:', String(txt).includes('••'))

  ws.close()
  chrome.kill()
}

main().catch((e) => { console.error('FAILED:', e.message); chrome.kill(); process.exit(1) })
  .finally(() => setTimeout(() => process.exit(0), 300))
