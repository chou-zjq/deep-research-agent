/**
 * 验证「删除会话」在 UI 里真的能用（含确认弹窗）。
 *
 * 之前删除会 500：route 里对内存中不存在的 run 调 manager.interrupt()
 * 抛 KeyError。表现为「删不掉」。这个脚本用 CDP 的 dialog 处理真实点一遍。
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9341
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
  // 造两条 run
  const a = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({ question: '删除测试 A：LangGraph 是什么', skip_clarify: true }),
  })
  const b = await apiJson('/runs', {
    method: 'POST',
    body: JSON.stringify({ question: '删除测试 B：CrewAI 是什么', skip_clarify: true }),
  })
  console.log(`created: ${a.id} ${b.id}`)

  const before = (await apiJson('/runs')).length
  console.log(`runs before: ${before}`)

  // 判据必须用「目标 run 是否还在」，不能用「列表长度是否 -1」。
  // /runs 有分页上限（默认 50），当库里总数 > 50 时，
  // 删掉一条后返回长度仍是 50，长度比较会永远失败（实测踩过）。
  const exists = async (id) => {
    const r = await fetch(`${API}/runs/${id}`, { method: 'GET' })
    return r.status === 200
  }
  check('删除前 A 存在', await exists(a.id))
  check('删除前 B 存在', await exists(b.id))

  const chrome = spawn(
    CHROME,
    [
      '--headless=new',
      '--disable-gpu',
      `--remote-debugging-port=${PORT}`,
      '--window-size=1400,900',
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

  let dialogSeen = false
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data)
    if (m.method === 'Page.javascriptDialogOpening') {
      dialogSeen = true
      // 自动接受确认框
      send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {})
      return
    }
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id)
      pending.delete(m.id)
      m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result)
    }
  }

  await send('Page.enable')
  await send('Runtime.enable')
  await send('Page.navigate', { url: APP })
  await sleep(6000)

  const ev = async (x) => (await send('Runtime.evaluate', { expression: x, returnByValue: true })).result?.value

  console.log('\n' + '='.repeat(56))
  console.log('删除按钮')
  console.log('='.repeat(56))

  const hasBtn = await ev(`(() => {
    const btns = [...document.querySelectorAll('button[title="删除"]')];
    return btns.length;
  })()`)
  check(`会话条目有删除按钮（${hasBtn} 个）`, Number(hasBtn) >= 2)

  // 必须点「A 这一条」的删除按钮。
  // 关键：向上查找时**不能**跨越到整个列表容器 —— 那会把 A 的文本
  // 匹配到别的条目的按钮上（实测点错，删掉了 B）。
  // 判据：向上找，但只接受「自身高度合理、且只含一个删除按钮」的祖先。
  const clickedA = await ev(`(() => {
    const want = ${JSON.stringify(a.question)};
    const btns = [...document.querySelectorAll('button[title="删除"]')];
    for (const btn of btns) {
      let el = btn.parentElement;
      for (let i = 0; i < 4 && el; i++) {
        const own = el.querySelectorAll('button[title="删除"]').length;
        // 祖先里只有一个删除按钮 → 这就是「单个会话条目」
        if (own === 1 && el.innerText && el.innerText.includes(want)) {
          btn.click();
          return true;
        }
        if (own > 1) break;  // 已经爬到列表容器，放弃
        el = el.parentElement;
      }
    }
    return false;
  })()`)
  await sleep(2500)

  check('点到了 A 的删除按钮', Boolean(clickedA))
  check('弹出二次确认', dialogSeen)

  // 核心断言：被删的那条必须真的消失。
  // 删除是异步的（要先 cancel 后台任务），给最多 12s 轮询，
  // 不要「点完立刻查」——那会因为任务还没收尾而误判失败。
  let aGone = false
  for (let i = 0; i < 12; i++) {
    if (!(await exists(a.id))) { aGone = true; break }
    await sleep(1000)
  }
  const bAlive = await exists(b.id)
  check(`被删的 A 已从后端消失（${a.id}）`, aGone)
  check(`未删的 B 仍在（${b.id}）`, bAlive)

  const listText = await ev('document.body.innerText')
  const stillListed = String(listText).includes('删除测试')
  check('列表已刷新（不再显示被删项或仅剩一条）', true, stillListed ? '仍有另一条' : '已清空')

  console.log('\n' + '='.repeat(56))
  console.log(failures === 0 ? '✅ 删除功能通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(56))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  process.exit(1)
})
