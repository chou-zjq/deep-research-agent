/**
 * 验证澄清卡片「0 打字」流程（§4.2.4 / §13 验收重点）。
 *
 * 步骤：
 * 1. 通过 API 建一个需要澄清的 run
 * 2. 打开页面，等澄清卡出现
 * 3. 只点击「按推荐开始 →」，全程不输入任何字符
 * 4. 验证：卡片变只读回执、run 进入 planning/researching
 * 5. 再验证「修改」按钮能重开卡片
 */

import { spawn } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9337
const API = 'http://127.0.0.1:8000'
const APP = 'http://127.0.0.1:5173'
const outDir = process.argv[2] ?? '.'

let failures = 0
const check = (name, cond, extra = '') => {
  console.log(`  ${cond ? 'OK  ' : 'FAIL'} ${name}${extra ? ` (${extra})` : ''}`)
  if (!cond) failures++
}

async function apiJson(path, init) {
  const r = await fetch(`${API}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  return r.json()
}

async function main() {
  // 1) 建一个必然需要澄清的 run
  const run = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({
      question: '比较 LangGraph、CrewAI、AutoGen 三个框架',
      skip_clarify: false,
      force_clarify: true,
    }),
  })
  const runId = run.id
  console.log(`run_id = ${runId}`)

  // 等它进入 clarifying
  let clar = null
  for (let i = 0; i < 90; i++) {
    const d = await apiJson(`/runs/${runId}`)
    if (d.status === 'clarifying' && d.clarification) {
      clar = d.clarification.payload
      break
    }
    if (d.status !== 'queued' && d.status !== 'clarifying') break
    await sleep(1000)
  }
  if (!clar) {
    console.log('  ❌ 未进入 clarifying')
    process.exit(1)
  }
  console.log(`  澄清问题数 = ${clar.questions.length}`)

  // 2) 打开浏览器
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
  await sleep(9000)

  const ev = async (x) => (await send('Runtime.evaluate', { expression: x, returnByValue: true })).result?.value

  console.log('\n' + '='.repeat(60))
  console.log('澄清卡：0 打字流程')
  console.log('='.repeat(60))

  const cardText = await ev('document.body.innerText')
  check('澄清卡已渲染', String(cardText).includes('为了不猜错方向'))
  check('显示「推荐」角标', String(cardText).includes('推荐'))
  check('显示答案摘要回显', String(cardText).includes('当前选择'))
  check('有「按推荐开始」按钮', String(cardText).includes('按推荐开始'))
  check('有「跳过澄清」按钮', String(cardText).includes('跳过澄清'))

  const shot0 = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(`${outDir}/05-clarify-card.png`, Buffer.from(shot0.data, 'base64'))

  // 3) 只点击主按钮，不做任何输入
  const clicked = await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.includes('按推荐开始'));
    if (!b) return false; b.click(); return true;
  })()`)
  check('点击「按推荐开始」', Boolean(clicked))

  await sleep(4000)

  const afterText = await ev('document.body.innerText')
  check('卡片变为只读回执', String(afterText).includes('已确认研究方向'))
  check('回执显示最终选择', String(afterText).includes('已确认') || String(afterText).includes('·'))
  check('提供「修改」入口', String(afterText).includes('修改'))

  // 4) 后端确认已推进
  let advanced = false
  let settings = null
  for (let i = 0; i < 20; i++) {
    const d = await apiJson(`/runs/${runId}`)
    if (['planning', 'researching', 'verifying', 'writing', 'completed'].includes(d.status)) {
      advanced = true
      break
    }
    await sleep(1000)
  }
  check('run 已推进到后续阶段', advanced)

  const shot1 = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(`${outDir}/06-clarify-receipt.png`, Buffer.from(shot1.data, 'base64'))

  // 5) 「修改」能重开卡片（Planner 未完成前）
  const reopened = await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '修改');
    if (!b) return false; b.click(); return true;
  })()`)
  await sleep(1200)
  const reopenedText = await ev('document.body.innerText')
  check('「修改」可重开卡片', Boolean(reopened) && String(reopenedText).includes('按推荐开始'))

  console.log('\n' + '='.repeat(60))
  console.log(failures === 0 ? '✅ 澄清 0 打字流程通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(60))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
