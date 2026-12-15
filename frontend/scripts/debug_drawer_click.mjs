/**
 * 诊断：用真实鼠标事件点模型 chip（而不是 el.click()），
 * 排查「程序化 click 无效」是否是事件委托/pointer-events 导致。
 * 用法：node scripts/debug_drawer_click.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9369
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

  // 定位 chip 的屏幕坐标
  const rect = await ev(`(() => {
    const b = [...document.querySelectorAll('button')]
      .find(x => /agnes|deepseek|未配置模型/i.test(x.innerText));
    if (!b) return null;
    const r = b.getBoundingClientRect();
    return { x: r.x + r.width/2, y: r.y + r.height/2, text: b.innerText.trim() };
  })()`)
  console.log('chip rect =', JSON.stringify(rect))

  if (rect) {
    // 真实鼠标点击
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: rect.x, y: rect.y, button: 'left', clickCount: 1 })
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: rect.x, y: rect.y, button: 'left', clickCount: 1 })
    await sleep(1500)
    console.log('真实点击后 drawerOpen =', await ev(`window.__dshStore.getState().drawerOpen`))
    const t = await ev(`document.body.innerText`)
    console.log('含「模型设置」:', String(t).includes('模型设置'))
    console.log('含「测试连通性」:', String(t).includes('测试连通性'))
    console.log('含掩码:', String(t).includes('••'))
  }

  ws.close()
  chrome.kill()
}

main().catch((e) => { console.error('FAILED:', e.message); chrome.kill(); process.exit(1) })
  .finally(() => setTimeout(() => process.exit(0), 300))
