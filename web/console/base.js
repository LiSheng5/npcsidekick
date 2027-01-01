/* 失控NPC Console · 基础层：小工具 / 接口封装 / 全局状态 / 通用组件 / 成本面板。
   零构建普通脚本，所有文件共享同一全局作用域；加载顺序见 index.html。 */
'use strict'

// ── 小工具 ────────────────────────────────────────────────

const $ = (sel, root = document) => root.querySelector(sel)
const SVG_NS = 'http://www.w3.org/2000/svg'

/** 线性图标：引用 index.html 里的 SVG sprite（#i-*），描边/填充由 .ico 样式统一控制。 */
function icon(name) {
  const svg = document.createElementNS(SVG_NS, 'svg')
  svg.setAttribute('class', 'ico')
  svg.setAttribute('aria-hidden', 'true')
  svg.setAttribute('focusable', 'false')
  const use = document.createElementNS(SVG_NS, 'use')
  use.setAttribute('href', `#i-${name}`)
  svg.append(use)
  return svg
}

/** h() 与 svgEl() 共用的属性应用。svg=true 跳过 HTML 专属快捷键
 *  （SVG 的 className 是只读的 SVGAnimatedString，只能走 setAttribute）。 */
function applyAttrs(node, attrs, svg = false) {
  if (!attrs) return
  let iconName = null
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue
    // on* 必须走 addEventListener：写成属性只会得到一个永不调用的函数表达式
    if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v)
    else if (!svg && k === 'class') node.className = v
    else if (!svg && k === 'text') node.textContent = v
    else if (!svg && k === 'value') node.value = v
    else if (!svg && k === 'checked') node.checked = Boolean(v)
    else if (!svg && k === 'icon') iconName = v
    else node.setAttribute(k, v)
  }
  // 图标在 text 之后插入：textContent 赋值会清空子节点，顺序反了图标会被冲掉
  if (iconName) node.prepend(icon(iconName))
}

function h(tag, attrs, ...kids) {
  const node = document.createElement(tag)
  applyAttrs(node, attrs)
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue
    node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)))
  }
  return node
}

const fmtClock = (ts) => (ts ? new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false }) : '—')

/** 耗时短写：120ms / 1.2s */
const fmtMs = (ms) => {
  const n = Number(ms) || 0
  return n >= 1000 ? `${(n / 1000).toFixed(1)}s` : `${Math.round(n)}ms`
}

/** token 数的短写（1048576 → 1M）—— 模型档案卡与窗口提示共用一套口径 */
const fmtWindow = (n) => (n == null ? '?'
  : n >= 1000000 ? `${+(n / 1000000).toFixed(1)}M`
    : n >= 1000 ? `${Math.round(n / 1000)}k` : String(n))

/** 相对时间：中文单位、不带小数（秒 / 分钟 / 小时 / 天） */
function fmtAgo(sec) {
  if (sec === null || sec === undefined) return '—'
  const s = Math.max(0, Math.floor(Number(sec) || 0))
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`
  return `${Math.floor(s / 86400)} 天前`
}

/** 运行时长（秒）→ 可读短写：26s / 5m 12s / 2h 05m / 3d 4h */
function fmtUptime(sec) {
  if (sec === null || sec === undefined) return '—'
  const s = Math.max(0, Math.floor(Number(sec) || 0))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  if (s < 86400) return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`
}

/**
 * 金额（USD）—— 口径只有这一份，面板与摘要行共用。
 *
 * null / undefined 一律显示「—」而不是 $0.0000：后端查不到模型价格时给的是 null
 * （"不知道"），显示成 0 会被读成"这个模型免费"，是错的信号。
 * 小于 $0.01 时多给两位小数，否则 $0.00 会掩盖真实花费。
 */
function fmtCost(v) {
  if (v === null || v === undefined) return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return '—'
  if (n === 0) return '$0'
  if (n < 0.01) return `$${n.toFixed(5)}`
  if (n < 1) return `$${n.toFixed(4)}`
  return `$${n.toFixed(2)}`
}

// ── 接口封装 ──────────────────────────────────────────────────

async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, headers: {} }
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(body)
  }
  const res = await fetch(path, opts)
  const text = await res.text()
  let data = null
  try { data = text ? JSON.parse(text) : null } catch (_) { data = { raw: text } }
  if (!res.ok) {
    const detail = (data && (data.detail || data.error)) || `HTTP ${res.status}`
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
    err.status = res.status
    throw err
  }
  return data
}

