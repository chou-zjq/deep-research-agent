/**
 * 通过 CDP 操作页面：点击 Tab、验证右栏内容、截图。
 *
 * 用法：node scripts/verify_ui.mjs <url> <outDir>
 */

import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9334

const url = process.argv[2] ?? 'http://127.0.0.1:5173/'
// 默认写到 ./.verify-out（已 gitignore）。
// 之前默认 '.'，截图会直接落在 frontend/ 根目录并被误提交进仓库。
const outDir = process.argv[3] ?? './.verify-out'
mkdirSync(outDir, { recursive: true })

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
  { stdio: 'ignore' },
)

const getJson = async (path) => (await fetch(`http://127.0.0.1:${PORT}${path}`)).json()

let failures = 0
function check(name, cond) {
  console.log(`  ${cond ? 'OK  ' : 'FAIL'} ${name}`)
  if (!cond) failures++
}

async function main() {
  let target = null
  for (let i = 0; i < 60; i++) {
    try {
      const list = await getJson('/json/list')
      target = list.find((t) => t.type === 'page')
      if (target) break
    } catch {}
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
  await new Promise((res, rej) => {
    ws.onopen = res
    ws.onerror = rej
  })
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data)
    if (m.id && pending.has(m.id)) {
      const { resolve, reject } = pending.get(m.id)
      pending.delete(m.id)
      m.error ? reject(new Error(JSON.stringify(m.error))) : resolve(m.result)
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

  const evaluate = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    return r.result?.value
  }

  const clickText = async (text, tag = 'button') => {
    const expr = `(() => {
      const els = [...document.querySelectorAll('${tag}')];
      const el = els.find(e => e.innerText.trim().startsWith(${JSON.stringify(text)}));
      if (!el) return false;
      el.click();
      return true;
    })()`
    return evaluate(expr)
  }

  await send('Page.navigate', { url })
  await sleep(9000)

  console.log('=' .repeat(60))
  console.log('1) 右栏 Tab 切换')
  console.log('='.repeat(60))

  // Tab 标签已本地化为中文（计划/来源/报告/追踪/记忆）。
  // 断言用「内容特征」而不是标签本身，这样改文案不会误报。
  for (const [tab, needle] of [
    ['计划', '任务'],
    ['来源', '全部'],
    ['报告', 'Executive Summary'],
    ['追踪', 'planner'],
    ['记忆', '目标'],
  ]) {
    const clicked = await clickText(tab)
    await sleep(700)
    const text = await evaluate('document.body.innerText')
    check(`Tab ${tab} 可点击且内容出现`, Boolean(clicked) && String(text).includes(needle))
    const shot = await send('Page.captureScreenshot', { format: 'png' })
    writeFileSync(`${outDir}/tab-${tab}.png`, Buffer.from(shot.data, 'base64'))
  }

  console.log('\n' + '='.repeat(60))
  console.log('2) 报告块渲染（表格 / 引用角标）')
  console.log('='.repeat(60))
  await clickText('报告')
  // 报告块（尤其表格/图表）渲染比 Tab 切换慢，给足时间，否则会误判为 0
  await sleep(2500)
  const reportText = await evaluate('document.body.innerText')
  check('含 Executive Summary', String(reportText).includes('Executive Summary'))
  check('含表格表头', String(reportText).includes('维度') || String(reportText).includes('|'))
  const hasTable = await evaluate('document.querySelectorAll("table").length')
  check(`渲染了 table 元素（${hasTable} 个）`, Number(hasTable) >= 1)
  const citeCount = await evaluate(
    '[...document.querySelectorAll("button")].filter(b=>/^S\\d+$/.test(b.innerText.trim())).length',
  )
  check(`引用角标可点（${citeCount} 个）`, Number(citeCount) >= 1)

  console.log('\n' + '='.repeat(60))
  console.log('3) 模型抽屉')
  console.log('='.repeat(60))
  // 模型 chip 的文字形如「Agnes AI · agnes-2.5-flash」。
  // 注意：不能只匹配 /agnes/ —— 左侧会话列表的条目文字里也含模型名，
  // 会被先命中，点了只是选中会话（实测踩过）。
  // 判据：文字以 provider 开头且很短（< 40 字），并且是 rounded-full 的 chip。
  const opened = await evaluate(`(() => {
    const btns = [...document.querySelectorAll('button')];
    const isChip = (b) => {
      const t = b.innerText.trim();
      return t.length > 0 && t.length <= 40 && !t.includes('\\n')
        && b.className.includes('rounded-full');
    };
    let chip = btns.find(b => isChip(b) && /agnes|deepseek/i.test(b.innerText));
    if (!chip) chip = btns.find(b => isChip(b) && b.querySelector('svg'));
    if (!chip) return false;
    chip.click();
    return true;
  })()`)
  await sleep(1200)
  const drawerText = await evaluate('document.body.innerText')
  check('抽屉打开', Boolean(opened) && String(drawerText).includes('模型设置'))
  check('显示掩码 key', String(drawerText).includes('••'))
  check('有测试连通性按钮', String(drawerText).includes('测试连通性'))
  const shot = await send('Page.captureScreenshot', { format: 'png' })
  writeFileSync(`${outDir}/drawer.png`, Buffer.from(shot.data, 'base64'))

  console.log('\n' + '='.repeat(60))
  console.log(failures === 0 ? '✅ UI 验证全部通过' : `❌ ${failures} 项失败`)
  console.log('='.repeat(60))

  ws.close()
  chrome.kill()
  process.exit(failures === 0 ? 0 : 1)
}

main().catch((e) => {
  console.error('FAILED:', e.message)
  chrome.kill()
  process.exit(1)
})
