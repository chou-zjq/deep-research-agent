/**
 * 验证运行中插话（§4.3 / §13）。
 *
 * 1. 建 run 并推进到 researching
 * 2. 在输入框输入文字（不按发送按钮，而是走 UI）
 * 3. 验证出现「已收到，将在下一步生效」反馈
 * 4. 验证后端进入了 steer 队列 / 工作记忆
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9338
const API = 'http://127.0.0.1:8000'
const APP = 'http://127.0.0.1:5173'

let failures = 0
const check = (n, c, e = '') => {
  console.log(`  ${c ? 'OK  ' : 'FAIL'} ${n}${e ? ` (${e})` : ''}`)
  if (!c) failures++
}

const apiJson = async (p, init) =>
  (await fetch(`${API}${p}`, { headers: { 'Content-Type': 'application/json' }, ...init })).json()

async function main() {
  const run = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({
      question: '比较 LangGraph 与 CrewAI 的架构差异',
      skip_clarify: true,
    }),
  })
  const runId = run.id
  console.log(`run_id = ${runId}`)

  // 等进入 researching
  for (let i = 0; i < 90; i++) {
    const d = await apiJson(`/runs/${runId}`)
    if (d.status === 'researching') break
    await sleep(1000)
  }

  const chrome = spawn(
    CHROME,
    [
      '--headless=new',
      '--disable-gpu',
      '--hide-scrollbars',
      `--remote-debugging-port=${PORT}`,
      '--window-size=1600,1000',
      'about:blank',
    ],
    { stdio: 'ignore' },
  )
  const getJson = async (p) => (await fetch(`http://127.0.0.1:${PORT}${p}`)).json()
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
    width: 1600,
    height: 1000,
    deviceScaleFactor: 1,
    mobile: false,
  })
  await send('Page.navigate', { url: `${APP}/#/run/${runId}` })
  await sleep(8000)

  const ev = async (x) => (await send('Runtime.evaluate', { expression: x, returnByValue: true })).result?.value

  console.log('\n' + '='.repeat(60))
  console.log('运行中插话')
  console.log('='.repeat(60))

  const before = await ev('document.body.innerText')
  check('输入框运行中未禁用', (await ev('!!document.querySelector("textarea") && !document.querySelector("textarea").disabled')))
  check('发送按钮变为「插话」语义', String(before).includes('插话'))
  check('显示当前阶段名', String(before).includes('正在检索'))

  // 通过 React 的 setter 写入 textarea，再触发 input 事件（否则受控组件不更新）
  const typed = await ev(`(() => {
    const ta = document.querySelector('textarea');
    if (!ta) return false;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, '只要 2025 年后的信息');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`)
  check('输入插话内容', Boolean(typed))
  await sleep(600)

  const clicked = await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '插话');
    if (!b) return false; b.click(); return true;
  })()`)
  check('点击「插话」', Boolean(clicked))
  await sleep(1200)

  const after = await ev('document.body.innerText')
  check(
    '出现「已收到，将在下一步生效」反馈',
    String(after).includes('已收到') || String(after).includes('将在下一步生效'),
  )

  // 后端校验：工作记忆里有这条约束
  const mem = await apiJson(`/runs/${runId}/memory`)
  const hasConstraint = (mem.items || []).some(
    (i) => i.kind === 'constraint' && i.content.includes('2025'),
  )
  check('已写入工作记忆（constraint）', hasConstraint, `${mem.count} 条`)

  // 事件流里有 steer_applied
  const evs = await apiJson(`/runs/${runId}/events/history`)
  const steerEvents = (evs.events || []).filter((e) => e.type === 'steer_applied')
  check('产生 steer_applied 事件', steerEvents.length >= 1, `${steerEvents.length} 个`)

  const shot = await send('Page.captureScreenshot', { format: 'png' })
  const { writeFileSync } = await import('node:fs')
  writeFileSync('../docs/screenshots/07-steer.png', Buffer.from(shot.data, 'base64'))

  console.log('\n' + '='.repeat(60))
  console.log(failures === 0 ? '✅ 插话流程通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(60))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
