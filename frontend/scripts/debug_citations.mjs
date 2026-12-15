/**
 * 诊断「引用角标不可点」：查当前加载的是哪个 run、报告正文里有没有 [Sx] 标记。
 *
 * 用法：node scripts/debug_citations.mjs
 */

import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9351
const APP = 'http://127.0.0.1:5173'

const chrome = spawn(
  CHROME,
  ['--headless=new', '--disable-gpu', `--remote-debugging-port=${PORT}`, '--window-size=1600,1000', 'about:blank'],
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
await sleep(9000)

const ev = async (x) =>
  (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }))
    .result?.value

console.log('activeRunId =', await ev('window.__dshStore.getState().activeRunId'))
console.log('reportVersion =', await ev('window.__dshStore.getState().reportVersion'))
const blocks = await ev(`(() => {
  const b = window.__dshStore.getState().reportBlocks || [];
  return { count: b.length, types: b.map(x => x.type) };
})()`)
console.log('blocks =', JSON.stringify(blocks))

const inline = await ev(`(() => {
  const b = window.__dshStore.getState().reportBlocks || [];
  const texts = b.filter(x => x.type === 'paragraph' || x.type === 'bullet_list')
    .map(x => x.text || (x.items||[]).join(' '));
  const joined = texts.join(' ');
  const m = joined.match(/\\[S\\d+\\]/g) || [];
  return { hasInlineCite: m.length, sample: joined.slice(0, 200), withRefs: b.filter(x=>x.source_refs&&x.source_refs.length).length };
})()`)
console.log('inline =', JSON.stringify(inline))

// 点 Report Tab 再看 DOM
const clicked = await ev(`(() => {
  const el = [...document.querySelectorAll('button')].find(e => e.innerText.trim().startsWith('Report'));
  if (el) el.click();
  return !!el;
})()`)
console.log('clicked Report tab =', clicked)
await sleep(2500)

const dom = await ev(`(() => {
  const btns = [...document.querySelectorAll('button')];
  const cite = btns.filter(b => /^S\\d+$/.test(b.innerText.trim()));
  return { totalButtons: btns.length, citeButtons: cite.length,
           firstTexts: btns.slice(0,15).map(b=>b.innerText.trim()).filter(Boolean) };
})()`)
console.log('dom =', JSON.stringify(dom))

ws.close()
chrome.kill()
