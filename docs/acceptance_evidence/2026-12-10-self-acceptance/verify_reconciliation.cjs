/* 独立验收整改复验：真实 Chrome 点击总览下钻，抓取请求与卡片/明细笔数对照。
 * 隔离账本 + 隔离端口 8012/5178/9225；截图仅取事件合约区域。
 */
const fs = require('node:fs')
const path = require('node:path')
const { spawn, execFileSync } = require('node:child_process')

const ROOT = 'E:/code/python/lh_demo_platform'
const FRONTEND = path.join(ROOT, 'frontend')
const BACKEND = path.join(ROOT, 'backend')
const EVIDENCE = path.join(ROOT, 'docs/acceptance_evidence/2026-12-10-self-acceptance')
const PY = 'C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe'
const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const VITE_CONFIG = path.join(FRONTEND, 'vite.reconcile.config.mjs')
const VITE_URL = 'http://127.0.0.1:5178/'
const CDP_PORT = 9225
const CHECKS = []
const NETWORK = []
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const stamp = () => new Date().toISOString()

function record(id, status, detail, evidence = {}) {
  CHECKS.push({ id, status, detail, at: stamp(), evidence })
  console.log(`${status} ${id} ${detail || ''}`)
}
function dump() {
  fs.writeFileSync(path.join(EVIDENCE, 'reconciliation_browser_results.json'), JSON.stringify({
    generated_at: stamp(),
    target: { vite: VITE_URL, backend: 'http://127.0.0.1:8012', chrome: CHROME },
    checks: CHECKS, network: NETWORK,
  }, null, 2), 'utf8')
}
async function waitHttp(url, timeout = 30000) {
  const end = Date.now() + timeout
  while (Date.now() < end) {
    try { const r = await fetch(url, { signal: AbortSignal.timeout(1000) }); if (r.ok || r.status === 401) return r.status } catch {}
    await sleep(200)
  }
  throw new Error(`waitHttp timeout: ${url}`)
}
function spawnLogged(command, args, options, logName) {
  const log = fs.openSync(path.join(EVIDENCE, logName), 'a')
  const proc = spawn(command, args, { ...options, stdio: ['ignore', log, log] })
  proc._logFd = log
  return proc
}
function stopProc(proc) {
  if (!proc || proc.exitCode != null) return
  try { proc.kill('SIGTERM') } catch {}
  setTimeout(() => {
    if (proc.exitCode == null) { try { execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' }) } catch {} }
    try { fs.closeSync(proc._logFd) } catch {}
  }, 800)
}
function startBackend() {
  const db = path.join(EVIDENCE, 'browser_reconcile.sqlite3')
  try { fs.unlinkSync(db) } catch {}
  execFileSync(PY, [path.join(EVIDENCE, 'seed_browser_evidence.py'), db, 'reconcile'], { stdio: 'inherit' })
  const env = { ...process.env,
    BINANCE_EVENT_DB: db, BINANCE_EVENT_SAMPLER: '0',
    BINANCE_DIAG_RELIABLE_FROM: new Date(Date.now() - 3 * 3600_000).toISOString(),
    OLLAMA_BASE_URL: 'http://127.0.0.1:1', PYTHONPATH: BACKEND,
  }
  return spawnLogged(PY, ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', '8012'],
                     { cwd: BACKEND, env }, 'reconcile_backend.log')
}

class CDP {
  constructor(ws) {
    this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = []
    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(event.data)
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id)
        this.pending.delete(msg.id)
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result)
      } else if (msg.method) { for (const h of this.handlers) h(msg) }
    })
  }
  on(h) { this.handlers.push(h) }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); reject(new Error(`CDP timeout ${method}`)) } }, 30000)
    })
  }
  async evaluate(expression) {
    const result = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text)
    return result.result.value
  }
  async waitFor(expression, timeout = 20000) {
    const end = Date.now() + timeout
    while (Date.now() < end) {
      try { if (await this.evaluate(expression)) return true } catch {}
      await sleep(150)
    }
    throw new Error(`waitFor timeout: ${expression}`)
  }
  async clickSelector(selector) {
    const point = await this.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)})
      if (!el || !el.getClientRects().length) return null
      el.scrollIntoView({ block: 'center' })
      const r = el.getBoundingClientRect()
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.textContent.trim() }
    })()`)
    if (!point) throw new Error(`clickSelector not found: ${selector}`)
    await this.mouse(point.x, point.y)
    return point
  }
  async clickText(text, selector = 'button') {
    const point = await this.evaluate(`(() => {
      const el = [...document.querySelectorAll(${JSON.stringify(selector)})]
        .find((x) => x.textContent.trim().includes(${JSON.stringify(text)}) && x.getClientRects().length)
      if (!el) return null
      el.scrollIntoView({ block: 'center' })
      const r = el.getBoundingClientRect()
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.textContent.trim() }
    })()`)
    if (!point) throw new Error(`clickText not found: ${text}`)
    await this.mouse(point.x, point.y)
    return point
  }
  async mouse(x, y) {
    await this.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y })
    await this.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1, buttons: 1 })
    await this.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1, buttons: 0 })
  }
  async screenshot(name, selector) {
    const clip = await this.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)})
      if (!el) return null
      el.scrollIntoView({ block: 'start' })
      const r = el.getBoundingClientRect()
      return { x: Math.max(0, r.left), y: Math.max(0, r.top),
               width: Math.min(innerWidth, r.width), height: Math.min(innerHeight, r.height), scale: 1 }
    })()`)
    if (!clip) throw new Error(`screenshot selector not found: ${selector}`)
    const result = await this.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false, clip })
    const file = path.join(EVIDENCE, name)
    fs.writeFileSync(file, Buffer.from(result.data, 'base64'))
    return path.relative(EVIDENCE, file)
  }
  async fetchJson(url) {
    return this.evaluate(`fetch(${JSON.stringify(url)}, { credentials: 'same-origin' })
      .then(async (r) => ({ status: r.status, text: (await r.text()).slice(0, 30000) }))`)
  }
}

