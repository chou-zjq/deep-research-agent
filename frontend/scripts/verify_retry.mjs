/**
 * 验证「重试」按钮语义。
 *
 * 原 bug：错误卡的「重试」直接调 resume，而 resume 只接受 paused，
 * 所以运行中点重试只会弹出「只有 paused 状态可恢复，当前 researching」。
 *
 * 修复后：paused → resume；其他状态 → 以同一问题开新 run。
 * 这里注入一个错误态，验证点重试后确实新建了 run，且没有 409 提示。
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9342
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
    body: JSON.stringify({ question: '重试测试：MCP 是什么', skip_clarify: true }),
  })
  console.log(`run: ${run.id}`)
  await sleep(2500)

  const before = (await apiJson('/runs')).length
  console.log(`runs before: ${before}`)

  const chrome = spawn(
    CHROME,
    ['--headless=new', '--disable-gpu', `--remote-debugging-port=${PORT}`, '--window-size=1400,900', 'about:blank'],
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
  await send('Page.navigate', { url: `${APP}/#/run/${run.id}` })
  await sleep(7000)

  const ev = async (x) => (await send('Runtime.evaluate', { expression: x, returnByValue: true })).result?.value

  console.log('\n' + '='.repeat(56))
  console.log('重试按钮')
  console.log('='.repeat(56))

  const status = await ev(`(() => {
    const s = window.__dshStore;
    return s ? s.getState().live.status : 'no-store';
  })()`)
  console.log(`  当前 status: ${status}`)

  // 注入错误态以显示错误卡（模拟 planner 失败之类的中途报错）
  const injected = await ev(`(() => {
    const s = window.__dshStore;
    if (!s) return false;
    const st = s.getState();
    s.setState({ live: { ...st.live, error: '模拟错误：计划生成失败', status: 'researching' } });
    return true;
  })()`)
  check('注入错误态成功', Boolean(injected), '需要 window.__dshStore')
  await sleep(800)

  const hasRetry = await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '重试');
    return !!b;
  })()`)
  check('错误卡出现「重试」按钮', Boolean(hasRetry))

  await ev(`(() => {
    const b = [...document.querySelectorAll('button')].find(x => x.innerText.trim() === '重试');
    if (b) b.click();
    return !!b;
  })()`)
  await sleep(4000)

  const bodyText = await ev('document.body.innerText')
  check(
    '没有出现「只有 paused 状态可恢复」的报错',
    !String(bodyText).includes('只有 paused 状态可恢复'),
  )

  const after = (await apiJson('/runs')).length
  check(`新建了 run（${before} → ${after}）`, after === before + 1)

  console.log('\n' + '='.repeat(56))
  console.log(failures === 0 ? '✅ 重试语义通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(56))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
