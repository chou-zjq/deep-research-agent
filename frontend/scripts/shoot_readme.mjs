/**
 * 依次切到 plan/sources/report 各拍一张，并打印每张截图的大小与右栏文本，
 * 确认三张图内容确实不同（而不是都停在同一个默认 Tab）。
 *
 * 用法：node scripts/shoot_readme.mjs 的修正版，见下。
 */

import { spawn } from 'node:child_process'
import { mkdirSync, writeFileSync, statSync } from 'node:fs'
import { setTimeout as sleep } from 'node:timers/promises'

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
const PORT = 9361
const APP = 'http://127.0.0.1:5173/'
const API = 'http://127.0.0.1:8000'
const OUT = process.argv[3] ?? '../docs/screenshots'

mkdirSync(OUT, { recursive: true })

async function pickRun() {
  const runs = await (await fetch(`${API}/runs`)).json()
  const best = runs.find((r) => r.id === 'r_fb4721773d7b')
  return (best ?? runs.find((r) => r.status === 'completed')).id
}

const chrome = spawn(CHROME, [
  '--headless=new', '--disable-gpu', '--hide-scrollbars',
  '--no-first-run', '--no-default-browser-check',
  `--remote-debugging-port=${PORT}`, '--window-size=1600,1000', 'about:blank',
], { stdio: 'ignore' })

const getJson = async (p) => (await fetch(`http://127.0.0.1:${PORT}${p}`)).json()

async function main() {
  const runId = await pickRun()
  console.log(`runId = ${runId}`)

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
  await sleep(8000)

  const ev = async (x) =>
    (await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }))
      .result?.value

  await ev(`window.__dshStore.getState().selectRun('${runId}')`)
  await sleep(5000)
  await ev(`window.__dshStore.getState().setArtifactOpen(true)`)
  await sleep(800)

  const tabs = [
    ['plan', 'readme-1-plan.png'],
    ['report', 'readme-2-report.png'],
    ['sources', 'readme-3-sources.png'],
  ]

  for (const [tab, file] of tabs) {
    await ev(`window.__dshStore.getState().setArtifactTab('${tab}')`)
    await sleep(2200)
    const s = await send('Page.captureScreenshot', { format: 'png' })
    writeFileSync(`${OUT}/${file}`, Buffer.from(s.data, 'base64'))
    const size = statSync(`${OUT}/${file}`).size
    // 右栏文本用于确认内容确实换了
    const panelText = await ev(`(() => {
      const s = window.__dshStore.getState();
      return JSON.stringify({
        tab: s.artifactTab,
        blocks: (s.reportBlocks||[]).length,
        sources: (s.sources||[]).length,
        hasPlan: !!s.plan,
      });
    })()`)
    console.log(`  ${file}  ${size} bytes  ${panelText}`)
  }

  ws.close()
  chrome.kill()
}

main().catch((e) => { console.error('FAILED:', e.message); chrome.kill(); process.exit(1) })
  .finally(() => setTimeout(() => process.exit(0), 300))