async function connectChrome() {
  const wsUrl = 'ws://127.0.0.1:9225/devtools/page/' + (await fetch('http://127.0.0.1:9225/json/list')
    .then((r) => r.json())).find((x) => x.type === 'page').id
  const ws = new WebSocket(wsUrl)
  await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, { once: true }); ws.addEventListener('error', reject, { once: true }) })
  const cdp = new CDP(ws)
  cdp.on((msg) => {
    if (msg.method === 'Network.requestWillBeSent') {
      const req = msg.params.request
      if (req.url.includes('/api/binance/event-contracts')) {
        NETWORK.push({ at: stamp(), id: msg.params.requestId, method: req.method, url: req.url })
      }
    }
    if (msg.method === 'Network.responseReceived') {
      const item = NETWORK.find((x) => x.id === msg.params.requestId)
      if (item) item.status = msg.params.response.status
    }
    if (msg.method === 'Network.loadingFinished') {
      const item = NETWORK.find((x) => x.id === msg.params.requestId)
      if (item && item.url.includes('/api/binance/event-contracts')) {
        cdp.send('Network.getResponseBody', { requestId: msg.params.requestId }).then((body) => {
          item.responseBody = body.body.slice(0, 30000)
        }).catch(() => {})
      }
    }
  })
  await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('Network.enable')
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false })
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    localStorage.setItem('dash_page', 'binance-overview');
    localStorage.setItem('bidemo_auth_v1', JSON.stringify({ selectedSystem: 'binance',
      binance: { username: '', password: '' }, exness: { username: '', password: '', server: '' }, loggedIn: false }));
  ` })
  await cdp.send('Page.navigate', { url: VITE_URL })
  await cdp.waitFor('!!document.querySelector(".event-ops")', 45000)
  await sleep(1200)
  return cdp
}
async function goto(cdp, menu, selector) {
  await cdp.clickText(menu, '.sidebar .nav-item')
  await cdp.waitFor(`!!document.querySelector(${JSON.stringify(selector)})`, 20000)
  await sleep(700)
}
function matches(part, predicate) {
  const item = [...NETWORK].reverse().find((x) => x.url.includes(part) && x.status === 200 && (!predicate || predicate(x)))
  if (!item?.responseBody) return { item, total: null }
  try { return { item, total: JSON.parse(item.responseBody).pagination?.matches ?? null } } catch { return { item, total: null } }
}
function orderRows(cdp) {
  return cdp.evaluate('(() => document.querySelectorAll(".event-orders tbody tr").length)()')
}

async function main() {
  fs.writeFileSync(VITE_CONFIG, `import { defineConfig } from 'vite'\nimport vue from '@vitejs/plugin-vue'\nexport default defineConfig({ root: ${JSON.stringify(FRONTEND).replace(/\\/g, '/')}, plugins: [vue()], server: { host: '127.0.0.1', port: 5178, strictPort: true, proxy: { '/api': { target: 'http://127.0.0.1:8012', changeOrigin: true }, '/ws': { target: 'ws://127.0.0.1:8012', ws: true, changeOrigin: true } } } })\n`, 'utf8')
  let backend, vite, chrome
  try {
    backend = startBackend()
    await waitHttp('http://127.0.0.1:8012/api/health')
    vite = spawnLogged(process.execPath, [path.join(FRONTEND, 'node_modules/vite/bin/vite.js'),
      '--config', VITE_CONFIG, '--host', '127.0.0.1', '--port', '5178'], { cwd: FRONTEND }, 'reconcile_vite.log')
    await waitHttp(VITE_URL)
    chrome = spawnLogged(CHROME, ['--headless=new', `--remote-debugging-port=${CDP_PORT}`,
      `--remote-allow-origins=*`, `--user-data-dir=${path.join(EVIDENCE, 'reconcile-chrome-profile')}`,
      '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--window-size=1440,1000', 'about:blank'],
      { cwd: EVIDENCE }, 'reconcile_chrome.log')
    await waitHttp(`http://127.0.0.1:${CDP_PORT}/json/version`)
    const cdp = await connectChrome()

    const opsResp = await cdp.fetchJson('/api/binance/event-contracts/operations')
    const ops = JSON.parse(opsResp.text)
    const card = {
      btc_settled: ops.symbols.BTCUSDT.settled,
      btc_hold: ops.symbols.BTCUSDT.hold,
      overdue_count: ops.settlement.overdue_count,
      as_of_ms: ops.as_of_ms, utc_day_start_ms: ops.utc_day_start_ms,
    }
    record('对账样本加载', opsResp.status === 200 ? 'PASS' : 'FAIL', JSON.stringify(card),
      { screenshot: await cdp.screenshot('reconcile_overview.png', '.event-ops') })

    // 1) 策略结算下钻：点击 BTC 今日结算卡按钮
    const settledBtn = '.event-ops .ui-table tbody tr:first-child td:last-child button'
    const clicked = await cdp.clickSelector(settledBtn)
    await cdp.waitFor('!!document.querySelector(".event-orders")', 20000)
    await sleep(900)
    const s = matches('/api/binance/event-contracts?', (x) => x.url.includes('time_field=settled') && x.url.includes('source=strategy'))
    const sRows = await orderRows(cdp)
    const sUrl = new URL(s.item?.url || VITE_URL)
    record('A06 策略结算下钻请求与笔数', s.total === card.btc_settled && s.total === 1 && sRows === 1 ? 'PASS' : 'FAIL',
      `card=${card.btc_settled} detail=${s.total} rows=${sRows}`,
      { card, detail_matches: s.total, rows: sRows, request_url: s.item?.url,
        query: Object.fromEntries(sUrl.searchParams),
        screenshot: await cdp.screenshot('reconcile_settled_drilldown.png', '.events') })

    // 2) 跨日积压下钻：回到总览点击「待结算明细」
    await goto(cdp, '总览', '.event-ops')
    await cdp.clickText('待结算明细', '.event-ops button')
    await cdp.waitFor('!!document.querySelector(".event-orders")', 20000)
    await sleep(900)
    const o = matches('/api/binance/event-contracts?', (x) => x.url.includes('overdue_only=true'))
    const oRows = await orderRows(cdp)
    const oUrl = new URL(o.item?.url || VITE_URL)
    const hasFrom = oUrl.searchParams.has('from_ms') && oUrl.searchParams.get('from_ms') !== 'null'
    const oText = await cdp.evaluate('document.body.innerText')
    const oDiag = await cdp.evaluate(`(() => ({
      checkbox: document.querySelector('.events input[type=checkbox]')?.checked,
      checkboxAll: [...document.querySelectorAll('input[type=checkbox]')].map((x) => x.checked),
      notices: [...document.querySelectorAll('.notice')].map((x) => x.textContent.trim()),
      bodyHasRefresh: document.body.innerText.includes('刷新时刻'),
    }))()`)
    const refreshLine = (oText.split('\n').filter((x) => x.includes('刷新时刻')) || [])[0] || ''
    record('A06 跨日积压下钻请求与笔数', o.total === card.overdue_count && o.total === 2 && oRows === 2 && !hasFrom
      && refreshLine.includes('待结算列表刷新时刻') ? 'PASS' : 'FAIL',
      `card=${card.overdue_count} detail=${o.total} rows=${oRows} from_ms=${hasFrom} refresh="${refreshLine}"`,
      { card, detail_matches: o.total, rows: oRows, request_url: o.item?.url,
        query: Object.fromEntries(oUrl.searchParams), has_from_ms: hasFrom,
        refresh_line: refreshLine, overdue_checkbox: oDiag.checkbox,
        checkbox_all: oDiag.checkboxAll, notices: oDiag.notices,
        body_has_refresh: oDiag.bodyHasRefresh,
        events_text_head: oText.slice(0, 600),
        screenshot: await cdp.screenshot('reconcile_overdue_drilldown.png', '.events') })

    // 3) 决策边界下钻：回到总览点击 BTC 观望卡
    await goto(cdp, '总览', '.event-ops')
    const holdBtn = '.event-ops .ui-table tbody tr:first-child td:nth-child(5) button'
    await cdp.clickSelector(holdBtn)
    await cdp.waitFor('!!document.querySelector(".decision-panel")', 20000)
    await sleep(900)
    const d = matches('/api/binance/event-contracts/decisions?', (x) => x.url.includes('result=hold'))
    const dUrl = new URL(d.item?.url || VITE_URL)
    record('A07 决策下钻同口径', d.total === card.btc_hold && d.total === 3 ? 'PASS' : 'FAIL',
      `card=${card.btc_hold} detail=${d.total}`,
      { card, detail_matches: d.total, request_url: d.item?.url, query: Object.fromEntries(dUrl.searchParams),
        screenshot: await cdp.screenshot('reconcile_decision_drilldown.png', '.events') })
  } catch (error) {
    record('对账浏览器取证执行', 'FAIL', String(error && error.stack || error))
  } finally {
    dump()
    stopProc(chrome); stopProc(vite); stopProc(backend)
    try { fs.unlinkSync(VITE_CONFIG) } catch {}
    await sleep(1200)
    const failed = CHECKS.filter((x) => x.status === 'FAIL')
    console.log(`\nRECONCILE BROWSER: ${CHECKS.filter((x) => x.status === 'PASS').length}/${CHECKS.length} PASS`)
    if (failed.length) console.log('FAILED:', failed.map((x) => x.id).join('；'))
    if (failed.length) process.exitCode = 1
  }
}
main()
