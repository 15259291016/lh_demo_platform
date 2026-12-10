/* Binance 事件合约运营一期浏览器自测（CDP 真实点击）。
 * 所有数据来自隔离账本；截图仅取事件合约区域，避免真实账户资产/密钥入证据。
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
const VITE_CONFIG = path.join(FRONTEND, 'vite.selfaccept.config.mjs')
const VITE_URL = 'http://127.0.0.1:5177/'
const CDP_PORT = 9224
const CHECKS = []
const NETWORK = []

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const stamp = () => new Date().toISOString()

function record(id, status, detail, evidence = {}) {
  CHECKS.push({ id, status, detail, at: stamp(), evidence })
  console.log(`${status} ${id} ${detail || ''}`)
}

function dump() {
  fs.writeFileSync(path.join(EVIDENCE, 'browser_results.json'), JSON.stringify({
    generated_at: stamp(),
    target: { vite: VITE_URL, backend: 'http://127.0.0.1:8011', chrome: CHROME },
    checks: CHECKS,
    network: NETWORK,
  }, null, 2), 'utf8')
}

async function waitHttp(url, timeout = 30000) {
  const end = Date.now() + timeout
  while (Date.now() < end) {
    try {
      const r = await fetch(url, { signal: AbortSignal.timeout(1000) })
      if (r.ok || r.status === 401) return r.status
    } catch {}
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
    if (proc.exitCode == null) {
      try { execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], { stdio: 'ignore' }) } catch {}
    }
    try { fs.closeSync(proc._logFd) } catch {}
  }, 800)
}

function startBackend(scenario) {
  const db = path.join(EVIDENCE, `browser_${scenario}.sqlite3`)
  try { fs.unlinkSync(db) } catch {}
  execFileSync(PY, [path.join(EVIDENCE, 'seed_browser_evidence.py'), db, scenario], { stdio: 'inherit' })
  const env = { ...process.env,
    BINANCE_EVENT_DB: db,
    BINANCE_EVENT_SAMPLER: '0',
    BINANCE_DIAG_RELIABLE_FROM: new Date(Date.now() - 3 * 3600_000).toISOString(),
    OLLAMA_BASE_URL: 'http://127.0.0.1:1',
    PYTHONPATH: BACKEND,
  }
  return spawnLogged(PY, ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', '8011'],
                     { cwd: BACKEND, env }, `backend_${scenario}.log`)
}

class CDP {
  constructor(ws) {
    this.ws = ws
    this.id = 0
    this.pending = new Map()
    this.handlers = []
    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(event.data)
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id)
        this.pending.delete(msg.id)
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result)
      } else if (msg.method) {
        for (const h of this.handlers) h(msg)
      }
    })
  }
  on(handler) { this.handlers.push(handler) }
  send(method, params = {}) {
    const id = ++this.id
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
      setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id)
          reject(new Error(`CDP timeout ${method}`))
        }
      }, 30000)
    })
  }
  async evaluate(expression) {
    const result = await this.send('Runtime.evaluate', {
      expression, awaitPromise: true, returnByValue: true,
    })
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
  async clickSelector(selector) {
    const point = await this.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)})
      if (!el) return null
      el.scrollIntoView({ block: 'center' })
      const r = el.getBoundingClientRect()
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.textContent.trim() }
    })()`)
    if (!point) throw new Error(`clickSelector not found: ${selector}`)
    await this.mouse(point.x, point.y)
    return point
  }
  async mouse(x, y) {
    await this.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y })
    await this.send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1, buttons: 1 })
    await this.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1, buttons: 0 })
  }
  async setInput(selector, value) {
    return this.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)})
      if (!el) return false
      const setter = Object.getOwnPropertyDescriptor(el.constructor.prototype, 'value').set
      setter.call(el, ${JSON.stringify(String(value))})
      el.dispatchEvent(new Event('input', { bubbles: true }))
      el.dispatchEvent(new Event('change', { bubbles: true }))
      return true
    })()`)
  }
  async screenshot(name, selector, full = false) {
    let clip
    if (!full) {
      clip = await this.evaluate(`(() => {
        const el = document.querySelector(${JSON.stringify(selector)})
        if (!el) return null
        el.scrollIntoView({ block: 'start' })
        const r = el.getBoundingClientRect()
        return { x: Math.max(0, r.left), y: Math.max(0, r.top),
                 width: Math.min(innerWidth, r.width), height: Math.min(innerHeight, r.height), scale: 1 }
      })()`)
      if (!clip) throw new Error(`screenshot selector not found: ${selector}`)
    }
    const result = await this.send('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: false, ...(clip ? { clip } : {}),
    })
    const file = path.join(EVIDENCE, name)
    fs.writeFileSync(file, Buffer.from(result.data, 'base64'))
    return path.relative(EVIDENCE, file)
  }
  async fetchJson(url) {
    return this.evaluate(`fetch(${JSON.stringify(url)}, { credentials: 'same-origin' })
      .then(async (r) => ({ status: r.status, text: (await r.text()).slice(0, 30000) }))`)
  }
  async reload() {
    await this.send('Page.reload', { ignoreCache: true })
    await sleep(1200)
    await this.waitFor('document.readyState === "complete"', 30000)
  }
}

async function connectChrome() {
  const wsUrl = 'ws://127.0.0.1:9224/devtools/page/' + (await fetch('http://127.0.0.1:9224/json/list')
    .then((r) => r.json())).find((x) => x.type === 'page').id
  const ws = new WebSocket(wsUrl)
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true })
    ws.addEventListener('error', reject, { once: true })
  })
  const cdp = new CDP(ws)
  cdp.on((msg) => {
    if (msg.method === 'Page.javascriptDialogOpening') {
      record('A08/A09 确认弹窗', 'INFO', (msg.params.message || '').split('\n')[0])
      cdp.send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {})
    }
    if (msg.method === 'Network.requestWillBeSent') {
      const req = msg.params.request
      if (req.url.includes('/api/binance/event-contracts') || req.url.includes('/api/auth')) {
        const item = { at: stamp(), id: msg.params.requestId, method: req.method, url: req.url }
        if (!req.url.includes('/auth/')) item.postData = req.postData ? req.postData.slice(0, 2000) : ''
        NETWORK.push(item)
      }
    }
    if (msg.method === 'Network.responseReceived') {
      const item = NETWORK.find((x) => x.id === msg.params.requestId)
      if (item) {
        item.status = msg.params.response.status
        item.mimeType = msg.params.response.mimeType
      }
    }
    if (msg.method === 'Network.loadingFinished') {
      const item = NETWORK.find((x) => x.id === msg.params.requestId)
      if (item && item.url.includes('/api/binance/event-contracts')) {
        cdp.send('Network.getResponseBody', { requestId: msg.params.requestId }).then((body) => {
          item.responseBody = body.body.slice(0, 20000)
        }).catch(() => {})
      }
    }
  })
  await cdp.send('Page.enable')
  await cdp.send('Runtime.enable')
  await cdp.send('Network.enable')
  await cdp.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false,
  })
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    localStorage.setItem('dash_page', 'binance-overview');
    localStorage.setItem('bidemo_auth_v1', JSON.stringify({
      selectedSystem: 'binance',
      binance: { username: '', password: '' },
      exness: { username: '', password: '', server: '' },
      loggedIn: false,
    }));
  ` })
  await cdp.send('Page.navigate', { url: VITE_URL })
  await cdp.waitFor('!!document.querySelector(".event-ops")', 45000)
  await sleep(1200)
  return cdp
}

async function goto(cdp, menuText, selector) {
  await cdp.clickText(menuText, '.sidebar .nav-item')
  await cdp.waitFor(`!!document.querySelector(${JSON.stringify(selector)})`, 20000)
  await sleep(700)
}

function netFind(part, method, status) {
  return NETWORK.find((x) => x.url.includes(part) && (!method || x.method === method)
                       && (!status || x.status === status))
}

async function scenarioOverview(cdp) {
  const ops = await cdp.fetchJson('/api/binance/event-contracts/operations')
  const data = JSON.parse(ops.text)
  record('A03/A04/A06/A07 运营卡加载', ops.status === 200 ? 'PASS' : 'FAIL',
    `status=${ops.status} 行情=${data.quotes?.BTCUSDT?.status} 积压=${data.settlement?.overdue_count}`,
    { screenshot: await cdp.screenshot('a03_a04_a06_a07_overview.png', '.event-ops') })
  const text = await cdp.evaluate('document.body.innerText')
  record('A03 总览行情不可用', data.quotes?.BTCUSDT?.status === 'unavailable' && text.includes('BTCUSDT 行情不可用') ? 'PASS' : 'FAIL',
    data.quotes?.BTCUSDT?.status)
  record('A04 五分钟积压高亮', data.settlement?.overdue_count === 2 && data.settlement?.oldest_delay_ms >= 300000 && text.includes('结算积压超过 5 分钟') ? 'PASS' : 'FAIL',
    `count=${data.settlement?.overdue_count} delay=${data.settlement?.oldest_delay_ms}`)
  record('A07 BTC 漏斗计数', [data.symbols?.BTCUSDT?.hold, data.symbols?.BTCUSDT?.directional,
    data.symbols?.BTCUSDT?.opened, data.symbols?.BTCUSDT?.blocked, data.symbols?.BTCUSDT?.failed_attempts]
    .join(',') === '2,3,1,2,1' ? 'PASS' : 'FAIL',
    JSON.stringify(data.symbols?.BTCUSDT))

  await goto(cdp, '事件合约', '.events')
  const detailText = await cdp.evaluate('document.querySelector(".events").innerText')
  record('A03 详情行情不可用', detailText.includes('行情不可用') ? 'PASS' : 'FAIL',
    '详情展示 unavailable', { screenshot: await cdp.screenshot('a03_detail_quote.png', '.events') })
  const before = JSON.parse((await cdp.fetchJson('/api/binance/event-contracts')).text).summary.total
  await cdp.clickText('模拟上涨', '.events button')
  await sleep(11000)
  const after = JSON.parse((await cdp.fetchJson('/api/binance/event-contracts')).text).summary.total
  const errText = await cdp.evaluate('document.querySelector(".events").innerText')
  record('A03 手动提交被行情失败拦截', before === after && errText.includes('模拟行情获取失败') ? 'PASS' : 'FAIL',
    `orders ${before} -> ${after}`, { screenshot: await cdp.screenshot('a03_manual_blocked.png', '.events') })
  record('A04 订单重试信息可见', detailText.includes('重试 1') || (await cdp.evaluate('document.body.innerText')).includes('重试 1') ? 'PASS' : 'FAIL',
    '到期待结算含重试次数与下次时间', { screenshot: await cdp.screenshot('a04_overdue_orders.png', '.event-orders') })

  await cdp.clickText('总览', '.sidebar .nav-item')
  await cdp.waitFor('!!document.querySelector(".event-ops .ui-table")', 20000)
  await cdp.clickSelector('.event-ops tbody tr:first-child td:nth-child(10) button')
  await cdp.waitFor('!!document.querySelector(".event-orders")', 20000)
  await sleep(900)
  const settledNet = [...NETWORK].reverse().find((x) => x.url.includes('/api/binance/event-contracts?')
    && x.url.includes('time_field=settled') && x.status === 200)
  const settledRes = settledNet?.responseBody ? JSON.parse(settledNet.responseBody) : null
  record('A06 已结算下钻同口径', !!settledNet?.url.includes('time_field=settled') && settledRes?.pagination?.matches === 1 ? 'PASS' : 'FAIL',
    `${settledNet?.url} matches=${settledRes?.pagination?.matches}`,
    { screenshot: await cdp.screenshot('a06_settled_drilldown.png', '.event-orders'), request: settledNet?.url })

  await cdp.clickText('总览', '.sidebar .nav-item')
  await cdp.waitFor('!!document.querySelector(".event-ops .ui-table")', 20000)
  await cdp.clickText('待结算明细', '.event-ops button')
  await cdp.waitFor('!!document.querySelector(".event-orders")', 20000)
  await sleep(900)
  const overdueNet = [...NETWORK].reverse().find((x) => x.url.includes('/api/binance/event-contracts?') && x.url.includes('overdue_only=true'))
  const overdueRes = overdueNet?.responseBody ? JSON.parse(overdueNet.responseBody) : null
  record('A06 待结算下钻同口径', !!overdueNet && overdueRes?.pagination?.matches === 2 ? 'PASS' : 'FAIL',
    `${overdueNet?.url} matches=${overdueRes?.pagination?.matches}`,
    { screenshot: await cdp.screenshot('a06_overdue_drilldown.png', '.event-orders'), request: overdueNet?.url })

  const buttons = [
    ['观望', 'hold', 2, '.event-ops tbody tr:first-child td:nth-child(5) button'],
    ['方向信号', 'directional', 3, '.event-ops tbody tr:first-child td:nth-child(6) button'],
    ['开仓', 'opened', 1, '.event-ops tbody tr:first-child td:nth-child(7) button'],
    ['拦截', 'blocked', 2, '.event-ops tbody tr:first-child td:nth-child(8) button'],
  ]
  for (const [label, result, expected, selector] of buttons) {
    await cdp.clickText('总览', '.sidebar .nav-item')
    await cdp.waitFor('!!document.querySelector(".event-ops .ui-table")', 20000)
    await cdp.clickSelector(selector)
    await cdp.waitFor('!!document.querySelector(".decision-panel")', 20000)
    await sleep(700)
    const net = [...NETWORK].reverse().find((x) => x.url.includes('/api/binance/event-contracts/decisions?') && x.url.includes(`result=${result}`))
    const body = net?.responseBody ? JSON.parse(net.responseBody) : null
    record(`A07 ${label}下钻`, net?.status === 200 && body?.pagination?.matches === expected ? 'PASS' : 'FAIL',
      `matches=${body?.pagination?.matches}`,
      { screenshot: await cdp.screenshot(`a07_${result}_drilldown.png`, '.decision-panel'), request: net?.url })
  }
  await cdp.clickText('总览', '.sidebar .nav-item')
  await cdp.waitFor('!!document.querySelector(".event-ops .ui-table")', 20000)
  await cdp.clickSelector('.event-ops tbody tr:first-child td:nth-child(9) button')
  await cdp.waitFor('!!document.querySelector(".diagnosis")', 20000)
  await sleep(900)
  const diagNet = [...NETWORK].reverse().find((x) => x.url.includes('/api/binance/event-contracts/diagnosis'))
  record('A07 失败入口下钻', diagNet?.status === 200 ? 'PASS' : 'FAIL', `diagnosis=${diagNet?.status}`,
    { screenshot: await cdp.screenshot('a07_failed_diagnosis.png', '.diagnosis'), request: diagNet?.url })

  const badResult = await cdp.fetchJson('/api/binance/event-contracts/decisions?result=bogus')
  const badRange = await cdp.fetchJson('/api/binance/event-contracts?from_ms=10&to_ms=1')
  record('A10 非法筛选 422', badResult.status === 422 && badRange.status === 422 ? 'PASS' : 'FAIL',
    `result=${badResult.status} range=${badRange.status}`)
  record('A10 模型离线时运营与订单可查', ops.status === 200 && before >= 0 ? 'PASS' : 'FAIL',
    'OLLAMA_BASE_URL=http://127.0.0.1:1 下 operations/orders 正常')

  await cdp.clickText('退出登录', '.sidebar .nav-item')
  await cdp.waitFor('!!document.querySelector(".login-card")', 15000)
  const afterLogout = await cdp.fetchJson('/api/binance/event-contracts/operations')
  const local = await cdp.evaluate('localStorage.getItem("bidemo_auth_v1")')
  record('A10 退出后 401', afterLogout.status === 401 && local.includes('"loggedIn":false') ? 'PASS' : 'FAIL',
    `api=${afterLogout.status} localLoggedOut=${local.includes('"loggedIn":false')}`)
}

async function scenarioReserve(cdp, scenario, label, expected) {
  await cdp.reload()
  await cdp.waitFor('!!document.querySelector(".event-ops")', 30000)
  await goto(cdp, '事件合约', '.events')
  await cdp.waitFor('!!document.querySelector(".events .form") && document.body.innerText.includes("风控状态")', 20000)
  const initial = JSON.parse((await cdp.fetchJson('/api/binance/event-contracts/strategy-risk')).text)

  if (scenario === 'reserve_ok') {
    await cdp.setInput('.events .form .form input[type="number"]', '12') // 兼容嵌套 form 样式
      .catch(() => cdp.setInput('.events form.form input[type="number"]', '12'))
    await cdp.clickText('仅保存配置', '.events button')
    await sleep(1200)
    const saveNet = [...NETWORK].reverse().find((x) => x.url.includes('/api/binance/event-contracts/strategy-risk') && x.method === 'PUT')
    const saveBody = saveNet?.responseBody ? JSON.parse(saveNet.responseBody) : null
    record('A08 保存配置不恢复', saveNet?.status === 200 && saveBody?.paused === 'consecutive_losses'
      && saveBody?.streak_reset_id === initial.streak_reset_id && !saveNet.url.includes('resume=') ? 'PASS' : 'FAIL',
      `paused=${saveBody?.paused} reset=${saveBody?.streak_reset_id}/${saveBody?.streak_reset_at}`,
      { screenshot: await cdp.screenshot('a08_save_only.png', '.events'), request: saveNet?.url, body: saveNet?.postData })

    await cdp.clickText('恢复策略', '.events button')
    await sleep(1500)
    const resumeNet = [...NETWORK].reverse().find((x) => x.url.endsWith('/api/binance/event-contracts/strategy-risk/resume'))
    const resumeBody = resumeNet?.responseBody ? JSON.parse(resumeNet.responseBody) : null
    const audit = JSON.parse((await cdp.fetchJson('/api/binance/event-contracts/risk-audit')).text)
    record('A08 显式恢复生效', resumeNet?.status === 200 && resumeBody?.paused == null
      && audit.events.some((e) => e.action === 'configure') && audit.events.some((e) => e.action === 'resume') ? 'PASS' : 'FAIL',
      `paused=${resumeBody?.paused} audits=${audit.events.length}`,
      { screenshot: await cdp.screenshot('a08_resume.png', '.events') })
    return
  }

  await cdp.clickText('恢复策略', '.events button')
  await sleep(1400)
  const resumeNet = [...NETWORK].reverse().find((x) => x.url.endsWith('/api/binance/event-contracts/strategy-risk/resume'))
  const resumeBody = resumeNet?.responseBody ? JSON.parse(resumeNet.responseBody) : {}
  const pageText = await cdp.evaluate('document.querySelector(".events").innerText')
  const ok = scenario === 'reserve_overdue'
    ? resumeNet?.status === 409 && pageText.includes('恢复被拒绝') && pageText.includes('到期未结算')
    : resumeNet?.status === 200 && resumeBody?.resume_blocked === 'daily_loss_limit' && pageText.includes('已达每日止损')
  record(`${label} 浏览器复核`, ok ? 'PASS' : 'FAIL',
    `status=${resumeNet?.status} blocked=${resumeBody?.resume_blocked || resumeBody?.detail || ''}`,
    { screenshot: await cdp.screenshot(`a09_${scenario}.png`, '.events'), request: resumeNet?.url })
}

async function narrowCheck(cdp) {
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: false })
  await cdp.reload()
  await cdp.waitFor('!!document.querySelector(".event-ops")', 30000)
  await goto(cdp, '事件合约', '.events')
  await sleep(900)
  const metrics = await cdp.evaluate(`(() => {
    const buttons = [...document.querySelectorAll('.events button')].filter((b) => b.getClientRects().length)
    const ok = buttons.length > 0 && buttons.every((b) => { const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0 })
    return { ok, count: buttons.length, scrollWidth: document.documentElement.scrollWidth, innerWidth }
  })()`)
  record('响应式窄屏按钮可点击', metrics.ok ? 'PASS' : 'FAIL', JSON.stringify(metrics),
    { screenshot: await cdp.screenshot('narrow_event_contracts.png', '.events') })
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false })
}

async function main() {
  fs.writeFileSync(VITE_CONFIG, `import { defineConfig } from 'vite'\nimport vue from '@vitejs/plugin-vue'\nexport default defineConfig({ root: ${JSON.stringify(FRONTEND).replace(/\\/g, '/')}, plugins: [vue()], server: { host: '127.0.0.1', port: 5177, strictPort: true, proxy: { '/api': { target: 'http://127.0.0.1:8011', changeOrigin: true }, '/ws': { target: 'ws://127.0.0.1:8011', ws: true, changeOrigin: true } } } })\n`, 'utf8')
  let backend, vite, chrome
  try {
    backend = startBackend('overview')
    await waitHttp('http://127.0.0.1:8011/api/health')
    vite = spawnLogged(process.execPath, [path.join(FRONTEND, 'node_modules/vite/bin/vite.js'),
      '--config', VITE_CONFIG, '--host', '127.0.0.1', '--port', '5177'], { cwd: FRONTEND }, 'vite_selfaccept.log')
    await waitHttp(VITE_URL)
    chrome = spawnLogged(CHROME, [`--headless=new`, `--remote-debugging-port=${CDP_PORT}`,
      `--remote-allow-origins=*`, `--user-data-dir=${path.join(EVIDENCE, 'chrome-profile')}`,
      '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--window-size=1440,1000', 'about:blank'],
      { cwd: EVIDENCE }, 'chrome_selfaccept.log')
    await waitHttp(`http://127.0.0.1:${CDP_PORT}/json/version`)
    const cdp = await connectChrome()

    await scenarioOverview(cdp)

    stopProc(backend); await sleep(1200)
    backend = startBackend('reserve_ok')
    await waitHttp('http://127.0.0.1:8011/api/health')
    await scenarioReserve(cdp, 'reserve_ok', 'A08', null)

    for (const [scenario, label] of [['reserve_overdue', 'A09 待结算阻塞'], ['reserve_daily_loss', 'A09 日止损阻塞']]) {
      stopProc(backend); await sleep(1200)
      backend = startBackend(scenario)
      await waitHttp('http://127.0.0.1:8011/api/health')
      await scenarioReserve(cdp, scenario, label, null)
    }
    await narrowCheck(cdp)
  } catch (error) {
    record('浏览器自测执行', 'FAIL', String(error && error.stack || error))
  } finally {
    dump()
    stopProc(chrome)
    stopProc(vite)
    stopProc(backend)
    try { fs.unlinkSync(VITE_CONFIG) } catch {}
    await sleep(1200)
    const failed = CHECKS.filter((x) => x.status === 'FAIL')
    console.log(`\nBROWSER RESULT: ${CHECKS.filter((x) => x.status === 'PASS').length}/${CHECKS.length} PASS`)
    if (failed.length) console.log('FAILED:', failed.map((x) => x.id).join('；'))
  }
}

main()