/** POST + SSE 逐帧回调（/api/talk 专用）：帧切分/解析集中在这里，
 *  单帧 JSON 坏了跳过该帧不中断整流；非 2xx 抛错（与 api() 同风格）。
 *  signal 用于「停止」按钮中止流式读取（AbortError 由调用方识别）。 */
async function apiSSE(path, body, onFrame, signal) {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok) {
    const t = await res.text()
    let detail = t.slice(0, 200)
    try {
      const j = JSON.parse(t)
      detail = j.detail || j.error || detail
    } catch (_) { /* 非 JSON 就用原文 */ }
    throw new Error(`HTTP ${res.status} ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`)
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let idx
    while ((idx = buf.indexOf('\n\n')) >= 0) {
      const raw = buf.slice(0, idx)
      buf = buf.slice(idx + 2)
      for (const line of raw.split('\n')) {
        if (!line.startsWith('data: ')) continue
        let frame = null
        try { frame = JSON.parse(line.slice(6)) } catch (_) { continue }
        onFrame(frame)
      }
    }
  }
}

// ── 全局状态（跨页共享）───────────────────────────────────

// flash = 跨页一次性提示（改完配置重渲染后还能看见结果）
const store = { state: null, personas: [], npcId: null, flash: null }

// 页面离开守卫：当前页有未保存内容时，由 route() 与 beforeunload 统一询问
// { dirty: () => boolean, confirm: () => Promise<boolean> } | null
let leaveGuard = null
function setLeaveGuard(guard) { leaveGuard = guard }
async function confirmLeaveGuard() {
  if (!leaveGuard || !leaveGuard.dirty()) return true
  return leaveGuard.confirm()
}

// 缺项显示名：界面不直接暴露环境变量名（认不出的值原样显示；变量名放悬停提示）
const LLM_MISSING_LABELS = {
  NPC_API_KEY: 'API Key',
  AGENT_MODEL: '模型',
  NPC_BASE_URL: '端点',
}
const llmMissingLabel = (name) => LLM_MISSING_LABELS[name] || name
const llmMissingText = (missing) => (missing || []).map(llmMissingLabel).join('、')
const llmMissingRaw = (missing) => (missing || []).join('、')

// 模型与端点由用户自配（AGENT_MODEL / NPC_API_KEY / NPC_BASE_URL）：
// 配齐 → 显示模型名（悬浮看端点）；没配齐 → 显示"未配置"并说清缺哪几项。
function llmSummary(state) {
  const llm = (state && state.llm) || null
  if (llm && llm.ready === false) {
    const missing = llm.missing || []
    return {
      ok: false,
      text: '未配置',
      title: `缺 ${llmMissingText(missing)}，配齐后保存即可（在「模型」页填写，或配好环境变量后重新加载服务）`,
    }
  }
  const model = (llm && llm.model) || (state && state.model) || ''
  if (model) {
    const inferred = llm && llm.source === 'inferred' ? '（端点按模型名推断，建议显式配端点）' : ''
    return { ok: true, text: model, title: (llm && llm.base_url) ? llm.base_url + inferred : '' }
  }
  return { ok: false, text: '未配置（规则回复）', title: '' }
}

function llmEndpointText(state) {
  const llm = (state && state.llm) || null
  if (!llm) return '—'
  if (!llm.base_url) return `未配置（缺 ${llmMissingText(llm.missing)}）`
  return llm.source === 'inferred'
    ? `${llm.base_url}（按模型名推断，建议显式配端点）`
    : llm.base_url
}

async function refreshGlobals() {
  try { store.state = await api('/api/state') } catch (_) { store.state = null }
  try { store.personas = (await api('/api/personas')).personas || [] } catch (_) { store.personas = [] }
  if (!store.npcId && store.personas.length) store.npcId = store.personas[0].id
  const s = store.state
  const footModel = $('#foot-model')
  if (!s) {
    footModel.textContent = '离线'
  } else {
    const llm = llmSummary(s)
    footModel.textContent = llm.text
    // 底部这一格可能被省略号截断（长模型名），title 至少给回完整文案
    footModel.title = llm.title || llm.text
  }
  $('#foot-effort').textContent = s ? (s.reasoning_effort || '默认') : '—'
  const adapters = s && s.adapters ? Object.keys(s.adapters) : []
  const online = adapters.filter((m) => s.adapters[m].online)
  $('#foot-adapter').textContent = adapters.length ? `${online.length}/${adapters.length} 在线` : '未报到'
}

