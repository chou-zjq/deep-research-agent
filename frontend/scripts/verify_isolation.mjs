/**
 * 验证「会话隔离」：点「新建对话」后，上一个会话的 Plan / Report / 记忆
 * 必须全部消失，不能残留。
 *
 * 真实 bug：startNewRun 最初只把 activeRunId 置空，
 * detail / sources / memory / plan / reportBlocks 全部残留，
 * 表现为「点新建后还能看到上一个会话的成果」。
 *
 * 用法：node scripts/verify_isolation.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9347
const API = 'http://127.0.0.1:8000'
const APP = 'http://127.0.0.1:5173'

let failures = 0
const check = (n, c, e = '') => {
  console.log(`  ${c ? 'OK  ' : 'FAIL'} ${n}${e ? ` (${e})` : ''}`)
  if (!c) failures++
}

const apiJson = async (p, init) =>
  (
    await fetch(`${API}${p}`, {
      headers: { 'Content-Type': 'application/json' },
      ...init,
    })
  ).json()

async function main() {
  // 造两条已完成的 run（skip_clarify 省时间）
  const q1 = '隔离测试 A：什么是向量数据库'
  const q2 = '隔离测试 B：什么是倒排索引'
  const a = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({ question: q1, skip_clarify: true }),
  })
  const b = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({ question: q2, skip_clarify: true }),
  })
  console.log(`created: A=${a.id} B=${b.id}`)

  const chrome = spawn(
    CHROME,
    [
      '--headless=new',
      '--disable-gpu',
      `--remote-debugging-port=${PORT}`,
      '--window-size=1500,950',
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
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data)
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id)
      pending.delete(m.id)
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result)
    }
  }

  await send('Page.enable')
  await send('Runtime.enable')
  await send('Page.navigate', { url: APP })
  await sleep(7000)

  const ev = async (x) =>
    (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }))
      .result?.value

  // 读 store 快照：比抠 DOM 文本可靠
  const snapshot = () =>
    ev(`(() => {
      const s = window.__dshStore.getState();
      return {
        activeRunId: s.activeRunId,
        hasDetail: !!s.detail,
        detailQuestion: s.detail?.question ?? null,
        sources: (s.sources || []).length,
        memory: (s.memory || []).length,
        plan: s.plan ? JSON.stringify(s.plan).slice(0, 80) : null,
        reportBlocks: (s.reportBlocks || []).length,
        reportVersion: s.reportVersion,
        liveSources: (s.live?.sources || []).length,
        liveCards: (s.live?.cards || []).length,
      };
    })()`)

  console.log('\n' + '='.repeat(58))
  console.log('1. 选中会话 A，应加载出 A 的产物')
  console.log('='.repeat(58))

  await ev(`window.__dshStore.getState().selectRun('${a.id}')`)
  await sleep(4000)
  const sa = await snapshot()
  console.log('   ', JSON.stringify(sa))
  check('activeRunId = A', sa.activeRunId === a.id)
  check('detail 已加载', sa.hasDetail === true)
  check('detail 是 A 的问题', String(sa.detailQuestion).includes('向量数据库'), sa.detailQuestion)

  console.log('\n' + '='.repeat(58))
  console.log('2. 点「新建对话」，所有产物必须清空')
  console.log('='.repeat(58))

  await ev(`window.__dshStore.getState().startNewRun()`)
  await sleep(1200)
  const sn = await snapshot()
  console.log('   ', JSON.stringify(sn))
  check('activeRunId 置空', sn.activeRunId === null)
  check('detail 清空', sn.hasDetail === false)
  check('sources 清空', sn.sources === 0, `sources=${sn.sources}`)
  check('memory 清空', sn.memory === 0, `memory=${sn.memory}`)
  check('plan 清空', sn.plan === null, String(sn.plan))
  check('reportBlocks 清空', sn.reportBlocks === 0, `blocks=${sn.reportBlocks}`)
  check('live.sources 清空', sn.liveSources === 0)
  check('live.cards 清空', sn.liveCards === 0)

  console.log('\n' + '='.repeat(58))
  console.log('3. 再切到会话 B，只应看到 B 的内容')
  console.log('='.repeat(58))

  await ev(`window.__dshStore.getState().selectRun('${b.id}')`)
  await sleep(4000)
  const sb = await snapshot()
  console.log('   ', JSON.stringify(sb))
  check('activeRunId = B', sb.activeRunId === b.id)
  check('detail 是 B 的问题', String(sb.detailQuestion).includes('倒排索引'), sb.detailQuestion)
  check('未残留 A 的问题', !String(sb.detailQuestion).includes('向量数据库'))

  console.log('\n' + '='.repeat(58))
  console.log('4. 快速切换 A→B，慢响应不得串台')
  console.log('='.repeat(58))

  await ev(`(() => {
    const s = window.__dshStore.getState();
    s.selectRun('${a.id}');
    setTimeout(() => window.__dshStore.getState().selectRun('${b.id}'), 30);
    return true;
  })()`)
  await sleep(5000)
  const sc = await snapshot()
  console.log('   ', JSON.stringify(sc))
  check('最终停在 B', sc.activeRunId === b.id)
  check('内容是 B 而非 A', !String(sc.detailQuestion).includes('向量数据库'), sc.detailQuestion)

  console.log('\n' + '='.repeat(58))
  console.log(failures === 0 ? '✅ 会话隔离通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(58))

  // 清理
  await apiJson(`/runs/${a.id}`, { method: 'DELETE' }).catch(() => {})
  await apiJson(`/runs/${b.id}`, { method: 'DELETE' }).catch(() => {})

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
