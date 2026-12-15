/**
 * 用 Chrome DevTools Protocol 渲染页面并截图（不依赖 playwright 下载）。
 *
 * 用法：node scripts/shot.mjs <url> <outfile> [waitMs]
 */

import { spawn } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9333

const url = process.argv[2] ?? 'http://127.0.0.1:5173/'
const outFile = process.argv[3] ?? 'shot.png'
const waitMs = Number(process.argv[4] ?? 6000)

const chrome = spawn(
  CHROME,
  [
    '--headless=new',
    '--disable-gpu',
    '--hide-scrollbars',
    '--no-first-run',
    '--no-default-browser-check',
    `--remote-debugging-port=${PORT}`,
    '--window-size=1600,1000',
    'about:blank',
  ],
  { stdio: 'ignore', detached: false },
)

async function getJson(path) {
  const res = await fetch(`http://127.0.0.1:${PORT}${path}`)
  return res.json()
}

async function main() {
  // 等 Chrome 起来
  let target = null
  for (let i = 0; i < 50; i++) {
    try {
      const list = await getJson('/json/list')
      target = list.find((t) => t.type === 'page')
      if (target) break
    } catch {
      // 还没起来
    }
    await sleep(200)
  }
  if (!target) throw new Error('Chrome 未就绪')

  const ws = new WebSocket(target.webSocketDebuggerUrl)
  const pending = new Map()
  let msgId = 0

  const send = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const id = ++msgId
      pending.set(id, { resolve, reject })
      ws.send(JSON.stringify({ id, method, params }))
    })

  await new Promise((resolve, reject) => {
    ws.onopen = resolve
    ws.onerror = reject
  })

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data)
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id)
      pending.delete(msg.id)
      if (msg.error) reject(new Error(JSON.stringify(msg.error)))
      else resolve(msg.result)
    }
  }

  await send('Page.enable')
  await send('Runtime.enable')
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  })

  await send('Page.navigate', { url })
  await sleep(waitMs)

  // 拿一段 DOM 文本用于断言
  const dom = await send('Runtime.evaluate', {
    expression: 'document.body.innerText.slice(0, 4000)',
    returnByValue: true,
  })

  const shot = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(outFile, Buffer.from(shot.data, 'base64'))

  console.log('--- DOM TEXT ---')
  console.log(dom.result.value)
  console.log('--- END ---')
  console.log(`saved: ${outFile}`)

  ws.close()
  chrome.kill()
}

main()
  .catch((e) => {
    console.error('FAILED:', e.message)
    chrome.kill()
    process.exit(1)
  })
  .finally(() => {
    setTimeout(() => process.exit(0), 300)
  })