// ── 通用组件 ──────────────────────────────────────────────

/** 标准内边距的卡片容器（全站唯一内边距在 styles.css 的 .card 里）。 */
function card(...kids) {
  return h('div', { class: 'card' }, ...kids)
}

/** 可折叠卡片（原生 details，默认收起）：summary 直接当卡片标题。 */
function foldCard(title, ...kids) {
  return h('details', { class: 'card fold' },
    h('summary', { class: 'sec-title', text: title }),
    ...kids)
}

/** 列表页加载失败的统一占位。 */
const loadFail = (e) => banner(`加载失败：${e.message}`, 'error')

/** 页头右上角的「刷新」：纯图标按钮，title 保留「刷新」。 */
function refreshBtn() {
  return h('button', {
    class: 'btn icon-only', type: 'button', icon: 'refresh',
    title: '刷新', 'aria-label': '刷新', onclick: () => route(),
  })
}

/** 全站共享的「当前角色」选择器（放在页头右侧）：切换后整页按新角色重渲染。 */
function personaPicker() {
  if (!store.personas.length) {
    return h('span', { class: 'hint', text: '还没有角色卡' })
  }
  const options = store.personas.map((p) => ({ value: p.id, text: p.name ? `${p.id} · ${p.name}` : p.id }))
  if (store.npcId && !options.some((o) => o.value === store.npcId)) {
    options.unshift({ value: store.npcId, text: `${store.npcId}（未保存）` })
  }
  const sel = h('select', { class: 'input narrow', id: 'npc-pick', 'aria-label': '当前角色' },
    options.map((o) => h('option', { value: o.value, text: o.text })))
  sel.value = store.npcId || options[0].value
  const prev = sel.value
  sel.addEventListener('change', async () => {
    if (!(await confirmLeaveGuard())) { sel.value = prev; return }
    store.npcId = sel.value
    setLeaveGuard(null)
    await route()
  })
  return h('label', { class: 'page-pick' },
    h('span', { class: 'hint', text: '角色' }), sel)
}

// 需要在页头显示「当前角色」选择器的页面
const PICKER_PAGES = new Set(['personas', 'play', 'memory', 'chat'])

/** 页头：一句话副标题（这页能做什么，≤20 字）；文件路径、接口名放标题悬停提示（tip）。 */
function pageHead(title, desc, tip, ...right) {
  const picker = PICKER_PAGES.has(currentKey()) ? personaPicker() : null
  return h('div', { class: 'page-head' },
    h('div', { class: 'page-title' },
      h('h1', { text: title, title: tip || null }),
      h('p', { text: desc })),
    ...right, picker, refreshBtn())
}

/** 改按钮文案但保留前置图标（直接赋 textContent 会把 .ico 子节点一起清掉）。 */
function setLabel(btn, text) {
  for (const n of [...btn.childNodes]) if (n.nodeType === Node.TEXT_NODE) n.remove()
  btn.append(document.createTextNode(text))
}

function stateBlock(kind, text) {
  if (text === '加载中…') {
    return h('div', { class: 'state loading', role: 'status', 'aria-live': 'polite' },
      h('span', { class: 'spinner', 'aria-hidden': 'true' }), h('p', { text }))
  }
  return h('div', { class: kind === 'error' ? 'state error' : 'state' }, h('p', { text }))
}

/** 页面内提示条（常驻/占位）：带图标，颜色由 .banner.ok / .error / .warn 决定。 */
function banner(text, kind) {
  const k = kind || 'ok'
  return h('div', { class: `banner ${k}`, role: k === 'error' ? 'alert' : 'status' },
    h('span', { class: 'banner-ico', 'aria-hidden': 'true' }, icon(BANNER_ICONS[k] || 'info')),
    h('span', { class: 'banner-text', text }))
}

/**
 * 站内确认弹窗（替代原生 confirm）：返回 Promise<boolean>。
 * opts: { title, message, confirmText, cancelText, danger }
 *   message 可为字符串或字符串数组（每项一段）；cancelText 传 null 只留确认按钮（提示用）。
 * Esc / 点遮罩 = 取消；默认焦点落在「取消」，避免回车误触破坏性操作。
 * 实心红 danger-solid 只在这里的最终确认按钮上出现。
 */
