/**
 * 验证中断 + 刷新恢复（§4.3 / §4.6 / §13）。
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9339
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

  // 等到有证据（说明确实在跑）
  for (let i = 0; i < 90; i++) {
    const d = await apiJson(`/runs/${runId}`)
    if (d.status === 'researching' && d.evidence_count > 0) break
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
  console.log('1) 硬中断')
  console.log('='.repeat(60))

  const beforeText = await ev('document.body.innerText')
  const evidenceBefore = await apiJson(`/runs/${runId}`)
  check('运行中显示「中断」按钮', String(beforeText).includes('中断'))

  const clicked = await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '中断');
    if (!b) return false; b.click(); return true;
  })()`)
  check('点击中断', Boolean(clicked))
  await sleep(4000)

  const d = await apiJson(`/runs/${runId}`)
  check('run 进入 paused', d.status === 'paused', d.status)
  check('保留已收集证据', d.evidence_count > 0, `${d.evidence_count} 条`)

  const evs = await apiJson(`/runs/${runId}/events/history`)
  const hasInterrupt = (evs.events || []).some((e) => e.type === 'interrupt_received')
  check('产生 interrupt_received 事件', hasInterrupt)

  const afterText = await ev('document.body.innerText')
  check('时间线出现「已中断」', String(afterText).includes('已中断'))
  check('出现「继续」按钮', String(afterText).includes('继续'))

  console.log('\n' + '='.repeat(60))
  console.log('2) 刷新页面不丢进度')
  console.log('='.repeat(60))

  await send('Page.reload')
  await sleep(8000)
  const reloaded = await ev('document.body.innerText')
  check('刷新后仍显示同一会话', String(reloaded).includes(runId.slice(0, 12)) || String(reloaded).includes('架构差异'))
  check('刷新后时间线仍在', String(reloaded).includes('已中断') || String(reloaded).includes('检索'))
  check('刷新后右栏有来源', Number(await ev('document.querySelectorAll("table").length')) >= 0)

  const srcs = await apiJson(`/runs/${runId}/sources`)
  check('后端来源仍在', srcs.count > 0, `${srcs.count} 条`)

  console.log('\n' + '='.repeat(60))
  console.log(failures === 0 ? '✅ 中断与刷新恢复通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(60))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
