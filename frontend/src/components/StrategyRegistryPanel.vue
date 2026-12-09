<template>
  <section class="card reg-panel">
    <div class="card-header">
      <h2>策略注册与版本管理</h2>
      <div class="head-btns">
        <button class="refresh-btn" @click="loadList">刷新</button>
        <button class="refresh-btn primary" @click="toggleForm">
          {{ showForm ? '收起表单' : (editingId ? '继续编辑' : '+ 注册策略') }}
        </button>
      </div>
    </div>

    <p class="panel-tip">
      填写策略文件位置把策略纳入平台管理：注册后可在「黄金策略控制」启停，也可在此保存版本、对比和回退。
      所有路径均相对项目根目录，服务端会校验文件存在且位于 strategies/ 内。
    </p>

    <!-- ══ 注册表单 ══ -->
    <div v-if="showForm" class="reg-form">
      <div v-if="editingId" class="edit-banner">
        正在编辑「{{ editingName }}」— 保存后将更新注册信息，不会改动已保存的版本快照
        <button class="link-btn" @click="cancelEdit">取消编辑</button>
      </div>
      <div class="form-grid">
        <label class="field">
          <span>策略 ID <em>{{ editingId ? '编辑时不可修改' : '必填·小写英文/数字/下划线' }}</em></span>
          <input v-model.trim="form.id" placeholder="my_strategy" :disabled="!!editingId" />
        </label>
        <label class="field">
          <span>显示名称 <em>必填</em></span>
          <input v-model.trim="form.name" placeholder="我的策略" />
        </label>
        <label class="field">
          <span>平台</span>
          <select v-model="form.platform">
            <option value="exness">Exness MT5</option>
            <option value="binance">Binance</option>
          </select>
        </label>
        <label class="field">
          <span>magic <em>必填·全局唯一·1~2147483647</em></span>
          <input v-model.number="form.magic" type="number" placeholder="29999999" />
        </label>
        <label class="field wide">
          <span>策略文件位置 <em>相对项目根，必须在 strategies/ 下的 .py</em></span>
          <input v-model.trim="form.script" placeholder="strategies/gold_trade/my_strategy.py" />
        </label>
        <label class="field wide">
          <span>工作目录 <em>留空=脚本所在目录，必须在 strategies/ 下</em></span>
          <input v-model.trim="form.cwd" placeholder="strategies/gold_trade" />
        </label>
        <label class="field wide">
          <span>说明 <em>选填</em></span>
          <input v-model.trim="form.description" placeholder="这个策略做什么" />
        </label>
      </div>

      <!-- ══ 交易参数（必填，填齐才能运行） ══ -->
      <div class="section-title">交易参数 <em>必填·填齐才能启动策略；保存后下一轮热生效</em></div>
      <div v-if="form.builtin" class="param-note">
        内置策略沿用项目既有风控配置，无需在此填写；注销也不会删除这些配置。
      </div>

      <div class="param-group">
        <div class="param-head">
          <label><input type="checkbox" v-model="form.params.trade_sl_tp.enabled" /> 启用单笔止盈止损</label>
          <span>逐笔触线只平该笔，与单日风控互不冲突</span>
        </div>
        <div class="param-grid">
          <label class="field">
            <span>模式</span>
            <select v-model="form.params.trade_sl_tp.mode">
              <option value="usd">USD 金额</option>
              <option value="price">价格距离</option>
            </select>
          </label>
          <label class="field">
            <span>单笔止损 <em>{{ form.params.trade_sl_tp.mode === 'usd' ? 'USD' : '价格' }}·必须 &gt; 0</em></span>
            <input v-model.number="form.params.trade_sl_tp.stop" type="number" min="0" step="0.1" placeholder="20" />
          </label>
          <label class="field">
            <span>单笔止盈 <em>{{ form.params.trade_sl_tp.mode === 'usd' ? 'USD' : '价格' }}·0=不限制</em></span>
            <input v-model.number="form.params.trade_sl_tp.target" type="number" min="0" step="0.1" placeholder="40" />
          </label>
          <label class="field checkbox-field">
            <span>&nbsp;</span>
            <label><input type="checkbox" v-model="form.params.trade_sl_tp.server_sl_tp" /> 挂服务器单（断线仍保护）</label>
          </label>
        </div>
      </div>

      <div class="param-group">
        <div class="param-head">
          <label><input type="checkbox" v-model="form.params.daily_risk.enabled" /> 启用单日风控</label>
          <span>当日「已实现+浮动」累计触线 → 强平全部持仓并锁当日</span>
        </div>
        <div class="param-grid">
          <label class="field">
            <span>模式</span>
            <select v-model="form.params.daily_risk.mode">
              <option value="usd">USD 金额</option>
              <option value="principal_pct">本金百分比</option>
            </select>
          </label>
          <label class="field">
            <span>单日目标 <em>{{ form.params.daily_risk.mode === 'usd' ? 'USD' : '% 本金' }}</em></span>
            <input v-model.number="form.params.daily_risk.target" type="number" min="0" step="1" placeholder="100" />
          </label>
          <label class="field">
            <span>单日止损 <em>{{ form.params.daily_risk.mode === 'usd' ? 'USD' : '% 本金' }}</em></span>
            <input v-model.number="form.params.daily_risk.stop" type="number" min="0" step="1" placeholder="50" />
          </label>
          <label class="field">
            <span>账户节 <em>选填·百分比模式用</em></span>
            <input v-model.trim="form.params.daily_risk.section" placeholder="EXNESS_FUN" />
          </label>
        </div>
      </div>

      <div class="param-group">
        <div class="param-head">
          <b>手数</b>
          <span>新注册策略仅支持固定手数；注销时该条目一并删除</span>
        </div>
        <div class="param-grid">
          <label class="field">
            <span>模式</span>
            <select disabled><option value="fixed">固定手数</option></select>
          </label>
          <label class="field">
            <span>每单手数 <em>最小 0.01 · 步长 0.01 · 上限 100</em></span>
            <input v-model.number="form.params.lot.fixed_lot" type="number" min="0.01" step="0.01" placeholder="0.01" />
          </label>
        </div>
      </div>

      <div class="section-title">版本管理文件清单 <em>手动填写，决定哪些文件纳入快照</em></div>
      <div class="path-list">
        <div class="path-row" v-for="(f, i) in form.code" :key="`code-${i}`">
          <span class="path-kind">代码 .py</span>
          <input v-model.trim="f.value" placeholder="strategies/gold_trade/my_strategy.py" />
          <button class="icon-btn" @click="form.code.splice(i, 1)" title="删除">×</button>
        </div>
        <button class="link-btn" @click="form.code.push({ value: '' })">+ 加代码文件</button>
      </div>

      <div class="path-list" v-for="(group, gi) in form.groups" :key="`g-${gi}`">
        <div class="group-head">
          <select v-model="group.kind">
            <option value="sections">配置节（共享 json 里的一节）</option>
            <option value="sensitive">脱敏参数节（setting.json）</option>
            <option value="whole">独立配置文件（整个 json）</option>
          </select>
          <button class="icon-btn" @click="form.groups.splice(gi, 1)" title="删除整组">×</button>
        </div>
        <div class="path-row" v-for="(item, i) in group.items" :key="`gi-${gi}-${i}`">
          <input v-model.trim="item.file" :placeholder="group.kind === 'whole' ? 'runtime/my_strategy.json（整个文件）' : 'runtime/daily_risk.json'" />
          <input v-if="group.kind !== 'whole'" v-model.trim="item.path" placeholder="strategies/my_strategy（节路径）" />
          <span v-else class="path-hint">整个 json 文件（须不含账号密码）</span>
          <button class="icon-btn" @click="group.items.splice(i, 1)" title="删除">×</button>
        </div>
        <button class="link-btn" @click="group.items.push({ file: '', path: '' })">+ 加一行</button>
      </div>
      <button class="link-btn" @click="addGroup">+ 加一组配置清单</button>

      <div class="form-actions">
        <button class="refresh-btn" @click="doValidate" :disabled="validating">
          {{ validating ? '校验中…' : '校验填写' }}
        </button>
        <button class="refresh-btn primary" @click="doRegister" :disabled="submitting">
          {{ submitting ? '提交中…' : (editingId ? '保存修改' : '确认注册') }}
        </button>
      </div>
      <p v-if="validateResult" class="validate-result">{{ validateResult }}</p>
    </div>

    <!-- ══ 已注册策略列表 ══ -->
    <div class="reg-list">
      <div v-if="!list.length" class="empty-tip">暂无平台注册的策略。点「注册策略」添加一个。</div>
      <div v-for="s in list" :key="s.id" class="reg-item">
        <div class="reg-item-head">
          <div>
            <b>{{ s.name }}</b>
            <span v-if="s.builtin" class="reg-builtin" title="内置策略：注销只移除平台注册，启停与版本基线保留">内置</span>
            <span class="reg-id">{{ s.id }}</span>
            <span class="reg-magic">magic {{ s.magic }}</span>
            <span v-if="!s.builtin" class="reg-params" :class="s.params_complete ? 'ok' : 'missing'">
              {{ s.params_complete ? '参数已齐' : '参数未填齐' }}
            </span>
          </div>
          <div class="item-btns">
            <button class="refresh-btn" @click="loadVersions(s.id)">版本管理</button>
            <button class="refresh-btn" @click="startEdit(s)">编辑</button>
            <button class="refresh-btn danger" @click="doUnregister(s)">注销</button>
          </div>
        </div>
        <div class="reg-meta">
          脚本 <code>{{ s.script }}</code> · 注册于 {{ s.registered_at || '-' }}
        </div>

        <!-- 版本管理展开区 -->
        <div v-if="expanded === s.id" class="version-box">
          <div class="version-toolbar">
            <button class="refresh-btn" @click="loadVersions(s.id)">刷新版本</button>
            <button class="refresh-btn primary" @click="openSave(s.id)">保存版本</button>
          </div>

          <div v-if="saveFor === s.id" class="save-row">
            <input v-model.trim="saveNote" placeholder="版本说明：改了什么" />
            <button class="refresh-btn primary" @click="doSave(s.id)" :disabled="saving">保存</button>
            <button class="refresh-btn" @click="saveFor = ''">取消</button>
          </div>

          <pre v-if="versionOutput[s.id]" class="version-output">{{ versionOutput[s.id] }}</pre>

          <div v-if="diffFor === s.id" class="diff-row">
            <input v-model.trim="diffA" placeholder="版本A，如 v001" />
            <input v-model.trim="diffB" placeholder="版本B，如 current" />
            <button class="refresh-btn" @click="doDiff(s.id)">对比</button>
            <button class="refresh-btn" @click="diffFor = ''">收起</button>
          </div>

          <div class="rollback-row">
            <input v-model.trim="rollbackVer[s.id]" placeholder="回退目标版本，如 v001" />
            <button class="refresh-btn" @click="doRollback(s, false)">预演</button>
            <button class="refresh-btn danger" @click="doRollback(s, true)">回退</button>
            <button class="refresh-btn" @click="diffFor = diffFor === s.id ? '' : s.id">
              {{ diffFor === s.id ? '收起对比' : '对比版本' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import axios from 'axios'
import { onMounted, reactive, ref } from 'vue'
import { showToast, failText } from '../utils/toast'
import { refreshStrategyLabels } from '../utils/strategyLabels'

const api = axios.create({ baseURL: '/api/strategy-registry', timeout: 30000 })

const list = ref([])
const loading = ref(false)
const showForm = ref(false)
const validating = ref(false)
const submitting = ref(false)
const validateResult = ref('')
const expanded = ref('')
const saveFor = ref('')
const saveNote = ref('')
const saving = ref(false)
const versionOutput = reactive({})
const diffFor = ref('')
const diffA = ref('v001')
const diffB = ref('current')
const rollbackVer = reactive({})
const editingId = ref('')
const editingName = ref('')

function blankParams() {
  return {
    trade_sl_tp: { enabled: true, mode: 'usd', stop: '', target: '', server_sl_tp: false },
    daily_risk: { enabled: true, mode: 'usd', target: '', stop: '', section: 'EXNESS_FUN' },
    lot: { mode: 'fixed', fixed_lot: '' },
  }
}

function blankForm() {
  return {
    id: '', name: '', platform: 'exness', magic: '', script: '', cwd: '', description: '',
    builtin: false,
    params: blankParams(),
    code: [{ value: '' }],
    groups: [],
  }
}

function fillParams(target, incoming) {
  for (const key of ['trade_sl_tp', 'daily_risk', 'lot']) {
    if (incoming?.[key] && typeof incoming[key] === 'object') {
      Object.assign(target[key], incoming[key])
    }
  }
}

// 前端必填校验：给出具体缺什么，避免后端 422 才让用户发现
function validateParamsLocal() {
  if (form.builtin) return ''
  const p = form.params
  const problems = []
  if (p.trade_sl_tp.stop === '' || Number(p.trade_sl_tp.stop) <= 0) problems.push('单笔止损须大于 0')
  if (p.daily_risk.target === '' || Number(p.daily_risk.target) <= 0) problems.push('单日目标须大于 0')
  if (p.daily_risk.stop === '' || Number(p.daily_risk.stop) <= 0) problems.push('单日止损须大于 0')
  if (p.lot.fixed_lot === '' || Number(p.lot.fixed_lot) < 0.01) problems.push('固定手数不能小于 0.01')
  return problems.join('；')
}
const form = reactive(blankForm())

function addGroup() {
  form.groups.push({ kind: 'sections', items: [{ file: '', path: '' }] })
}

function toggleForm() {
  if (showForm.value && editingId.value) cancelEdit()
  showForm.value = !showForm.value
}

function startEdit(s) {
  Object.assign(form, blankForm(), {
    id: s.id, name: s.name, platform: s.platform || 'exness',
    magic: s.magic, script: s.script, cwd: s.cwd, description: s.description,
    builtin: !!s.builtin,
    code: (s.version?.code || []).map((v) => ({ value: v })),
    groups: [
      ...(s.version?.sections || []).map((v) => ({ kind: 'sections', items: [{ file: v.file, path: v.path }] })),
      ...(s.version?.sensitive || []).map((v) => ({ kind: 'sensitive', items: [{ file: v.file, path: v.path }] })),
      ...(s.version?.whole || []).map((v) => ({ kind: 'whole', items: [{ file: v, path: '' }] })),
    ],
  })
  fillParams(form.params, s.params)
  editingId.value = s.id
  editingName.value = s.name
  validateResult.value = ''
  showForm.value = true
  window.scrollTo?.({ top: 0, behavior: 'smooth' })
}

function cancelEdit() {
  editingId.value = ''
  editingName.value = ''
  Object.assign(form, blankForm())
  validateResult.value = ''
}

function payload() {
  const version = {
    code: form.code.map((f) => f.value).filter(Boolean),
    sections: [],
    sensitive: [],
    whole: [],
  }
  for (const g of form.groups) {
    for (const it of g.items) {
      if (!it.file) continue
      // whole（独立配置文件）后端要求纯路径字符串；sections/sensitive 是 {file, path}
      if (g.kind === 'whole') {
        version.whole.push(it.file)
      } else {
        if (!it.path) continue
        version[g.kind].push({ file: it.file, path: it.path })
      }
    }
  }
  return {
    id: form.id, name: form.name, platform: form.platform,
    magic: Number(form.magic) || 0, script: form.script, cwd: form.cwd,
    description: form.description, version,
    params: {
      trade_sl_tp: {
        enabled: !!form.params.trade_sl_tp.enabled,
        mode: form.params.trade_sl_tp.mode,
        stop: Number(form.params.trade_sl_tp.stop) || 0,
        target: Number(form.params.trade_sl_tp.target) || 0,
        server_sl_tp: !!form.params.trade_sl_tp.server_sl_tp,
      },
      daily_risk: {
        enabled: !!form.params.daily_risk.enabled,
        mode: form.params.daily_risk.mode,
        target: Number(form.params.daily_risk.target) || 0,
        stop: Number(form.params.daily_risk.stop) || 0,
        section: form.params.daily_risk.section || '',
      },
      lot: { mode: 'fixed', fixed_lot: Number(form.params.lot.fixed_lot) || 0 },
    },
  }
}

async function loadList() {
  loading.value = true
  try {
    const { data } = await api.get('')
    list.value = data.strategies || []
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  } finally {
    loading.value = false
  }
}

async function doValidate() {
  const local = validateParamsLocal()
  if (local) {
    validateResult.value = `交易参数未填齐：${local}`
    showToast('fail', validateResult.value)
    return
  }
  validating.value = true
  validateResult.value = ''
  try {
    const { data } = await api.post('/validate', payload())
    const e = data.entry
    validateResult.value = `校验通过：${e.id} · ${e.script} · magic ${e.magic} · ${e.version.code.length} 个代码文件`
    showToast('ok', '填写校验通过')
  } catch (e) {
    const msg = failText(e?.response?.data?.detail || e?.message)
    validateResult.value = `校验失败：${msg}`
    showToast('fail', msg)
  } finally {
    validating.value = false
  }
}

async function doRegister() {
  const local = validateParamsLocal()
  if (local) {
    showToast('fail', `交易参数未填齐：${local}`)
    return
  }
  submitting.value = true
  const isEdit = !!editingId.value
  try {
    const body = payload()
    const { data } = isEdit
      ? await api.put(`/${editingId.value}`, body)
      : await api.post('', body)
    showToast('ok', isEdit ? (data.message || '修改已保存') : (data.message || '注册成功'))
    cancelEdit()
    showForm.value = false
    // 显示名可能与旧名不同，立即重注入，交易页持仓/成交策略列同步生效
    await refreshStrategyLabels()
    await loadList()
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  } finally {
    submitting.value = false
  }
}

async function doUnregister(s) {
  const detail = s.builtin
    ? '这是内置策略：只移除平台注册，启停列表、版本基线与交易参数都会保留，可随时重新注册。'
    : '将删除注册记录，以及该策略在单笔止盈止损、单日风控、手数三个模块里的配置和连胜倍率状态文件；代码文件保留，版本快照归档。此操作不可撤销。'
  if (!confirm(`确认注销策略「${s.name}」？\n\n${detail}\n若策略正在运行需先停止。`)) return
  try {
    const { data } = await api.delete(`/${s.id}`)
    showToast('ok', data.message || '已注销')
    await refreshStrategyLabels()
    await loadList()
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  }
}

async function loadVersions(id) {
  expanded.value = id
  try {
    const { data } = await api.get(`/${id}/versions`)
    versionOutput[id] = data.output || ''
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  }
}

function openSave(id) {
  saveFor.value = id
  saveNote.value = ''
}

async function doSave(id) {
  if (!saveNote.value) {
    showToast('fail', '请填写版本说明')
    return
  }
  saving.value = true
  try {
    const { data } = await api.post(`/${id}/versions`, { note: saveNote.value })
    versionOutput[id] = data.output || ''
    showToast('ok', '版本已保存')
    saveFor.value = ''
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  } finally {
    saving.value = false
  }
}

async function doDiff(id) {
  try {
    const { data } = await api.get(`/${id}/versions/diff`, { params: { a: diffA, b: diffB } })
    versionOutput[id] = data.output || ''
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  }
}

async function doRollback(s, real) {
  const ver = (rollbackVer[s.id] || '').trim()
  if (!ver) {
    showToast('fail', '请填写回退目标版本')
    return
  }
  if (real) {
    const ok = confirm(
      `⚠ 确认把「${s.name}」回退到 ${ver}？\n\n` +
      `将停止策略、覆盖代码与配置、重启并核对。\n` +
      `回退前会自动把当前状态备份成一个新版本。\n\n` +
      `此操作影响真实运行，请确认版本填对。`
    )
    if (!ok) return
  }
  try {
    const { data } = await api.post(`/${s.id}/versions/rollback`, { version: ver, dry_run: !real })
    versionOutput[s.id] = data.output || ''
    showToast('ok', real ? `已回退到 ${ver}` : '预演完成，未做任何改动')
  } catch (e) {
    showToast('fail', failText(e?.response?.data?.detail || e?.message))
  }
}

onMounted(loadList)
</script>

<style scoped>
.reg-panel { margin-bottom: 18px; }
.edit-banner { display: flex; justify-content: space-between; align-items: center; gap: 12px;
  background: rgba(56,189,248,.12); border: 1px solid rgba(56,189,248,.35); border-radius: 8px;
  padding: 8px 10px; margin-bottom: 12px; font-size: 12px; color: #7dd3fc; }
.field input:disabled { opacity: .5; cursor: not-allowed; }
.panel-tip { font-size: 12px; color: #94a3b8; line-height: 1.7; margin: 8px 0 14px; }
.head-btns { display: flex; gap: 8px; }
.refresh-btn.primary { background: #1d4ed8; border-color: #2563eb; color: #fff; }
.refresh-btn.danger { background: #7f1d1d; border-color: #991b1b; color: #fff; }
.reg-form { background: rgba(15,23,42,.4); border: 1px solid rgba(148,163,184,.18); border-radius: 10px; padding: 14px; margin-bottom: 16px; }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 14px; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #cbd5e1; }
.field.wide { grid-column: 1 / -1; }
.field em { font-style: normal; color: #64748b; font-size: 11px; margin-left: 6px; }
.field input, .field select, .path-row input, .save-row input, .rollback-row input,
.group-head select {
  background: #0f172a; border: 1px solid rgba(148,163,184,.25); border-radius: 6px;
  color: #e2e8f0; padding: 7px 9px; font-size: 12px; outline: none;
}
.field input:focus, .path-row input:focus { border-color: #3b82f6; }
.section-title { margin: 16px 0 8px; font-size: 13px; font-weight: 500; color: #e2e8f0; }
.section-title em { font-style: normal; font-size: 11px; color: #64748b; font-weight: 400; margin-left: 8px; }
.param-note { background: rgba(56,189,248,.1); border: 1px solid rgba(56,189,248,.25); border-radius: 6px;
  padding: 7px 10px; margin-bottom: 10px; font-size: 11px; color: #7dd3fc; line-height: 1.6; }
.param-group { border: 1px solid rgba(148,163,184,.18); border-radius: 8px; padding: 10px; margin-bottom: 10px; }
.param-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 8px; font-size: 12px; color: #e2e8f0; }
.param-head label { display: flex; align-items: center; gap: 5px; cursor: pointer; }
.param-head span { font-size: 11px; color: #64748b; }
.param-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px 12px; }
.checkbox-field { justify-content: flex-end; }
.checkbox-field label { display: flex; align-items: center; gap: 5px; font-size: 11px; color: #cbd5e1; cursor: pointer; }
.reg-params { margin-left: 8px; padding: 1px 6px; border-radius: 4px; font-size: 10px; }
.reg-params.ok { background: rgba(52,211,153,.14); color: #6ee7b7; border: 1px solid rgba(52,211,153,.3); }
.reg-params.missing { background: rgba(248,113,113,.14); color: #fca5a5; border: 1px solid rgba(248,113,113,.3); }
.path-list { margin-bottom: 8px; }
.path-row { display: flex; gap: 8px; align-items: center; margin-bottom: 6px; }
.path-row input { flex: 1; }
.path-kind { width: 72px; font-size: 11px; color: #94a3b8; }
.path-hint { font-size: 11px; color: #64748b; white-space: nowrap; }
.group-head { display: flex; gap: 8px; align-items: center; margin-bottom: 6px; }
.group-head select { flex: 1; }
.icon-btn { background: transparent; border: 1px solid rgba(148,163,184,.25); color: #f87171; border-radius: 6px; width: 28px; height: 28px; cursor: pointer; }
.link-btn { background: none; border: none; color: #60a5fa; cursor: pointer; font-size: 12px; padding: 4px 0; }
.form-actions { display: flex; gap: 10px; margin-top: 14px; }
.validate-result { margin-top: 10px; font-size: 12px; color: #93c5fd; line-height: 1.6; }
.reg-item { border: 1px solid rgba(148,163,184,.18); border-radius: 10px; padding: 12px; margin-bottom: 10px; background: rgba(15,23,42,.3); }
.reg-item-head { display: flex; justify-content: space-between; align-items: center; }
.reg-id { color: #64748b; font-size: 11px; margin-left: 8px; }
.reg-magic { color: #67e8f9; font-size: 11px; margin-left: 8px; }
.reg-builtin { display: inline-block; margin-left: 8px; padding: 1px 6px; border-radius: 4px; background: rgba(52,211,153,.14); color: #6ee7b7; font-size: 10px; border: 1px solid rgba(52,211,153,.3); }
.item-btns { display: flex; gap: 8px; }
.reg-meta { font-size: 11px; color: #64748b; margin-top: 6px; }
.reg-meta code { color: #93c5fd; }
.version-box { margin-top: 12px; border-top: 1px solid rgba(148,163,184,.15); padding-top: 12px; }
.version-toolbar, .save-row, .diff-row, .rollback-row { display: flex; gap: 8px; margin-bottom: 8px; }
.save-row input, .diff-row input, .rollback-row input { flex: 1; }
.version-output { background: #0b1220; border: 1px solid rgba(148,163,184,.15); border-radius: 6px;
  padding: 10px; font-size: 11px; line-height: 1.5; color: #cbd5e1; max-height: 280px; overflow: auto; white-space: pre-wrap; }
.empty-tip { color: #94a3b8; text-align: center; padding: 18px; font-size: 12px; }
</style>