function confirmDialog({ title, message, confirmText = '确定', cancelText = '取消', danger = false }) {
  return new Promise((resolve) => {
    const dlg = h('dialog', { class: 'modal', 'aria-label': title })
    let settled = false
    const finish = (ok) => {
      if (settled) return
      settled = true
      if (dlg.open) dlg.close()
      dlg.remove()
      resolve(ok)
    }
    const cancelBtn = cancelText === null ? null : h('button', {
      class: 'btn', type: 'button', text: cancelText, onclick: () => finish(false),
    })
    const okBtn = h('button', {
      class: danger ? 'btn danger-solid' : 'btn primary',
      type: 'button', text: confirmText, onclick: () => finish(true),
    })
    const paras = (Array.isArray(message) ? message : [message])
      .filter(Boolean)
      .map((t) => h('p', { class: 'modal-msg', text: t }))
    dlg.append(h('div', { class: 'modal-card' },
      h('h2', { class: 'modal-title', text: title }),
      ...paras,
      h('div', { class: 'modal-actions' }, cancelBtn, okBtn)))
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(false) })   // Esc
    dlg.addEventListener('click', (e) => { if (e.target === dlg) finish(false) })  // 点遮罩
    document.body.append(dlg)
    dlg.showModal()
    ;(cancelBtn || okBtn).focus()
  })
}

// ── 成本面板（/api/state 的 usage 字段）─────────────────────

/**
 * 一个模型分组的花费行。
 *
 * cost_usd 为 null 时只显示 token 数，并在 title 里说清原因 —— 不显示 $0，
 * 否则用户会以为这个模型免费。
 */
function usageModelRow(m) {
  const hasPrice = m.cost_usd !== null && m.cost_usd !== undefined
  const cache = m.cache_read_tokens
    ? `　缓存读 ${fmtWindow(m.cache_read_tokens)}`
    : ''
  return h('div', { class: 'kv' },
    h('span', { class: 'k usage-model', text: m.model, title: m.model }),
    h('span', { class: 'v' },
      `${m.calls} 次　${fmtWindow(m.total_tokens)} token${cache}`,
      h('b', {
        class: hasPrice ? 'usage-cost' : 'usage-cost none',
        text: hasPrice ? fmtCost(m.cost_usd) : '无价格数据',
        title: hasPrice
          ? `输入 ${fmtWindow(m.prompt_tokens)} / 输出 ${fmtWindow(m.completion_tokens)}`
          : '模型目录里查不到这个模型的价格，所以只统计 token、不估算花费',
      })))
}

/** 一个时间段（今日 / 累计）的汇总块 —— 放进 usagePanel 的一张卡片里并排。 */
function usageGroup(title, group, hint) {
  if (!group || !group.calls) {
    return h('div', { class: 'usage-group' },
      h('div', { class: 'sec-title', text: title }),
      h('div', { class: 'hint', text: hint || '还没有调用记录' }))
  }
  const unpriced = (group.models || []).filter((m) => m.cost_usd === null).length
  return h('div', { class: 'usage-group' },
    h('div', { class: 'sec-title', text: title }),
    h('div', { class: 'metrics usage-metrics' },
      h('div', null, '调用', h('b', { text: `${group.calls} 次` })),
      h('div', null, 'token', h('b', { text: fmtWindow(group.total_tokens) })),
      h('div', null, '估算花费', h('b', {
        class: group.cost_usd === null ? 'usage-cost none' : 'usage-cost',
        text: fmtCost(group.cost_usd),
        title: group.cost_usd === null
          ? '所有调用都查不到模型价格，只能给 token 数'
          : '按 OpenRouter 挂牌价估算，非实际账单',
      }))),
    // 有模型查不到价 → 说清楚，别让"花费"这一格看起来像全额
    unpriced
      ? h('p', { class: 'hint', text: `其中 ${unpriced} 个模型在目录里查不到价格，只统计了 token、未计入花费。` })
      : null,
    (group.models || []).map(usageModelRow))
}

/**
 * 成本面板 —— 今日 + 累计并排在一张卡片里。
 * `onReset` 传进来才显示「重置统计」按钮。
 */
function usagePanel(usage, onReset) {
  // 估算口径的免责声明 —— 后端也在 note 里给了，前端只负责显示
  return card(
    h('div', { class: 'card-head' },
      h('div', { class: 'sec-title', text: '花费（估算）' }),
      onReset ? h('button', {
        class: 'btn tiny', icon: 'rotate', text: '重置统计',
        title: '清空 store/usage_ledger.jsonl（只清花费统计，不动聊天记录与记忆卡）',
        onclick: onReset,
      }) : null),
    h('div', { class: 'usage-grid' },
      usageGroup('今日', usage.today, '今天还没有调用过模型'),
      usageGroup('累计', usage.total, '还没有任何调用记录，聊一句就有了')),
    usage.note ? h('p', { class: 'hint usage-note', text: usage.note }) : null)
}

/** 总览页的完整花费面板：带「重置统计」按钮（二次确认后清空 usage_ledger.jsonl）。 */
function usagePanelNode() {
  const usage = (store.state && store.state.usage) || {}
  const onReset = async () => {
    const ok = await confirmDialog({
      title: '清空花费统计？',
      message: '只删 store/usage_ledger.jsonl，聊天记录与记忆卡都不动。',
      confirmText: '清空统计',
      danger: true,
    })
    if (!ok) return
    try {
      await api('/api/usage/reset', { method: 'POST' })
      store.flash = { text: '花费统计已清空', kind: 'ok' }
      await route()
    } catch (e) {
      store.flash = { text: `重置失败：${e.message}`, kind: 'error' }
      await route()
    }
  }
  return usagePanel(usage, onReset)
}

// ── 操作提示（右上角悬浮 toast，各页面共用）────────────────
const BANNER_ICONS = { ok: 'check', error: 'alert', warn: 'alert', info: 'info' }
const TOAST_ICONS = BANNER_ICONS
const TOAST_MAX = 4          // 同屏最多保留几条，超出先送走最旧的

function toastHost() {
  let host = $('#toasts')
  if (!host) {
    host = h('div', { id: 'toasts', class: 'toast-host', role: 'region', 'aria-label': '操作提示' })
    document.body.append(host)
  }
  return host
}

function dismissToast(node) {
  if (!node || node.dataset.leaving) return
  node.dataset.leaving = '1'
  clearTimeout(node._timer)
  node.classList.add('leaving')
  setTimeout(() => node.remove(), 220)
}

/**
 * 右上角一次性提示。kind: ok / error / warn / info。
 * 不占文档流、不顶动页面；同文案已在屏时不重复堆叠，只重置计时；
 * 悬停或聚焦时暂停计时，移开后接着走完剩余时间。
 */
function toast(text, kind = 'ok', { duration } = {}) {
  const k = kind || 'ok'
  const host = toastHost()
  const live = [...host.querySelectorAll('.toast:not([data-leaving])')]
  const arm = (node, ms) => {
    clearTimeout(node._timer)
    node._remaining = ms
    node._started = Date.now()
    node._timer = setTimeout(() => dismissToast(node), ms)
  }
  const same = live.find((n) => n.dataset.text === text)
  if (same) {
    if (!same.matches(':hover') && !same.contains(document.activeElement)) arm(same, same._life)
    return same
  }
  while (live.length >= TOAST_MAX) dismissToast(live.shift())
  const node = h('div', {
    class: `toast ${k}`, role: k === 'error' ? 'alert' : 'status', 'data-text': text,
  },
    h('span', { class: 'toast-ico', 'aria-hidden': 'true' }, icon(TOAST_ICONS[k] || 'info')),
    h('span', { class: 'toast-text', text }),
    h('button', { class: 'toast-close', type: 'button', 'aria-label': '关闭提示', icon: 'x' }))
  // 停留时长：成功类 3.5s 起，错误/警告 6s 起，长文案按字数延长，封顶 10s
  node._life = duration ?? Math.min(10000,
    Math.max(3200, (k === 'error' || k === 'warn' ? 6000 : 3500) + text.length * 25))
  node.querySelector('.toast-close').addEventListener('click', () => dismissToast(node))
  const pause = () => {
    if (node.dataset.leaving) return
    clearTimeout(node._timer)
    node._remaining = Math.max(0, node._remaining - (Date.now() - node._started))
  }
  const resume = () => {
    if (node.dataset.leaving || node.matches(':hover') || node.contains(document.activeElement)) return
    arm(node, node._remaining)
  }
  node.addEventListener('mouseenter', pause)
  node.addEventListener('mouseleave', resume)
  node.addEventListener('focusin', pause)
  node.addEventListener('focusout', resume)
  host.prepend(node)
  arm(node, node._life)
  return node
}
