/* 失控NPC Console —— 零构建原生 JS。
   styles.css 与本文件同期维护；关系网只由 personas/*.json 的 relations
   字段驱动，没有数据就显示空态。 */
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

function fmtAgo(sec) {
  if (sec === null || sec === undefined) return '—'
  if (sec < 60) return `${sec.toFixed(0)}s 前`
  if (sec < 3600) return `${(sec / 60).toFixed(0)}m 前`
  if (sec < 86400) return `${(sec / 3600).toFixed(1)}h 前`
  return `${(sec / 86400).toFixed(1)}d 前`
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

// 模型与端点由用户自配（AGENT_MODEL / NPC_API_KEY / NPC_BASE_URL）：
// 配齐 → 显示模型名（悬浮看端点）；没配齐 → 显示"未配置"并说清缺哪几项。
function llmSummary(state) {
  const llm = (state && state.llm) || null
  if (llm && llm.ready === false) {
    return {
      ok: false,
      text: '未配置',
      title: `缺 ${(llm.missing || []).join('、')} —— 配齐 AGENT_MODEL / NPC_API_KEY / NPC_BASE_URL 后重启`,
    }
  }
  const model = (llm && llm.model) || (state && state.model) || ''
  if (model) {
    const inferred = llm && llm.source === 'inferred' ? '（端点按模型名推断，建议显式配 NPC_BASE_URL）' : ''
    return { ok: true, text: model, title: (llm && llm.base_url) ? llm.base_url + inferred : '' }
  }
  return { ok: false, text: '（无 key，规则回复）', title: '' }
}

function llmEndpointText(state) {
  const llm = (state && state.llm) || null
  if (!llm) return '—'
  if (!llm.base_url) return `未配置（缺 ${(llm.missing || []).join('、')}）`
  return llm.source === 'inferred'
    ? `${llm.base_url}（按模型名推断，建议显式配 NPC_BASE_URL）`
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
  const mods = s && s.mods ? Object.keys(s.mods) : []
  const online = mods.filter((m) => s.mods[m].online)
  $('#foot-mod').textContent = mods.length ? `${online.length}/${mods.length} 在线` : '未报到'
}

// ── 通用组件 ──────────────────────────────────────────────

/** 标准内边距的卡片容器（内边距在 styles.css 的 .card 里；动作记录卡自带更紧凑的内边距）。 */
function card(...kids) {
  return h('div', { class: 'card' }, ...kids)
}

/** 列表页加载失败的统一占位。 */
const loadFail = (e) => banner(`加载失败：${e.message}`, 'error')

/** 页头右上角的「刷新」—— 8 个页面统一在这里生成，图标与文案只有一份。 */
function refreshBtn() {
  return h('button', { class: 'btn', icon: 'refresh', text: '刷新', onclick: () => route() })
}

function pageHead(title, desc, ...right) {
  return h('div', { class: 'page-head' },
    h('div', { class: 'page-title' }, h('h1', { text: title }), h('p', { text: desc })),
    ...right, refreshBtn())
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

function banner(text, kind) {
  const k = kind || 'ok'
  return h('div', { class: `banner ${k}`, role: k === 'error' ? 'alert' : 'status', text })
}

/**
 * 站内确认弹窗（替代原生 confirm）：返回 Promise<boolean>。
 * opts: { title, message, confirmText, cancelText, danger }
 *   message 可为字符串或字符串数组（每项一段）；cancelText 传 null 只留确认按钮（提示用）。
 * Esc / 点遮罩 = 取消；默认焦点落在「取消」，避免回车误触破坏性操作。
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

function npcSelect(onChange, value) {
  if (!store.personas.length) {
    return h('div', { class: 'hint', text: '还没有角色卡 —— 去「角色卡」页新建一个 personas/{id}.json' })
  }
  const sel = h('select', { class: 'input narrow', id: 'npc-pick' },
    store.personas.map((p) => h('option', {
      value: p.id, text: p.name ? `${p.id} · ${p.name}` : p.id,
    })))
  sel.value = value || store.npcId || store.personas[0].id
  sel.addEventListener('change', () => { store.npcId = sel.value; onChange(sel.value) })
  return sel
}

// ── 成本面板（/api/state 的 usage 字段）─────────────────────

/**
 * 一个模型分组的用量行。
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
          : '模型目录里查不到这个模型的价格，所以只统计 token、不估算费用',
      })))
}

/** 一个时间段（今日 / 累计）的汇总块 —— 放进 usagePanel 的一张卡片里并排，不再各自成卡。 */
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
      h('div', null, '估算费用', h('b', {
        class: group.cost_usd === null ? 'usage-cost none' : 'usage-cost',
        text: fmtCost(group.cost_usd),
        title: group.cost_usd === null
          ? '所有调用都查不到模型价格 —— 只能给 token 数'
          : '按 OpenRouter 挂牌价估算，非实际账单',
      }))),
    // 有模型查不到价 → 说清楚，别让"费用"这一格看起来像全额
    unpriced
      ? h('p', { class: 'hint', text: `其中 ${unpriced} 个模型在目录里查不到价格，只统计了 token、未计入费用。` })
      : null,
    (group.models || []).map(usageModelRow))
}

/** 总览页的花费一行摘要 —— 明细与重置在「模型」页。 */
function usageSummaryLine(usage) {
  if (!usage) {
    return h('div', { class: 'hint', text: '后端还没返回 usage 字段 —— 重启服务后可见' })
  }
  const t = usage.today || {}
  const all = usage.total || {}
  if (!all.calls) {
    return h('div', { class: 'hint', text: '还没有调用记录 —— 聊一句就有了（详见「模型」页）' })
  }
  return h('div', null,
    h('div', { class: 'kv' },
      h('span', { class: 'k', text: '今日' }),
      h('span', { class: 'v', text: t.calls
        ? `${t.calls} 次　${fmtWindow(t.total_tokens)} token　${fmtCost(t.cost_usd)}`
        : '今天还没调用过' })),
    h('div', { class: 'kv' },
      h('span', { class: 'k', text: '累计' }),
      h('span', { class: 'v', text: `${all.calls} 次　${fmtWindow(all.total_tokens)} token　${fmtCost(all.cost_usd)}` })),
    h('p', { class: 'hint', text: '费用按 OpenRouter 挂牌价估算，非实际账单；按模型分组与重置见「模型」页。' }))
}

/**
 * 成本面板 —— 今日 + 累计并排在一张卡片里。
 * `onReset` 传进来才显示「重置统计」按钮（只有模型页给，避免总览页误触）。
 */
function usagePanel(usage, onReset) {
  if (!usage) {
    return card(
      h('div', { class: 'sec-title', text: '花费' }),
      h('div', { class: 'hint', text: '后端还没返回 usage 字段 —— 重启服务后可见' }))
  }
  // 估算口径的免责声明 —— 后端也在 note 里给了，前端只负责显示
  return card(
    h('div', { class: 'card-head' },
      h('div', { class: 'sec-title', text: '花费（估算）' }),
      onReset ? h('button', {
        class: 'btn tiny', icon: 'rotate', text: '重置统计',
        title: '清空 store/usage_ledger.jsonl（只清花费统计，不动聊天记录与记忆）',
        onclick: onReset,
      }) : null),
    h('div', { class: 'usage-grid' },
      usageGroup('今日', usage.today, '今天还没有调用过 LLM'),
      usageGroup('累计', usage.total, '还没有任何调用记录 —— 聊一句就有了')),
    usage.note ? h('p', { class: 'hint usage-note', text: usage.note }) : null)
}

function impClass(n) { return n >= 8 ? 'imp hi' : n >= 5 ? 'imp mid' : 'imp lo' }

// ── 页面：总览 ────────────────────────────────────────────

async function renderOverview(view) {
  view.replaceChildren(pageHead('总览', '服务器概况、NPC 与记忆/聊天体量'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  view.append(box)
  try {
    const state = store.state                      // route() 已 refreshGlobals() 拉过 /api/state
    if (!state) throw new Error('服务器状态不可用（/api/state 获取失败）')
    const npcs = await api('/api/npcs')
    const mods = Object.entries(state.mods || {})
    const totalMem = npcs.npcs.reduce((a, n) => a + (n.memory_entries || 0), 0)
    const totalMsg = npcs.npcs.reduce((a, n) => a + (n.chat_messages || 0), 0)
    const llm = llmSummary(state)
    const now = Date.now() / 1000
    const cards = [
      card(h('div', { class: 'metrics' },
        h('div', null, '模型', h('b', { text: llm.text, title: llm.title || null })),
        h('div', null, '思考档位', h('b', { text: state.reasoning_effort || '默认' })),
        h('div', null, 'NPC 数', h('b', { text: String(state.npcs) })),
        h('div', null, '记忆条数', h('b', { text: String(totalMem) })),
        h('div', null, '聊天消息', h('b', { text: String(totalMsg) })),
        h('div', null, '心跳超时', h('b', { text: `${state.heartbeat_timeout_s}s` })))),
      // 花费摘要：总览只看一眼，详情与重置在「模型」页
      card(
        h('div', { class: 'sec-title', text: '花费（估算）' }),
        usageSummaryLine(state.usage)),
      card(
        h('div', { class: 'sec-title', text: '运行环境' }),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'store' }), h('span', { class: 'v mono', text: state.store_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'personas' }), h('span', { class: 'v mono', text: state.persona_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'LLM 端点' }), h('span', { class: 'v', text: llmEndpointText(state) })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '已运行' }),
          h('span', { class: 'v', text: fmtUptime(state.uptime_s), title: `${state.uptime_s}s` })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'mod' }),
          h('span', { class: 'v', text: mods.length ? mods.map(([m, v]) => `${m}（${v.online ? '在线' : '离线'}，${v.actions} 动作）`).join('　') : '未报到' }))),
      card(
        h('div', { class: 'sec-title', text: '各 NPC' }),
        npcs.npcs.length
          ? npcs.npcs.map((n) => h('div', { class: 'kv' },
              h('span', { class: 'k', text: n.npc_id }),
              h('span', {
                class: 'v',
                text: n.error
                  ? `读取失败：${n.error}`
                  : `记忆 ${n.memory_entries} 条　聊天 ${n.chat_messages} 条　最后活动 ${n.last_activity ? fmtAgo(Math.max(0, now - n.last_activity)) : '—'}`,
                title: n.last_activity ? fmtClock(n.last_activity) : null,
              })))
          : h('div', { class: 'hint', text: '还没有 NPC —— personas/ 下加一个 JSON 就多一个' }))
    ]
    // 没配齐三件套 → 顶部一条红字说清缺什么（/api/talk 此时走角色卡 rules 兜底）
    if (!llm.ok) {
      cards.unshift(banner(
        `未接上大脑：${llm.title || llm.text}。未配齐时 /api/talk 走角色卡 rules 回复、不调用动作。`,
        'error'))
    }
    box.replaceChildren(...cards)
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}

// ── 页面：关系网（persona 的 relations 字段驱动，零依赖 SVG）──

const NODE_R = 36

function svgEl(tag, attrs, ...kids) {
  const node = document.createElementNS(SVG_NS, tag)
  applyAttrs(node, attrs, true)
  for (const kid of kids) if (kid) node.append(kid)
  return node
}

/** 分层布局：从度数最高的节点做 BFS 分层，同层成行（一行最多 6 个，超了自动换行）。
 *  位置完全确定、不抖动；节点多了也不重叠，配合滚轮缩放/拖拽平移看。
 *  无关系数据的孤立节点会各自成为一层，不会挤在一起。 */
function layeredLayout(nodes, edges) {
  const adj = {}
  nodes.forEach((n) => { adj[n.id] = [] })
  for (const e of edges) {
    if (e.source !== e.target && adj[e.source] && adj[e.target]) {
      adj[e.source].push(e.target)
      adj[e.target].push(e.source)
    }
  }
  const depth = {}
  // 从度数最高的开始（并列时按 id 定序，保证每次刷新位置一样）
  const seeds = nodes.map((n) => n.id).sort((a, b) => adj[b].length - adj[a].length || a.localeCompare(b))
  for (const seed of seeds) {
    if (depth[seed] !== undefined) continue
    depth[seed] = 0
    const queue = [seed]
    for (let i = 0; i < queue.length; i++) {
      for (const nb of adj[queue[i]]) {
        if (depth[nb] === undefined) { depth[nb] = depth[queue[i]] + 1; queue.push(nb) }
      }
    }
  }

  const COL_W = 168
  const ROW_H = 140
  const PER_ROW = 6
  const layers = new Map()
  for (const n of nodes) {
    const d = depth[n.id] || 0
    if (!layers.has(d)) layers.set(d, [])
    layers.get(d).push(n.id)
  }

  const pos = {}
  let y = 0
  for (const d of [...layers.keys()].sort((a, b) => a - b)) {
    const ids = layers.get(d).sort()
    ids.forEach((id, i) => {
      const row = Math.floor(i / PER_ROW)
      const col = i % PER_ROW
      const inRow = Math.min(PER_ROW, ids.length - row * PER_ROW)
      pos[id] = { x: (col - (inRow - 1) / 2) * COL_W, y: y + row * ROW_H }
    })
    y += Math.ceil(ids.length / PER_ROW) * ROW_H + 46      // 层间距
  }
  return pos
}

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))

/** 按节点包围盒收紧视图 —— 否则图会缩在画布中间一小团，标签小到看不清。
 *  pad 要盖住节点半径 + 节点下方的名字。 */
function tightViewBox(nodes, pos, pad = 80) {
  const xs = nodes.map((n) => pos[n.id].x)
  const ys = nodes.map((n) => pos[n.id].y)
  const x = Math.min(...xs) - pad
  const y = Math.min(...ys) - pad
  return {
    x, y,
    w: Math.max(...xs) + pad - x,
    h: Math.max(...ys) + pad - y,
  }
}

async function renderGraph(view) {
  view.replaceChildren(pageHead('关系网', 'personas/*.json 的 relations 字段（制作者手填）—— 没填就显示空态，大脑不编造关系'))
  const box = h('div', { class: 'graph-slot' }, stateBlock('', '加载中…'))
  view.append(box)
  let data
  try {
    data = await api('/api/relationships')
  } catch (e) {
    box.replaceChildren(loadFail(e))
    return
  }
  if (!data.nodes.length) {
    box.replaceChildren(h('div', { class: 'state' },
      h('p', { text: '还没有角色卡 —— personas/ 下加一个 JSON 就多一个角色' })))
    return
  }
  drawGraph(box, data)
}

// ── 关系图主体：drawGraph 的三个半边 ──────────────────────
// g = 一次关系图的可变状态袋（视图 / 节点位置 / 选中 / 聚焦 / 搜索词 / 指针拖拽），
// 交互绑定、内容渲染、检查器三个半边只依赖它 —— drawGraph 本体只做装配。

const GRAPH_MIN_SCALE = 0.3
const GRAPH_MAX_SCALE = 4
const ZOOM_STEP = 1.15            // 每次滚轮缩放系数
const DRAG_SLOP_PX = 4            // 小于这个位移算手抖，不算拖拽
const EDGE_LBL_CHAR_W = 6.6       // 关系标签估宽：半角字符（11px 字号，px）
const EDGE_LBL_CJK_W = 11         // 中文/全角按 11px 算 —— 用 label.length 会把中文标签算窄、溢出背景框
const EDGE_LBL_PAD = 12
const EDGE_LBL_CJK_RE = /[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]/

/** 关系标签估宽（px）：全角按 11px、半角按 6.6px，再加左右内边距。 */
function edgeLabelWidth(label) {
  let w = 0
  for (const ch of String(label)) w += EDGE_LBL_CJK_RE.test(ch) ? EDGE_LBL_CJK_W : EDGE_LBL_CHAR_W
  return Math.ceil(w) + EDGE_LBL_PAD
}

/** 搜索命中：名字 / id / 身份任一处包含搜索词（q 已小写）。 */
function graphHit(n, q) {
  return !q || `${n.name} ${n.id} ${n.identity || ''}`.toLowerCase().includes(q)
}

/** 聚焦时只留焦点节点和它的 1-hop 邻居。 */
function graphInFocus(id, focusId, edges) {
  if (!focusId) return true
  if (id === focusId) return true
  return edges.some((e) => (e.source === focusId && e.target === id)
    || (e.target === focusId && e.source === id))
}

function applyGraphView(g) {
  g.svg.setAttribute('viewBox', `${g.view.x} ${g.view.y} ${g.view.w} ${g.view.h}`)
}

/** 屏幕坐标 → 图坐标 + 归一化锚点 + 当前像素缩放比。
 *  必须还原 preserveAspectRatio=meet 留的黑边，否则缩放锚点会漂、拖动会跟手不准。 */
function graphAnchorAt(g, clientX, clientY) {
  const r = g.svg.getBoundingClientRect()
  const s = Math.min(r.width / g.view.w, r.height / g.view.h) || 1
  const nx = clamp((clientX - r.left - (r.width - g.view.w * s) / 2) / (g.view.w * s), 0, 1)
  const ny = clamp((clientY - r.top - (r.height - g.view.h * s) / 2) / (g.view.h * s), 0, 1)
  return { gx: g.view.x + nx * g.view.w, gy: g.view.y + ny * g.view.h, nx, ny, s }
}

function graphZoomAt(g, clientX, clientY, factor) {
  const a = graphAnchorAt(g, clientX, clientY)
  const scale = clamp((g.base.w / g.view.w) * factor, GRAPH_MIN_SCALE, GRAPH_MAX_SCALE)
  const w = g.base.w / scale
  const h = g.base.h / scale
  g.view = { x: a.gx - a.nx * w, y: a.gy - a.ny * h, w, h }
  applyGraphView(g)
}

/** 几何：边的端点随节点坐标实时算，节点一拖线就跟着动。 */
function graphEdgeGeom(g, e) {
  const a = g.pos[e.source]
  const b = g.pos[e.target]
  if (!a || !b) return null
  const dx = b.x - a.x
  const dy = b.y - a.y
  const len = Math.hypot(dx, dy) || 1
  const ux = dx / len
  const uy = dy / len
  const x1 = a.x + ux * NODE_R
  const y1 = a.y + uy * NODE_R
  const x2 = b.x - ux * (NODE_R + 4)
  const y2 = b.y - uy * (NODE_R + 4)
  return { x1, y1, x2, y2, mx: (x1 + x2) / 2, my: (y1 + y2) / 2 }
}

function graphPlaceEdge(g, ref) {
  const geom = graphEdgeGeom(g, ref.e)
  if (!geom) return
  ref.line.setAttribute('x1', geom.x1)
  ref.line.setAttribute('y1', geom.y1)
  ref.line.setAttribute('x2', geom.x2)
  ref.line.setAttribute('y2', geom.y2)
  ref.rect.setAttribute('x', geom.mx - ref.tw / 2)
  ref.rect.setAttribute('y', geom.my - 10)
  ref.text.setAttribute('x', geom.mx)
  ref.text.setAttribute('y', geom.my + 4)
}

function graphPlaceNode(g, id) {
  const el = g.nodeEls.get(id)
  if (el && g.pos[id]) el.setAttribute('transform', `translate(${g.pos[id].x},${g.pos[id].y})`)
}

// ── 头像：读文件 → data URI → POST → 节点改成图片 ──────────
// 上限取不到就跳过预检，交给服务端拒绝。

function pickAvatar(g, npcId) {
  const input = h('input', {
    type: 'file', accept: 'image/png,image/jpeg,image/webp,image/gif',
    style: 'display:none',
  })
  const cleanup = () => input.remove()
  input.addEventListener('change', () => {
    const file = input.files && input.files[0]
    cleanup()
    if (!file) return
    const cap = store.state && store.state.avatar_max_bytes
    if (cap && file.size > cap) {
      bannerFlash(g.canvas,
        `图片太大（${(file.size / 1048576).toFixed(1)} MB，上限 ${(cap / 1048576).toFixed(0)} MB）`, 'error')
      return
    }
    const reader = new FileReader()
    reader.onload = async () => {
      try {
        const r = await api(`/api/npcs/${encodeURIComponent(npcId)}/avatar`,
          { method: 'POST', body: { image: String(reader.result) } })
        if (g.byId[npcId]) g.byId[npcId].avatar = r.avatar
        renderGraphContent(g)
        bannerFlash(g.canvas, `已设置「${(g.byId[npcId] || {}).name || npcId}」的头像`, 'ok')
      } catch (e) { bannerFlash(g.canvas, e.message, 'error') }
    }
    reader.onerror = () => bannerFlash(g.canvas, '读取图片失败', 'error')
    reader.readAsDataURL(file)
  })
  input.addEventListener('cancel', cleanup)      // 用户取消时 change 不触发
  document.body.append(input)
  input.click()
}

async function removeAvatar(g, npcId) {
  try {
    await api(`/api/npcs/${encodeURIComponent(npcId)}/avatar`, { method: 'DELETE' })
    if (g.byId[npcId]) g.byId[npcId].avatar = null
    renderGraphContent(g)
    bannerFlash(g.canvas, '已移除头像', 'ok')
  } catch (e) { bannerFlash(g.canvas, e.message, 'error') }
}

/** 指针：空白处 = 平移画布；节点上 = 拖节点；双击空白 = 取消聚焦。 */
function bindGraphInteractions(g) {
  const svg = g.svg

  svg.addEventListener('wheel', (ev) => {
    ev.preventDefault()
    graphZoomAt(g, ev.clientX, ev.clientY, ev.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP)
  }, { passive: false })

  svg.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return
    g.suppressClick = false
    const nodeG = ev.target.closest && ev.target.closest('g.node')
    g.drag = nodeG
      ? { kind: 'node', id: nodeG.dataset.id, x: ev.clientX, y: ev.clientY,
          origin: { ...g.pos[nodeG.dataset.id] }, moved: false }
      : { kind: 'pan', x: ev.clientX, y: ev.clientY, vx: g.view.x, vy: g.view.y, moved: false }
    svg.setPointerCapture(ev.pointerId)
  })

  svg.addEventListener('pointermove', (ev) => {
    const drag = g.drag
    if (!drag) return
    const dx = ev.clientX - drag.x
    const dy = ev.clientY - drag.y
    if (!drag.moved && Math.hypot(dx, dy) < DRAG_SLOP_PX) return        // 手抖不算拖拽
    drag.moved = true
    const s = graphAnchorAt(g, ev.clientX, ev.clientY).s
    if (drag.kind === 'pan') {
      svg.classList.add('panning')
      g.view.x = drag.vx - dx / s
      g.view.y = drag.vy - dy / s
      applyGraphView(g)
      return
    }
    if (!g.pos[drag.id]) return
    g.pos[drag.id] = { x: drag.origin.x + dx / s, y: drag.origin.y + dy / s }
    graphPlaceNode(g, drag.id)
    for (const ref of g.edgeRefs) {
      if (ref.e.source === drag.id || ref.e.target === drag.id) graphPlaceEdge(g, ref)
    }
  })

  const endDrag = (ev) => {
    if (!g.drag) return
    g.suppressClick = g.drag.moved
    g.drag = null
    svg.classList.remove('panning')
    if (ev && svg.hasPointerCapture(ev.pointerId)) svg.releasePointerCapture(ev.pointerId)
  }
  svg.addEventListener('pointerup', endDrag)
  svg.addEventListener('pointercancel', endDrag)

  // 双击节点 = 聚焦（只留它和它的邻居）；双击空白 = 取消聚焦
  svg.addEventListener('dblclick', (ev) => {
    if (ev.target.closest && ev.target.closest('g.node')) return
    if (!g.focusId) return
    g.focusId = null
    renderGraphContent(g)
  })
}

/** 只重建图内容，**不动 view** —— 选中节点/搜索/聚焦时不该把缩放平移重置掉。 */
function renderGraphContent(g) {
  const { data } = g
  g.nodeEls = new Map()
  g.edgeRefs = []
  const q = g.query.trim().toLowerCase()
  const qRaw = g.query.trim()

  const defs = svgEl('defs')
  defs.append(
    svgEl('marker', {
      id: 'rel-arrow', viewBox: '0 0 10 10', refX: '9', refY: '5',
      markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse',
    }, svgEl('path', { d: 'M 0 0 L 10 5 L 0 10 z' })),
    svgEl('clipPath', { id: 'avatar-clip' }, svgEl('circle', { r: NODE_R })),
  )
  const parts = [defs]

  for (const e of data.edges) {
    if (!graphEdgeGeom(g, e)) continue
    const queryDim = Boolean(qRaw) && !(graphHit(g.byId[e.source] || {}, q) && graphHit(g.byId[e.target] || {}, q))
    const focusDim = Boolean(g.focusId) && e.source !== g.focusId && e.target !== g.focusId
    const grp = svgEl('g', { class: `edge${queryDim || focusDim ? ' dimmed' : ''}` })
    const line = svgEl('line', { 'marker-end': 'url(#rel-arrow)' })
    const label = e.weight === null || e.weight === undefined
      ? e.type : `${e.type} ${e.weight}`
    const tw = edgeLabelWidth(label)
    const rect = svgEl('rect', { class: 'lbl-bg', width: tw, height: 20, rx: 6 })
    const text = svgEl('text', { class: 'lbl' })
    text.textContent = label
    grp.append(line, rect, text)
    const ref = { e, line, rect, text, tw }
    graphPlaceEdge(g, ref)
    g.edgeRefs.push(ref)
    parts.push(grp)
  }

  for (const n of data.nodes) {
    const dim = !graphHit(n, q) || !graphInFocus(n.id, g.focusId, data.edges)
    const grp = svgEl('g', {
      class: `node${n.synthetic ? ' synthetic' : ''}${dim ? ' dimmed' : ''}`
        + `${n.id === g.selected ? ' on' : ''}${n.id === g.focusId ? ' focus' : ''}`,
      'data-id': n.id,
      onclick: () => {
        if (g.suppressClick) { g.suppressClick = false; return }   // 刚才是拖拽，不是点击
        g.selected = n.id === g.selected ? null : n.id
        renderGraphContent(g)
      },
      ondblclick: () => {
        g.selected = n.id
        g.focusId = g.focusId === n.id ? null : n.id
        renderGraphContent(g)
      },
    })
    const tip = svgEl('title')
    tip.textContent = `${n.name}（${n.id}）${n.identity ? ' · ' + n.identity : ''}`
    grp.append(tip, svgEl('circle', { r: NODE_R }))

    if (n.avatar) {
      grp.append(svgEl('image', {
        class: 'face', href: n.avatar,
        x: -NODE_R, y: -NODE_R, width: NODE_R * 2, height: NODE_R * 2,
        preserveAspectRatio: 'xMidYMid slice', 'clip-path': 'url(#avatar-clip)',
      }))
    } else {
      // 没头像 → 圆里一个「+」+ 一行小字，点开文件选择
      const plus = svgEl('text', { class: 'plus', y: -5 })
      plus.textContent = '+'
      const hint = svgEl('text', { class: 'add-hint', y: 15 })
      hint.textContent = '点击添加图片'
      grp.append(svgEl('g', {
        class: 'add-avatar',
        onclick: (ev) => {
          ev.stopPropagation()
          if (g.suppressClick) { g.suppressClick = false; return }
          pickAvatar(g, n.id)
        },
      }, plus, hint))
    }

    const nm = svgEl('text', { class: 'nm', y: NODE_R + 17 })
    nm.textContent = n.name || n.id
    grp.append(nm)
    g.nodeEls.set(n.id, grp)
    graphPlaceNode(g, n.id)          // 必须写入初始位置，否则节点全叠在原点
    parts.push(grp)
  }

  g.svg.replaceChildren(...parts)
  g.inspector.replaceChildren(...graphInspectorKids(g).filter(Boolean))
}

/** 右侧检查器的内容：全图概况 / 选中节点详情两套视图。 */
function graphInspectorKids(g) {
  const { data, byId } = g
  const nameOf = (id) => (byId[id] || {}).name || id
  if (!g.selected) {
    const kids = [
      h('h2', { text: '关系网' }),
      h('p', { class: 'sub', text: `${data.nodes.length} 个节点　${data.edges.length} 条关系` }),
      h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '数据来源' }),
        h('p', { class: 'sub', text: data.source === 'persona'
          ? '角色卡里的 relations 字段（制作者手填）'
          : '还没有任何关系数据' })),
      h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '操作' }),
        h('p', { class: 'sub', text: '滚轮缩放 · 拖拽空白处平移 · 拖节点调位置 · 双击节点聚焦看它的邻居' })),
    ]
    if (g.focusId) {
      kids.push(h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '聚焦中' }),
        h('div', { class: 'fld-row' },
          h('span', { class: 'chip on', text: `只显示「${nameOf(g.focusId)}」的邻居` }),
          h('button', {
            class: 'btn tiny', icon: 'x', text: '取消聚焦',
            onclick: () => { g.focusId = null; renderGraphContent(g) },
          }))))
    }
    if (data.source === 'none') {
      kids.push(h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '怎么加' }),
        h('div', { class: 'quiet-note' },
          h('div', { text: '在 personas/{id}.json 里加可选字段：' }),
          h('div', { class: 'dbg-box', text: '"relations": [\n  { "who": "ali", "how": "师徒", "weight": 0.8 }\n]' }))))
    }
    return kids
  }

  const node = byId[g.selected]
  const out = data.edges.filter((e) => e.source === g.selected)
  const inc = data.edges.filter((e) => e.target === g.selected)
  // 注意：replaceChildren 会把 null 变成字面量 "null" 文本节点 —— 调用方已统一滤掉
  return [
    h('h2', { text: node.name || node.id }),
    h('p', { class: 'sub', text: node.synthetic ? `${node.id}（合成节点：不在角色卡里）` : node.id }),
    node.identity
      ? h('div', { class: 'sec' },
          h('div', { class: 'sec-title', text: '身份' }), h('p', { class: 'sub', text: node.identity }))
      : null,
    h('div', { class: 'sec' },
      h('div', { class: 'sec-title', text: `发出的关系 ${out.length}` }),
      ...(out.length ? out.map((e) => h('div', { class: 'rel-row' },
        h('span', { class: 'arrow', text: '→' }),
        h('span', { class: 'chip', text: e.type }),
        h('span', { text: nameOf(e.target) })))
        : [h('div', { class: 'hint', text: '无' })])),
    h('div', { class: 'sec' },
      h('div', { class: 'sec-title', text: `收到的关系 ${inc.length}` }),
      ...(inc.length ? inc.map((e) => h('div', { class: 'rel-row' },
        h('span', { text: nameOf(e.source) }),
        h('span', { class: 'chip', text: e.type }),
        h('span', { class: 'arrow', text: '→' })))
        : [h('div', { class: 'hint', text: '无' })])),
    h('div', { class: 'inspector-actions' },
      h('button', {
        class: 'btn tiny', icon: 'image', text: node.avatar ? '换头像' : '添加头像',
        onclick: () => pickAvatar(g, node.id),
      }),
      node.avatar
        ? h('button', { class: 'btn tiny danger', icon: 'trash', text: '移除头像', onclick: () => removeAvatar(g, node.id) })
        : null,
      h('button', {
        class: 'btn tiny', icon: 'focus', text: '只看它的邻居',
        onclick: () => { g.focusId = node.id; renderGraphContent(g) },
      }),
      h('button', {
        class: 'btn tiny', icon: 'arrow-right', text: '去「角色卡」页编辑',
        onclick: () => { location.hash = '#/personas' },
      })),
  ]
}

function drawGraph(box, data) {
  const basePos = layeredLayout(data.nodes, data.edges)
  const byId = {}
  data.nodes.forEach((n) => { byId[n.id] = n })
  const g = {
    data, byId, basePos,
    base: tightViewBox(data.nodes, basePos),   // 初始视图（「复位」也回到这里）
    pos: {},
    view: null,
    selected: null,
    focusId: null,
    query: '',
    nodeEls: new Map(),
    edgeRefs: [],
    suppressClick: false,
    drag: null,
    svg: svgEl('svg', { class: 'graph-svg', preserveAspectRatio: 'xMidYMid meet' }),
    inspector: h('div', { class: 'inspector' }),
    canvas: h('div', { class: 'graph-canvas' }),
  }
  for (const id of Object.keys(basePos)) g.pos[id] = { ...basePos[id] }
  g.view = { ...g.base }

  const resetAll = () => {
    g.pos = {}
    for (const id of Object.keys(g.basePos)) g.pos[id] = { ...g.basePos[id] }
    g.view = { ...g.base }
    applyGraphView(g)
    renderGraphContent(g)
  }
  const toolbar = h('div', { class: 'toolbar' },
    h('input', {
      class: 'input', placeholder: '搜索角色…', style: 'width:180px',
      oninput: (ev) => { g.query = ev.target.value; renderGraphContent(g) },
    }),
    h('button', { class: 'btn', icon: 'locate', text: '复位', title: '视图与节点位置都回到初始', onclick: resetAll }),
    h('button', { class: 'btn', icon: 'refresh', text: '刷新', onclick: () => route() }),
    h('span', { class: 'hint', text: '滚轮缩放 · 拖拽空白处平移 · 拖节点调位置 · 双击节点聚焦' }))

  bindGraphInteractions(g)
  g.canvas.replaceChildren(toolbar, g.svg)
  renderGraphContent(g)
  applyGraphView(g)
  box.replaceChildren(h('div', { class: 'graph-wrap' }, g.canvas, g.inspector))
}

// ── 页面：Mod / 能力清单 ──────────────────────────────────

async function renderMods(view) {
  view.replaceChildren(pageHead('Mod / 能力清单', '白名单即唯一闸门：只有这里声明过、且给了执行接口的动作，大脑才可能调用'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  view.append(box)

  const modName = h('input', { class: 'input narrow', placeholder: 'mod 名，如 mygame' })
  const executeUrl = h('input', {
    class: 'input',
    placeholder: 'http://127.0.0.1:8766/execute（执行接口；不填 = 该 mod 没有可执行的动作）',
  })
  const actionsJson = h('textarea', {
    class: 'input', rows: '6',
    placeholder: '[\n  {"name":"cook","desc":"用厨房做饭","params":{"dish":"菜名(字符串)"}}\n]',
  })
  const compose = h('div', { class: 'mem-compose' },
    h('div', { class: 'fld-row' },
      h('label', { class: 'fld' }, h('span', { text: '模拟报到（POST /api/capabilities）' }), modName),
      h('button', {
        class: 'btn primary', icon: 'broadcast', text: '报到',
        onclick: async (ev) => {
          try {
            const actions = JSON.parse(actionsJson.value || '[]')
            const body = { mod: modName.value.trim(), actions }
            if (executeUrl.value.trim()) body.execute_url = executeUrl.value.trim()
            const r = await api('/api/capabilities', { method: 'POST', body })
            // 走全局 flash + route()：直接 bannerFlash(box) 会被下面整页重渲染冲掉
            store.flash = { text: `已登记 ${r.mod}：${r.actions.join(' / ')}`, kind: 'ok' }
            await route()
          } catch (e) { bannerFlash(box, e.message, 'error') }
        },
      })),
    h('label', { class: 'fld' }, h('span', { text: '执行接口地址（可选）' }), executeUrl),
    h('label', { class: 'fld' }, h('span', { text: '动作清单 JSON' }), actionsJson))

  try {
    const data = await api('/api/capabilities')
    const mods = Object.entries(data.mods || {})
    box.replaceChildren(
      compose,
      ...(mods.length ? mods.map(([name, m]) => card(
        h('div', { class: 'sec-title' },
          h('span', { class: 'dot', style: m.online ? 'background:var(--green)' : 'background:var(--text-faint)' }),
          ` ${name}　${m.online ? '在线' : '离线（心跳超时 → 不调任何动作）'}　最后心跳 ${fmtAgo(m.last_seen_s_ago)}`),
        h('div', { class: 'kv' },
          h('span', { class: 'k', text: '执行接口' }),
          h('span', { class: 'v', text: m.execute_url || '（没给执行接口 → 大脑不会调它的任何动作）' })),
        h('div', { class: 'chips' }, (m.actions || []).map((a) => h('span', { class: 'chip', text: a.name }))),
        ...(m.actions || []).map((a) => h('div', { class: 'kv' },
          h('span', { class: 'k', text: a.name }),
          h('span', { class: 'v', text: `${a.desc || ''}${a.params && Object.keys(a.params).length ? `　参数：${Object.entries(a.params).map(([k, v]) => `${k}=${v}`).join('，')}` : ''}` })))))
        : [card(
            h('div', { class: 'hint', text: `还没有 mod 报到（心跳超时 ${data.heartbeat_timeout_s}s）。上面表单可以模拟一次报到。` }))]))
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}

const FLASH_MS = 4000        // 一次性提示的停留时长

function bannerFlash(host, text, kind) {
  const b = banner(text, kind)
  host.prepend(b)
  // 先淡出再移除，避免 4 秒后「啪」地消失
  setTimeout(() => {
    b.classList.add('leaving')
    setTimeout(() => b.remove(), 220)
  }, FLASH_MS)
}

// ── 页面：记忆卡 ──────────────────────────────────────────

async function renderMemory(view) {
  view.replaceChildren(pageHead('记忆卡', 'store/{id}_memory.json —— 「人工手改」的界面（条目级增删改在这）'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  const picker = h('div', { class: 'filter-row' },
    h('label', { class: 'hint', for: 'npc-pick', text: 'NPC：' }),
    npcSelect((id) => loadMemory(box, id), store.npcId))
  view.append(picker, box)
  await loadMemory(box, store.npcId)
}

async function loadMemory(box, npcId) {
  if (!npcId) { box.replaceChildren(banner('先建一张角色卡', 'error')); return }
  try {
    const data = await api(`/api/npcs/${npcId}/memory`)
    const compose = h('div', { class: 'mem-compose' },
      h('div', { class: 'fld-row' },
        h('label', { class: 'fld grow' }, h('span', { text: '内容' }),
          h('input', { class: 'input', id: 'mem-content', placeholder: '要记住的事' })),
        h('label', { class: 'fld' }, h('span', { text: '重要性 0-9' }),
          h('input', { class: 'input x-narrow', id: 'mem-imp', type: 'number', min: '0', max: '9', value: '5' })),
        h('label', { class: 'fld' }, h('span', { text: '分类' }),
          h('input', { class: 'input narrow', id: 'mem-cat', placeholder: 'general' })),
        h('button', {
          class: 'btn primary', icon: 'plus', text: '添加',
          onclick: async () => {
            try {
              await api(`/api/npcs/${npcId}/memory`, {
                method: 'POST',
                body: {
                  content: $('#mem-content', box).value,
                  importance: Number($('#mem-imp', box).value || 5),
                  category: $('#mem-cat', box).value || undefined,
                },
              })
              loadMemory(box, npcId)
            } catch (e) { bannerFlash(box, e.message, 'error') }
          },
        })))

    const rows = data.entries.map((e) => memoryRow(box, npcId, e))
    box.replaceChildren(compose,
      h('p', { class: 'hint', text: `${data.count} 条` }),
      ...(rows.length ? rows : [h('div', { class: 'state' }, h('p', { text: '这张记忆卡还是空的' }))]))
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}

function memoryRow(box, npcId, entry) {
  const meta = h('div', { class: 'mem-meta' },
    h('span', { class: impClass(entry.importance), text: `imp ${entry.importance}` }),
    h('span', { class: 'chip', text: entry.category }),
    h('span', { text: `${entry.age_hours}h 前` }),
    h('span', { text: fmtClock(entry.created_at) }))

  const row = h('div', { class: 'card mem-row' },
    h('code', { class: 'mem-id', text: entry.id.slice(0, 6), title: `完整 id：${entry.id}` }),
    h('div', { class: 'mem-main' },
      h('div', { class: 'mem-content', text: entry.content }),
      meta),
    h('div', { class: 'mem-actions' },
      h('button', {
        class: 'btn tiny', icon: 'edit', text: '编辑',
        onclick: () => row.replaceWith(editRow(box, npcId, entry)),
      }),
      h('button', {
        class: 'btn tiny danger', icon: 'trash', text: '删除',
        onclick: async () => {
          const ok = await confirmDialog({
            title: '删除这条记忆？',
            message: '删除后不可撤销，这条内容会从记忆卡里移除。',
            confirmText: '删除',
            danger: true,
          })
          if (!ok) return
          try {
            await api(`/api/npcs/${npcId}/memory/${entry.id}`, { method: 'DELETE' })
            loadMemory(box, npcId)
          } catch (e) { bannerFlash(box, e.message, 'error') }
        },
      })))
  return row
}

function editRow(box, npcId, entry) {
  const content = h('textarea', { class: 'input', rows: '3', value: entry.content })
  const imp = h('input', { class: 'input x-narrow', type: 'number', min: '0', max: '9', value: String(entry.importance) })
  const cat = h('input', { class: 'input narrow', value: entry.category })
  return h('div', { class: 'card mem-row editing' },
    h('div', { class: 'mem-main' },
      content,
      h('div', { class: 'fld-row' },
        h('label', { class: 'fld' }, h('span', { text: '重要性' }), imp),
        h('label', { class: 'fld' }, h('span', { text: '分类' }), cat))),
    h('div', { class: 'mem-actions' },
      h('button', {
        class: 'btn tiny primary', icon: 'check', text: '保存',
        onclick: async () => {
          try {
            await api(`/api/npcs/${npcId}/memory/${entry.id}`, {
              method: 'PUT',
              body: {
                content: content.value, importance: Number(imp.value),
                category: cat.value,
              },
            })
            loadMemory(box, npcId)
          } catch (e) { bannerFlash(box, e.message, 'error') }
        },
      }),
      h('button', { class: 'btn tiny', icon: 'x', text: '取消', onclick: () => loadMemory(box, npcId) })))
}

// ── 页面：聊天记录 ────────────────────────────────────────

// 聊天记录每页条数（请求 limit 与「加载更早」的步进共用，别再各写一个 200）
const CHAT_PAGE_SIZE = 200

async function renderChat(view) {
  // 压缩阈值由 NPC_SUMMARY_RATIO / NPC_SUMMARY_KEEP_RECENT 决定（/api/state 下发），页面不写死
  const s = store.state || {}
  const threshold = (s.summary_ratio != null && s.summary_keep_recent != null)
    ? `提示用到上下文窗口 ${Math.round(s.summary_ratio * 100)}% 时旧轮次被压成摘要（保留最近 ${s.summary_keep_recent} 轮）`
    : '提示超压缩阈值时旧轮次被压成摘要（阈值见 /api/state）'
  view.replaceChildren(pageHead('聊天记录', `store/{id}_chat.jsonl —— 逐轮追加；${threshold}`))

  const box = h('div', { class: 'chat-section' }, stateBlock('', '加载中…'))
  const archivesHost = h('div', { class: 'archive-section' })
  const scroll = h('div', { class: 'mem-list' }, box, archivesHost)

  const archiveBtn = h('button', {
    class: 'btn', icon: 'archive', text: '归档',
    title: '把当前聊天记录与滚动摘要移入归档并清空（之后可查看或恢复）',
  })
  const deleteBtn = h('button', {
    class: 'btn danger-solid', icon: 'trash', text: '删除',
    title: '永久删除当前聊天记录与滚动摘要（记忆卡不受影响）',
  })
  const syncActions = (npcId) => {
    archiveBtn.disabled = !npcId
    deleteBtn.disabled = !npcId
  }
  const refresh = async (npcId) => {
    await loadChat(box, npcId, 0)
    await loadArchives(archivesHost, npcId)
  }

  archiveBtn.addEventListener('click', async () => {
    const npcId = store.npcId
    if (!npcId) return
    const ok = await confirmDialog({
      title: '归档当前聊天记录？',
      message: [
        '当前聊天记录与滚动摘要会移入归档并清空，NPC 之后的对话从空白开始。',
        '记忆卡不受影响；归档后可在本页下方查看、恢复或删除。',
      ],
      confirmText: '归档',
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat/archive`, { method: 'POST' })
      await refresh(npcId)
      bannerFlash(box, '已归档，当前聊天记录已清空', 'ok')
    } catch (e) { bannerFlash(box, e.message, 'error') }
  })

  deleteBtn.addEventListener('click', async () => {
    const npcId = store.npcId
    if (!npcId) return
    const ok = await confirmDialog({
      title: '删除全部聊天记录？',
      message: [
        '将永久删除该 NPC 的全部聊天记录与滚动摘要，不可撤销。',
        '记忆卡不受影响。',
      ],
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat`, { method: 'DELETE' })
      await refresh(npcId)
      bannerFlash(box, '聊天记录已删除', 'ok')
    } catch (e) { bannerFlash(box, e.message, 'error') }
  })

  const picker = npcSelect((id) => { syncActions(id); refresh(id) }, store.npcId)
  syncActions(store.personas.length ? (store.npcId || store.personas[0].id) : '')
  view.append(
    h('div', { class: 'filter-row' },
      h('label', { class: 'hint', for: 'npc-pick', text: 'NPC：' }),
      picker,
      h('span', { class: 'spacer' }),
      archiveBtn, deleteBtn),
    scroll)
  await refresh(store.npcId)
}

function chatTurnRow(m) {
  const isMe = m.role === 'user'
  const tools = Array.isArray(m.tools) ? m.tools : []
  // 工具调用记录：只在助手气泡下面加一行（名称 + 成功/失败 + 耗时）
  const toolLine = !isMe && tools.length
    ? h('div', { class: 'turn-tools' },
        h('span', { text: '工具调用：' }),
        ...tools.map((t) => h('span', {
          class: t.ok ? 'tool-chip ok' : 'tool-chip bad',
          title: `${t.kind || 'tool'} · ${t.status || (t.ok ? 'ok' : 'failed')} · ${fmtMs(t.ms)}`,
          text: `${t.name} ${t.ok ? '成功' : '失败'} ${fmtMs(t.ms)}`,
        })))
    : null
  return h('div', { class: 'turn' },
    h('div', { class: isMe ? 'bubble me' : 'bubble npc', text: m.content }),
    toolLine,
    h('div', { class: isMe ? 'turn-meta me' : 'turn-meta npc', text: `${isMe ? '玩家' : 'NPC'}　${fmtClock(m.ts)}` }))
}

function chatSummaryCard(d) {
  const pct = Math.min(100, (d.estimated_tokens / d.summary_threshold) * 100)
  return card(
    h('div', { class: 'sec-title', text: `摘要状态　${d.estimated_tokens} / ${d.summary_threshold} token（提示超限触发滚动摘要）` }),
    h('div', { class: 'bar' }, h('i', { style: `width:${pct}%` })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '已折进摘要' }),
      h('span', { class: 'v', text: `${d.summary.covered} 条消息` })),
    d.summary.summary
      ? h('div', { class: 'dbg-box', text: d.summary.summary })
      : h('div', { class: 'hint', text: '还没有摘要（未到压缩阈值）' }))
}

/** 加载聊天记录。offset = 已看过的最新条数；append=true 时把更早的一页 prepend 到上方
 *  （不再整页替换，阅读位置靠 scrollTop 补偿保持不动）。
 *  box._chatSeq 防切 NPC 后旧请求迟到覆盖新选择。 */
async function loadChat(box, npcId, offset, append = false) {
  if (!npcId) { box.replaceChildren(banner('先建一张角色卡', 'error')); return }
  const seq = (box._chatSeq = (box._chatSeq || 0) + 1)
  const moreHost = append ? box.querySelector('.chat-more') : null
  const moreBtn = moreHost && moreHost.querySelector('button')
  if (moreBtn) moreBtn.disabled = true
  try {
    const d = await api(`/api/npcs/${npcId}/chat?limit=${CHAT_PAGE_SIZE}&offset=${offset}`)
    if (seq !== box._chatSeq) return
    const startNo = Math.max(0, d.total - offset - d.turns.length) + 1
    const endNo = append ? d.total : d.total - offset
    const hintText = `共 ${d.total} 条消息，已显示第 ${startNo}–${endNo} 条${append ? '（更早的在上方）' : ''}`
    const hasMore = offset + d.limit < d.total

    if (append && moreHost) {
      const turnsHost = box.querySelector('.chat-turns')
      const scroller = box.closest('.mem-list')
      const fromBottom = scroller ? scroller.scrollHeight - scroller.scrollTop : 0
      if (turnsHost) turnsHost.prepend(...d.turns.map(chatTurnRow))
      const hintEl = box.querySelector('.chat-range')
      if (hintEl) hintEl.textContent = hintText
      moreHost.replaceChildren(hasMore
        ? h('button', { class: 'btn load-more', icon: 'chevron-down', text: '加载更早', onclick: () => loadChat(box, npcId, offset + d.limit, true) })
        : h('div', { class: 'act-end', text: '没有更早的了' }))
      if (scroller) scroller.scrollTop = scroller.scrollHeight - fromBottom   // 视口停在原来看的位置
      return
    }

    const turns = d.turns.map(chatTurnRow)
    const kids = [
      chatSummaryCard(d),
      ...(turns.length ? [h('p', { class: 'hint chat-range', text: hintText })] : []),
      h('div', { class: 'chat-turns' },
        ...(turns.length ? turns : [h('div', { class: 'state' }, h('p', { text: '还没有聊天记录' }))])),
      h('div', { class: 'chat-more' }, hasMore
        ? h('button', { class: 'btn load-more', icon: 'chevron-down', text: '加载更早', onclick: () => loadChat(box, npcId, offset + d.limit, true) })
        : h('div', { class: 'act-end', text: '没有更早的了' })),
    ]
    box.replaceChildren(...kids)
  } catch (e) {
    if (seq !== box._chatSeq) return
    if (append) {
      if (moreBtn) moreBtn.disabled = false
      if (moreHost && !moreHost.querySelector('.hint')) {
        moreHost.prepend(h('p', { class: 'hint', text: `加载更早失败：${e.message}` }))
      }
    } else {
      box.replaceChildren(loadFail(e))
    }
  }
}

/** 加载该 NPC 的归档列表（时间倒序）；每行可查看 / 恢复 / 删除。 */
async function loadArchives(host, npcId) {
  const seq = (host._archSeq = (host._archSeq || 0) + 1)
  if (!npcId) { host.replaceChildren(); return }
  try {
    const d = await api(`/api/npcs/${npcId}/chat/archives`)
    if (seq !== host._archSeq) return
    const rows = d.archives.map((a) => archiveRow(host, npcId, a))
    host.replaceChildren(
      h('div', { class: 'sec-title', text: `归档记录（${d.count}）` }),
      ...(rows.length ? rows : [h('div', { class: 'state' }, h('p', { text: '还没有归档的聊天记录' }))]))
  } catch (e) {
    if (seq !== host._archSeq) return
    host.replaceChildren(banner(`归档列表加载失败：${e.message}`, 'error'))
  }
}

function archiveMoreBtn(host, npcId, archiveId, offset, limit, hasMore) {
  return hasMore
    ? h('button', {
        class: 'btn load-more', icon: 'chevron-down', text: '加载更早',
        onclick: () => loadArchiveDetail(host, npcId, archiveId, offset + limit, true),
      })
    : h('div', { class: 'act-end', text: '没有更早的了' })
}

/** 归档内容查看器（分页口径同当前聊天记录；只在展开时加载）。 */
async function loadArchiveDetail(host, npcId, archiveId, offset = 0, append = false) {
  const seq = (host._detailSeq = (host._detailSeq || 0) + 1)
  try {
    const d = await api(`/api/npcs/${npcId}/chat/archives/${encodeURIComponent(archiveId)}?limit=${CHAT_PAGE_SIZE}&offset=${offset}`)
    if (seq !== host._detailSeq) return
    const startNo = Math.max(0, d.total - offset - d.turns.length) + 1
    const endNo = d.total - offset
    const hintText = `共 ${d.total} 条消息，已显示第 ${startNo}–${endNo} 条${append ? '（更早的在上方）' : ''}`
    const hasMore = offset + d.limit < d.total
    if (append) {
      const turnsHost = host.querySelector('.chat-turns')
      const scroller = host.closest('.mem-list')
      const fromBottom = scroller ? scroller.scrollHeight - scroller.scrollTop : 0
      if (turnsHost) turnsHost.prepend(...d.turns.map(chatTurnRow))
      const hintEl = host.querySelector('.archive-range')
      if (hintEl) hintEl.textContent = hintText
      const moreHost = host.querySelector('.archive-more')
      if (moreHost) moreHost.replaceChildren(archiveMoreBtn(host, npcId, archiveId, offset, d.limit, hasMore))
      if (scroller) scroller.scrollTop = scroller.scrollHeight - fromBottom
      return
    }
    const turns = d.turns.map(chatTurnRow)
    host.replaceChildren(
      d.summary && d.summary.summary
        ? h('div', { class: 'dbg-box', text: `摘要：${d.summary.summary}` })
        : null,
      h('p', { class: 'hint archive-range', text: hintText }),
      h('div', { class: 'chat-turns' },
        ...(turns.length ? turns : [h('div', { class: 'state' }, h('p', { text: '这份归档没有消息' }))])),
      h('div', { class: 'archive-more' }, archiveMoreBtn(host, npcId, archiveId, offset, d.limit, hasMore)))
  } catch (e) {
    if (seq !== host._detailSeq) return
    host.replaceChildren(banner(`归档加载失败：${e.message}`, 'error'))
    return false
  }
  return true
}

function archiveRow(host, npcId, a) {
  const detail = h('div', { class: 'archive-detail', hidden: true })
  const viewBtn = h('button', { class: 'btn tiny', icon: 'message', text: '查看' })
  const restoreBtn = h('button', { class: 'btn tiny', icon: 'rotate', text: '恢复' })
  const deleteBtn = h('button', {
    class: 'btn tiny danger', icon: 'trash', text: '删除',
    title: '永久删除这份归档（当前聊天记录与记忆卡不受影响）',
  })
  let open = false
  let loaded = false

  viewBtn.addEventListener('click', async () => {
    open = !open
    detail.hidden = !open
    setLabel(viewBtn, open ? '收起' : '查看')
    if (open && !loaded) {
      detail.replaceChildren(stateBlock('', '加载中…'))
      loaded = await loadArchiveDetail(detail, npcId, a.id)
    }
  })

  restoreBtn.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: '用这份归档覆盖当前聊天记录？',
      message: [
        `将把 ${fmtClock(a.archived_at)} 的归档（${a.messages} 条消息）恢复为当前聊天记录，并覆盖当前的聊天记录与滚动摘要。`,
        '归档本身会保留；记忆卡不受影响。',
      ],
      confirmText: '恢复',
      danger: true,
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat/archives/${encodeURIComponent(a.id)}/restore`, { method: 'POST' })
      const chatBox = host.closest('.mem-list')?.querySelector('.chat-section')
      await loadChat(chatBox, npcId, 0)
      await loadArchives(host, npcId)
      if (chatBox) bannerFlash(chatBox, '已恢复归档为当前聊天记录', 'ok')
    } catch (e) { bannerFlash(host, e.message, 'error') }
  })

  deleteBtn.addEventListener('click', async () => {
    const ok = await confirmDialog({
      title: '永久删除这份归档？',
      message: [
        `将永久删除 ${fmtClock(a.archived_at)} 的归档（${a.messages} 条消息${a.has_summary ? '及滚动摘要' : ''}）。`,
        '删除后不可恢复；当前聊天记录与记忆卡不受影响。',
      ],
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat/archives/${encodeURIComponent(a.id)}`, { method: 'DELETE' })
      await loadArchives(host, npcId)
      bannerFlash(host, '归档已删除', 'ok')
    } catch (e) { bannerFlash(host, e.message, 'error') }
  })

  return h('div', { class: 'card archive-row' },
    h('div', { class: 'archive-head' },
      h('div', { class: 'mem-main' },
        h('div', { class: 'archive-title', text: `归档于 ${fmtClock(a.archived_at)}` }),
        h('div', {
          class: 'hint',
          text: `${a.messages} 条消息 · ${a.has_summary ? '含滚动摘要' : '无摘要'}${a.summary_preview ? ` · ${a.summary_preview}` : ''}`,
        })),
      h('div', { class: 'mem-actions' }, viewBtn, restoreBtn, deleteBtn)),
    detail)
}

// ── 页面：试对话（真流式 + 回报闭环）──────────────────────

let playBusy = false

async function renderPlay(view) {
  let activeAbort = null          // 当前流式请求的 AbortController（停止按钮 / 清屏用）
  let activeSend = null           // 当前 send() 的 Promise（清屏前等它收尾，避免已中止回合的记录残留）
  let historySeq = 0              // 加载试对话历史的竞态序号
  const playEmpty = () => h('div', { class: 'state' },
    h('p', { text: '选好 NPC，发一句话试试。流式台词会实时出现在这里。' }))
  const turns = h('div', { class: 'turns', id: 'play-turns' }, playEmpty())
  const framesBox = h('div', { class: 'dbg-box', id: 'play-frames', text: '帧序列会显示在这里' })

  // 试对话是独立窗口：历史存 store/{id}_play_chat.jsonl，与主「聊天记录」互不混用
  async function loadHistory(npcId) {
    const seq = ++historySeq
    if (!npcId) { turns.replaceChildren(playEmpty()); return }
    try {
      const d = await api(`/api/npcs/${npcId}/chat?channel=play&limit=${CHAT_PAGE_SIZE}`)
      if (seq !== historySeq) return
      if (!d.turns.length) { turns.replaceChildren(playEmpty()); return }
      turns.replaceChildren(...d.turns.map(chatTurnRow))
      turns.scrollTop = turns.scrollHeight
    } catch (e) {
      if (seq !== historySeq) return
      turns.replaceChildren(banner(`试对话记录加载失败：${e.message}`, 'error'))
    }
  }

  // 清屏 = 清显示 + 删后端试对话记录（上下文归零）；主聊天记录 / 记忆卡不动
  async function clearPlay() {
    const npcId = store.npcId
    if (!npcId) { turns.replaceChildren(playEmpty()); framesBox.textContent = '帧序列会显示在这里'; return }
    const ok = await confirmDialog({
      title: '清屏并清空试对话记录？',
      message: [
        '会清空试对话窗口的显示，并删除该 NPC 在试对话里的后端聊天记录与滚动摘要，之后上下文从头开始。',
        '主「聊天记录」页与记忆卡不受影响。',
      ],
      confirmText: '清屏并清空',
      danger: true,
    })
    if (!ok) return
    if (activeAbort) activeAbort.abort()      // 流式中清屏：先中止当前请求
    if (activeSend) { try { await activeSend } catch (_) { } }
    try {
      await api(`/api/npcs/${npcId}/chat?channel=play`, { method: 'DELETE' })
    } catch (e) {
      if (e.status !== 404) {        // 404 = 后端本来就没有记录，等同清空成功
        bannerFlash(turns, `清空试对话记录失败：${e.message}`, 'error')
        return
      }
    }
    turns.replaceChildren(playEmpty())
    framesBox.textContent = '帧序列会显示在这里'
    bannerFlash(turns, '已清空试对话记录（上下文已归零）', 'ok')
  }

  view.replaceChildren(pageHead('试对话（独立窗口）',
    'POST /api/talk 真流式（delta / action / audio / done）；试对话单独存 store/{id}_play_chat.jsonl，不混入主「聊天记录」；动作由大脑同步调 mod 执行（结果不写记忆卡，只回到本轮上下文）',
    h('button', { class: 'btn', icon: 'eraser', text: '清屏', onclick: () => { clearPlay() } })))

  const input = h('textarea', { class: 'input', rows: '2', placeholder: '玩家说的话（Ctrl+Enter 发送）' })
  const sendBtn = h('button', {
    class: 'btn primary', icon: 'send', text: '发送',
    onclick: () => { activeSend = send() },
  })
  const stopBtn = h('button', {
    class: 'btn', icon: 'stop', text: '停止', disabled: true,
    title: '中止当前流式请求（已经收到的台词保留）',
    onclick: () => activeAbort?.abort(),
  })
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); activeSend = send() }
  })

  const obs = h('textarea', { class: 'input', rows: '4', placeholder: '观测载荷（自由格式，可留空）\n{\n  "summary": "玩家在厨房，刚下班",\n  "nearby": ["玩家", "冰箱"]\n}' })
  const ttsReady = Boolean(store.state && store.state.tts)
  const voiceOn = h('input', { type: 'checkbox' })
  if (!ttsReady) voiceOn.disabled = true

  // mod 选择：只把在线 mod 传给 /api/talk。
  // 传离线 mod 会刷新它的心跳（后端 touch），页面上会假装在线 —— 离线项直接禁用。
  const modsState = (store.state && store.state.mods) || {}
  const modNames = Object.keys(modsState)
  const onlineMods = modNames.filter((m) => modsState[m].online)
  let modChoice = onlineMods[0] || ''
  const modSelect = modNames.length
    ? h('select', { class: 'input', style: 'width:100%' },
        h('option', { value: '', text: onlineMods.length ? '不指定（仅一个在线 mod 时自动用它）' : '不指定（当前没有在线 mod）' }),
        ...modNames.map((m) => h('option', {
          value: m,
          text: `${m}（${modsState[m].online ? '在线' : '离线'} · ${modsState[m].actions} 动作）`,
          disabled: !modsState[m].online,
        })))
    : h('span', { class: 'hint', text: '还没有 mod 报到 —— 去「Mod / 能力」页模拟一次' })
  if (modNames.length) {
    modSelect.value = modChoice
    modSelect.addEventListener('change', () => { modChoice = modSelect.value })
  }

  const debug = h('div', { class: 'play-debug', id: 'play-debug' },
    h('div', { class: 'sec-title', text: '调试' }),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: 'NPC' }),
      h('span', { class: 'v' }, npcSelect((id) => { loadHistory(id) }))),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: 'Mod' }), h('span', { class: 'v', style: 'flex:1' }, modSelect)),
    h('label', { class: 'fld' }, h('span', { text: 'observation' }), obs),
    h('label', { class: 'fld' },
      h('span', { text: `语音播报${ttsReady ? '' : '（未装 edge-tts）'}` }),
      h('div', { class: 'fld-row' }, voiceOn,
        h('span', { class: 'hint', text: ttsReady
          ? '台词流走完后整段合成；收到 audio 帧自动播放'
          : 'pip install edge-tts 后可用；缺依赖时纯文本保底' }))),
    framesBox)

  view.append(h('div', { class: 'play-wrap' },
    h('div', { class: 'play-chat' }, turns, h('div', { class: 'composer' }, input, stopBtn, sendBtn)),
    debug))
  await loadHistory(store.npcId)

  // 只有用户本来就贴在底部时才跟随流式输出，往上翻历史时不会被拽回来
  const nearBottom = () => turns.scrollHeight - turns.scrollTop - turns.clientHeight < 48

  async function send() {
    if (playBusy) return
    const npcId = store.npcId
    const message = input.value.trim()
    if (!npcId) {
      confirmDialog({
        title: '还没有 NPC',
        message: '先在「角色卡」页建一个 NPC，再回来试对话。',
        confirmText: '知道了',
        cancelText: null,
      })
      return
    }
    if (!message) return
    playBusy = true
    sendBtn.disabled = true
    stopBtn.disabled = false
    const controller = new AbortController()
    activeAbort = controller
    input.value = ''
    const frames = framesBox
    const frameLog = []
    let observation
    try { observation = obs.value.trim() ? JSON.parse(obs.value) : undefined }
    catch (e) { observation = obs.value.trim() }        // 非 JSON 就当纯文本观测

    let memBefore = 0
    try { memBefore = (await api(`/api/npcs/${npcId}/memory`)).count } catch (_) { }

    turns.querySelector('.state')?.remove()
    const me = h('div', { class: 'bubble me', text: message })
    const npc = h('div', { class: 'bubble npc streaming', text: '…' })
    const meta = h('div', { class: 'turn-meta', text: '流式中…' })
    const turn = h('div', { class: 'turn' }, me, npc, meta)
    turns.append(turn)
    turns.scrollTop = turns.scrollHeight

    const t0 = performance.now()
    let firstTokenAt = null
    let stopped = false
    let text = ''
    const actions = []
    let audio = null
    try {
      await apiSSE('/api/talk',
        { npc_id: npcId, message, observation, voice: voiceOn.checked,
          mod: modChoice || undefined, channel: 'play' },
        (frame) => {
          frameLog.push(frame.type)
          if (frame.type === 'delta') {
            if (firstTokenAt === null) firstTokenAt = performance.now() - t0
            const stick = nearBottom()
            text += frame.text; npc.textContent = text
            if (stick) turns.scrollTop = turns.scrollHeight
          }
          else if (frame.type === 'action') actions.push(frame.action)
          else if (frame.type === 'audio') audio = frame.audio
        }, controller.signal)
      const ttft = firstTokenAt === null ? '—' : `${(firstTokenAt / 1000).toFixed(2)}s`
      meta.textContent = `首字 ${ttft} · 总耗时 ${((performance.now() - t0) / 1000).toFixed(1)}s`
      if (!text) npc.textContent = '（这一轮没有台词）'
    } catch (e) {
      if (e.name === 'AbortError') {
        stopped = true
        const ttft = firstTokenAt === null ? '—' : `${(firstTokenAt / 1000).toFixed(2)}s`
        meta.textContent = `已停止 · 首字 ${ttft} · 已流 ${((performance.now() - t0) / 1000).toFixed(1)}s`
        if (!text) npc.textContent = '（已停止，这一轮没有台词）'
      } else {
        npc.append(h('span', { class: 'err', text: `\n[出错] ${e.message}` }))
        meta.textContent = '失败'
      }
    } finally {
      activeAbort = null
      playBusy = false
      stopBtn.disabled = true
      sendBtn.disabled = false
      npc.classList.remove('streaming')
      if (frames) frames.textContent = `帧序列：${frameLog.join(' → ') || '（无）'}`
    }

    if (audio) {
      const src = `data:audio/mpeg;base64,${audio}`
      const play = () => { new Audio(src).play().catch(() => { }) }
      play()
      turn.append(h('div', { class: 'turn-meta' },
        h('button', { class: 'btn tiny', icon: 'volume', text: '重播语音', onclick: play })))
      if (nearBottom()) turns.scrollTop = turns.scrollHeight
    } else if (!stopped && voiceOn.checked && frames) {
      frames.append(h('div', { class: 'hint', text: '这一轮没有 audio 帧（未装 edge-tts / 合成失败 / 超时）—— 纯文本保底' }))
    }

    let memAfter = memBefore
    try { memAfter = (await api(`/api/npcs/${npcId}/memory`)).count } catch (_) { }
    if (frames && memAfter !== memBefore) {
      frames.append(h('div', { class: 'hint', text: `记忆卡：${memBefore} → ${memAfter} 条（remember 生效）` }))
    }

    for (const act of actions) {
      turn.append(actionReportCard(npcId, act))
      if (nearBottom()) turns.scrollTop = turns.scrollHeight
    }
    activeSend = null
  }
}

/** 试对话页：一条动作记录卡。
 *
 * 后端只给 running / unknown 登记待定动作（pending），也只有这两种需要走
 * 协议 §4 的 /api/action_result 销账；done / failed 结果已定，回报接口不会命中。
 * 动作结果不写记忆卡 —— 结果已作为工具消息回到本轮上下文。
 */
function actionReportCard(npcId, act) {
  const status = act.status || (act.ok ? 'done' : 'failed')
  const pending = status === 'running' || status === 'unknown'
  const desc = {
    done: act.ok ? '已完成 —— 结果已作为工具消息回到本轮上下文（不写记忆卡）' : '已执行但失败 —— 结果已回到本轮上下文',
    failed: '没做成（mod 连不上 / 响应非法）—— 结果已回到本轮上下文',
    running: 'mod 说还在做 —— 已登记为待定动作，等 mod 回报后销账',
    unknown: '同步等待超时 —— 不代表没做成，已登记为待定动作，等 mod 回报后销账',
  }[status] || `状态：${status}`
  const report = h('div', { class: 'card', style: 'padding:12px 14px;margin-top:10px' },
    h('div', { class: 'sec-title', text: `本回合动作：${act.name}（${status}${act.ok ? ' · ok' : ''}）` }),
    h('div', { class: 'dbg-box', text: JSON.stringify(act.params || {}, null, 2) }),
    h('p', { class: 'hint', text: desc }))
  if (!pending) return report
  report.append(h('div', { class: 'fld-row act-report', style: 'margin-top:8px' },
    h('button', { class: 'btn tiny', icon: 'check', text: '回报成功', onclick: () => reportResult(npcId, act, true, report) }),
    h('button', { class: 'btn tiny danger', icon: 'x', text: '回报失败', onclick: () => reportResult(npcId, act, false, report) }),
    h('span', { class: 'hint', text: '协议 §4 异步回报：只销账，不写记忆卡' })))
  return report
}

/** 长动作回报（协议 §4）：带 call_id 精确销账；不带会退化成按 (npc, action) FIFO 匹配。 */
async function reportResult(npcId, act, ok, host) {
  const body = { npc_id: npcId, action: act.name, ok }
  if (act.call_id) body.call_id = act.call_id
  try {
    const r = await api('/api/action_result', { method: 'POST', body })
    const line = banner(
      r.matched
        ? '已销账：这条待定动作已从「进行中 / 待确认」移除'
        : '没有匹配到待定动作（可能已回报过、已过期，或这条不是 running / unknown）',
      r.matched ? 'ok' : 'warn')
    line.style.margin = '8px 0 0'
    host.querySelector('.act-report')?.replaceWith(line)
  } catch (e) {
    const line = banner(`回报失败：${e.message}`, 'error')
    line.style.margin = '8px 0 0'
    host.append(line)
  }
}

// ── 页面：角色卡 ──────────────────────────────────────────

// 新建卡的骨架：除 id 外全是可选的。想怎么写就怎么写，用不上的键直接删掉。
const NEW_PERSONA_TPL = {
  id: '', name: '', profile: '', voice: '', relations: [],
  rules: { replies: {}, fallback: '嗯。' },
  entity_synonyms: {},
}

// 与后端 core/paths.py 的 NPC_ID_RE 同口径（Python 的 \w 含中文，JS 用 Unicode 属性转义）。
// `_` 开头是模板/说明文件的保留前缀，不能当 NPC id。
const NPC_ID_RE = /^[\p{L}\p{N}_.-]{1,64}$/u

function npcIdProblem(id) {
  if (!id) return 'id 不能为空'
  if (id === '.' || id === '..') return 'id 不能是 . 或 ..'
  if (id.startsWith('_')) return 'id 不能以下划线开头（那是模板/说明文件的保留前缀）'
  if (!NPC_ID_RE.test(id)) return 'id 只能用字母（含中文）/数字/下划线/点/连字符，长度 1–64'
  return ''
}

// 角色卡字段的中文说明（同一份内容也在 personas/_角色卡说明.md 里）
const FIELD_HELP = [
  ['id', '编号', '唯一必填：本文件的名字（不含 .json），可用字母（含大写）/数字/下划线/点/连字符，长度 1–64，必须与文件名一致'],
  ['profile', '自由人设', '一段自由文本，原样进系统提示词 —— 想怎么写就怎么写。写了它，下面 identity/personality/speech_style/voice_samples/taboos 全部忽略'],
  ['name', '显示名', '游戏里怎么称呼它，例如 哥特贝拉（不填就显示 id）'],
  ['identity', '身份', '不用 profile 时生效：它是谁、干什么的、处在什么处境'],
  ['personality', '性格', '不用 profile 时生效：脾气秉性、在意什么、怕什么'],
  ['speech_style', '说话风格', '不用 profile 时生效：长短句、口癖、语气（"短句不废话"比"很酷"管用）'],
  ['voice_samples', '语气锚点', '不用 profile 时生效：写几句它真会说的话，让模型抓住语气'],
  ['taboos', '忌讳', '不用 profile 时生效：它绝不会做的事 / 不会说的话'],
  ['rules', '降级兜底', '只在没接上大模型时用：replies = 关键词→回复，fallback = 万能回复'],
  ['entity_synonyms', '同义词族', '同一东西的多种叫法归到一个标准词，供记忆检索（可留空）'],
  ['voice', '音色', 'TTS 音色名（要装 edge-tts 才有声），留空用默认'],
  ['relations', '关系网', '只画控制台关系图，不影响对话；[{who, how, weight}]'],
]

function fieldHelp() {
  return h('details', { class: 'fld-help' },
    h('summary', { text: '这些字段怎么填？（点开看中文说明）' }),
    h('div', { class: 'fld-table-wrap' },
      h('table', { class: 'fld-table' },
        h('thead', {},
          h('tr', {},
            h('th', { text: '字段' }), h('th', { text: '中文名' }), h('th', { text: '怎么填' }))),
        h('tbody', {}, FIELD_HELP.map(([key, cn, desc]) => h('tr', {},
          h('td', {}, h('code', { text: key })),
          h('td', { text: cn }),
          h('td', { text: desc })))))))
}

// 文案由后端下发，前端只展示。
const keptNote = () => (store.state && store.state.delete_kept_note)
  || '（数据在 store/ 保留，删卡不连带删记忆）'

async function renderPersonas(view) {
  view.replaceChildren(pageHead('角色卡', 'personas/{id}.json —— 一张卡一个 NPC；改完保存即生效（示例：personas/_模板.json）'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  const newId = h('input', { class: 'input narrow', placeholder: '新 NPC id，如 cang' })

  // 删除用的下拉（不复用 npcSelect —— 那个会顺手改掉当前选中的 NPC）
  const delSel = h('select', { class: 'input narrow', id: 'persona-del' },
    store.personas.map((p) => h('option', {
      value: p.id, text: p.name ? `${p.id} · ${p.name}` : p.id,
    })))
  if (store.npcId) delSel.value = store.npcId

  const openSel = npcSelect((id) => openPersona(box, id), store.npcId)

  view.append(
    h('div', { class: 'filter-row' },
      h('label', { class: 'hint', for: 'npc-pick', text: '打开：' }), openSel,
      h('span', { class: 'spacer' }), newId,
      h('button', {
        class: 'btn', icon: 'plus', text: '新建',
        onclick: async () => {
          const id = newId.value.trim()
          const problem = npcIdProblem(id)
          if (problem) { bannerFlash(box, problem, 'error'); return }
          if (store.personas.some((p) => p.id === id)) {
            // 已存在：打开现有卡，绝不拿空模板覆盖它
            newId.value = ''
            store.npcId = id
            if (openSel.tagName === 'SELECT') openSel.value = id
            await openPersona(box, id)
            bannerFlash(box, `「${id}」已存在，已打开现有角色卡（没有覆盖）`, 'warn')
            return
          }
          await openPersona(box, id, { ...NEW_PERSONA_TPL, id })
        },
      })),
    h('div', { class: 'filter-row' },
      h('label', { class: 'hint', for: 'persona-del', text: '删除：' }), delSel,
      h('button', {
        class: 'btn tiny danger', icon: 'trash', text: '删除这张角色卡',
        onclick: async () => {
          const id = delSel.value
          if (!id) return
          // 二次确认必须说清"保留什么"（文案来自后端下发）—— 删卡不该连带删记忆
          const ok = await confirmDialog({
            title: `删掉角色卡「${id}」？`,
            message: [keptNote(), `只会删掉 personas/${id}.json，此操作不可撤销。`],
            confirmText: '删除角色卡',
            danger: true,
          })
          if (!ok) return
          try {
            const res = await api(`/api/personas/${encodeURIComponent(id)}`, { method: 'DELETE' })
            const kept = res.kept || {}
            store.flash = {
              text: `已删除角色卡 ${id} —— ${kept.note || keptNote()}（保留了 `
                    + `${kept.memory_entries ?? '?'} 条记忆、${kept.chat_messages ?? '?'} 条聊天）`,
              kind: 'ok',
            }
            if (store.npcId === id) store.npcId = null
          } catch (e) {
            store.flash = { text: `删除失败：${e.message}`, kind: 'error' }
          }
          await route()
        },
      }),
      h('span', { class: 'hint', text: keptNote() })),
    box)
  await openPersona(box, store.npcId)
}

async function openPersona(box, npcId, tpl) {
  if (!npcId) { box.replaceChildren(banner('先建一张角色卡', 'error')); return }
  // 总是先问服务端：即使点了「新建」也要确认这张卡真的不存在，
  // 否则列表缓存过期时会拿空模板覆盖真卡。
  let persona = null
  let existed = false
  try {
    persona = (await api(`/api/personas/${encodeURIComponent(npcId)}`)).persona
    existed = true
  } catch (e) {
    // 只有 404（真没这张卡）才当「新建」进编辑器；其余失败（网络/500/坏响应）
    // 一律不进编辑器 —— 否则点保存会把真卡覆盖成空模板
    if (e.status !== 404) {
      box.replaceChildren(banner(`角色卡加载失败：${e.message}（已禁用保存，避免覆盖真卡）`, 'error'))
      return
    }
  }
  if (!persona) persona = tpl || { ...NEW_PERSONA_TPL, id: npcId }
  const existedNotice = tpl && existed
    ? h('p', { class: 'hint', text: `「${npcId}」已存在，已打开现有角色卡（新建未覆盖）` })
    : null
  const initialText = JSON.stringify(persona, null, 2)
  const area = h('textarea', {
    class: 'input json-area', rows: '22', value: initialText,
    spellcheck: 'false', 'aria-label': `personas/${npcId}.json 内容`,
  })
  const dirtyBadge = h('span', { class: 'dirty-badge', text: '未保存', style: 'display:none' })
  const syncDirty = () => { dirtyBadge.style.display = area.value !== initialText ? '' : 'none' }

  const save = async () => {
    let parsed
    try { parsed = JSON.parse(area.value) }
    catch (err) { bannerFlash(box, `JSON 语法错误：${err.message}`, 'error'); return }
    try {
      const r = await api(`/api/personas/${npcId}`, { method: 'PUT', body: parsed })
      store.npcId = r.npc_id || npcId
      store.flash = { text: `已保存 ${store.npcId}`, kind: 'ok' }
      await route()          // 重渲染整页：刷新「打开 / 删除」下拉并显示保存结果
    } catch (e) { bannerFlash(box, e.message, 'error') }
  }

  const format = () => {
    let parsed
    try { parsed = JSON.parse(area.value) }
    catch (err) { bannerFlash(box, `JSON 语法错误：${err.message}`, 'error'); return }
    area.value = JSON.stringify(parsed, null, 2)
    syncDirty()
  }

  area.addEventListener('input', syncDirty)
  area.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.key.toLowerCase() === 's') {
      ev.preventDefault()      // 压掉浏览器自带的「保存网页」
      save()
    }
  })

  box.replaceChildren(h('div', { class: 'editor-json' },
    existedNotice,
    h('div', { class: 'fld-row editor-bar' },
      h('span', { class: 'hint', text: `personas/${npcId}.json` }),
      dirtyBadge,
      h('span', { class: 'spacer' }),
      h('button', {
        class: 'btn', type: 'button', icon: 'format', text: '格式化',
        title: '把 JSON 按 2 空格缩进重新排版（语法有错会提示）',
        onclick: format,
      }),
      h('button', {
        class: 'btn primary', type: 'button', icon: 'check', text: '保存',
        title: '保存（Ctrl+S）',
        onclick: save,
      })),
    area,
    h('p', { class: 'hint', text: '除 id 外字段全是可选的：写个 profile 自由文本就能跑，用不上的键直接删掉。Ctrl+S 可直接保存；完整示例在 personas/_模板.json（复制 → 改名成你的 id → 改成你的内容）。' }),
    fieldHelp()))
}

// ── 页面：模型 / 路由 ────────────────────────────────────

// 档位与后端 _EFFORT_VALUES 同口径（minimal/xhigh 按端点方言归一，映射见 README）
const EFFORT_OPTIONS = [
  ['', '自动（不指定，服务端默认）'],
  ['off', '关闭（显式关掉思考）'],
  ['minimal', '开启 · minimal（最低）'],
  ['low', '开启 · 低'],
  ['medium', '开启 · 中'],
  ['high', '开启 · 高'],
  ['xhigh', '开启 · xhigh（超高）'],
  ['max', '开启 · 最高'],
]

// 连接方式：厂商直连（默认）/ 自定义端点（自建、本地或第三方网关）
// —— 填 key → 自动拉模型列表 → 下拉选模型
// 厂商清单不在这里维护：core/vendor.py 的 VENDOR_CHOICES 随 GET /api/llm 下发，
// 端点值在 KNOWN_BASE_URLS 里只写一份；页面按后端给的顺序渲染。
// 第三方网关（OpenRouter / One API…）不单独占一个模式：后端只认 base_url，
// 归在「自定义端点」里，按填的地址动态给第三方数据警示。
// [按钮文案, 模式说明]
const MODE_INFO = {
  preset: ['厂商直连', '选厂商自动填官方端点，填 key 即连 —— 请求从你的服务直发厂商官方端点，key 与对话不经过任何第三方'],
  custom: ['自定义端点', '自建、本地或第三方网关（OpenRouter、One API 等）—— 数据只发往你填的地址；填第三方网关时对话与 key 会经过其运营方'],
}

const MODEL_MANUAL = '__manual__'   // 模型下拉里「手动输入」那一项的哨兵值

const ORIGIN_TEXT = {
  env: '环境变量',
  file: 'store/llm_config.json（上次保存的）',
  runtime: '本次改的（还没重启）',
}

async function renderModel(view) {
  view.replaceChildren(pageHead('模型', '厂商直连 / 自定义端点（含 OpenRouter 等第三方网关）→ 填 key → 自动拉模型列表选模型；改完立即生效，并记进 store/llm_config.json'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  view.append(box)

  let cur
  try {
    cur = await api('/api/llm')
  } catch (e) {
    // 404 = /api/llm 不可用 —— 直接告诉用户该干嘛，别让他自己猜
    const tip = e.status === 404
      ? '后端还是旧版本（没有 /api/llm）—— 重启服务（uvicorn server:app）后再打开本页'
      : e.message
    box.replaceChildren(banner(`加载失败：${tip}`, 'error'))
    return
  }

  // ── 草稿与模式：切换模式不丢已填内容；默认厂商直连，第三方网关归自定义端点 ──
  const normUrl = (s) => (s || '').trim().replace(/\/+$/, '')
  const vendors = Array.isArray(cur.vendors) ? cur.vendors : []   // 后端下发的厂商清单
  const presetByUrl = (url) => vendors.find((v) => normUrl(v.base_url) === normUrl(url))
  const guessMode = (url) => {
    if (!normUrl(url)) return 'preset'
    return presetByUrl(url) ? 'preset' : 'custom'
  }
  // 自定义端点里的第三方判断：http(s) 远程地址、且不是厂商官方端点 → 提示数据经过第三方。
  // 本地 / 内网地址（Ollama、局域网 vLLM…）不警示。
  const isThirdPartyEndpoint = (raw) => {
    let u
    try { u = new URL(normUrl(raw)) } catch { return false }
    if (!/^https?:$/.test(u.protocol) || !u.hostname) return false
    if (presetByUrl(u.href)) return false
    const h = u.hostname.toLowerCase().replace(/^\[|\]$/g, '')
    return !(h === 'localhost' || h === '::1' || h === '0.0.0.0'
      || /^127\./.test(h) || /^10\./.test(h) || /^192\.168\./.test(h)
      || /^172\.(1[6-9]|2\d|3[01])\./.test(h)
      || h.endsWith('.local') || h.endsWith('.lan') || h.endsWith('.internal')
      || (!h.includes('.') && !h.includes(':')))   // 内网短主机名，如 ollama、vllm-server
  }
  let mode = guessMode(cur.base_url)
  // 每个连接方式各留一份端点草稿：来回切换模式不丢已填内容
  const urlByMode = { preset: '', custom: '' }
  if (mode === 'preset') {
    const matched = presetByUrl(cur.base_url)
    urlByMode.preset = matched ? normUrl(matched.base_url) : ''
  } else {
    urlByMode[mode] = cur.base_url || ''
  }
  const draft = {
    api_key: '',                      // 永不回显原文；留空 = 用已保存 / 环境变量那把
    model: cur.model || '',
  }

  // ── 连接方式二选一（厂商直连在前；第三方网关归「自定义端点」，按地址动态警示）──
  const modeBtns = {}
  const modeRow = h('div', { class: 'seg', role: 'tablist', 'aria-label': '连接方式' })
  for (const key of ['preset', 'custom']) {
    const btn = h('button', {
      class: 'seg-item', type: 'button', role: 'tab', 'aria-selected': 'false',
      text: MODE_INFO[key][0],
      onclick: () => { mode = key; syncMode() },
    })
    modeBtns[key] = btn
    modeRow.append(btn)
  }
  const modeDesc = h('p', { class: 'hint', text: MODE_INFO[mode][1] })
  // 第三方网关数据警示 —— 只在自定义端点填了远程非官方地址时展示
  const thirdPartyWarn = banner(
    '⚠️ 这个地址不是厂商官方端点：如果是你自建的服务器没问题；如果是第三方中转 / 聚合网关（OpenRouter、One API 等），对话内容与 API Key 都会经过运营方，对方技术上可以看到。请确认你信任这个地址。',
    'warn')

  // ── 端点 / 厂商 / key ──
  const vendorSel = h('select', { class: 'input' },
    vendors.map((v) => h('option', { value: v.base_url, text: v.label })))
  vendorSel.addEventListener('change', () => {
    urlByMode.preset = vendorSel.value
    base.value = vendorSel.value
  })
  const vendorRow = h('label', { class: 'filter-row' },
    h('span', { class: 'hint flabel', text: '厂商：' }), vendorSel)

  const base = h('input', { class: 'input' })
  base.addEventListener('input', () => {
    urlByMode[mode] = base.value.trim()
    syncThirdPartyWarn()
  })

  const apiKey = h('input', {
    class: 'input', type: 'password', autocomplete: 'off',
    placeholder: cur.api_key && cur.api_key.masked
      ? `已保存 ${cur.api_key.masked} —— 留空不改，填写则替换`
      : '留空 = 用环境变量 / api_key.txt；填写则明文存 store/llm_config.json',
  })
  apiKey.addEventListener('input', () => { draft.api_key = apiKey.value })

  // ── 模型：拉到列表就下拉选，拉不到手输兜底 ──
  const modelSelect = h('select', { class: 'input', id: 'llm-model' })
  const modelManual = h('input', {
    class: 'input', 'aria-label': '手动输入模型名',
    placeholder: '手输模型名，例：deepseek-v4-flash', value: draft.model,
  })
  modelManual.addEventListener('input', () => {
    draft.model = modelManual.value.trim()
    queueCard(draft.model)
  })
  const manualOn = () => !modelSelect.options.length || modelSelect.value === MODEL_MANUAL
  const syncModelVisibility = () => { modelManual.style.display = manualOn() ? '' : 'none' }
  modelSelect.addEventListener('change', () => {
    if (!manualOn()) draft.model = modelSelect.value
    else modelManual.value = draft.model
    syncModelVisibility()
    queueCard(draft.model)
  })
  const renderModelPicker = (list) => {
    if (!list.length) {
      modelSelect.replaceChildren()
      modelSelect.style.display = 'none'
      modelManual.value = draft.model
    } else {
      modelSelect.style.display = ''
      modelSelect.replaceChildren(
        ...list.map((m) => h('option', { value: m, text: m })),
        h('option', { value: MODEL_MANUAL, text: '手动输入模型名…' }))
      if (draft.model && list.includes(draft.model)) {
        modelSelect.value = draft.model
      } else {
        modelSelect.value = MODEL_MANUAL
        modelManual.value = draft.model
      }
    }
    syncModelVisibility()
  }
  const currentModel = () => String(manualOn() ? modelManual.value : modelSelect.value || '').trim()

  // ── 档案卡：这个模型多大窗口、多少钱、认不认图 ──
  // 查的是**本地目录**（后端缓存的快照），不联网、不花钱、不要 key。
  // 只展示与建议，绝不自动改窗口 —— 窗口直接决定压缩触发线，静默改会算错基数。
  const cardText = h('span', { class: 'hint', text: '' })
  const cardUseWin = h('button', {
    class: 'btn tiny', type: 'button', icon: 'window', text: '用这个窗口', style: 'display:none',
  })
  const cardLine = h('div', { class: 'filter-row' }, cardText, cardUseWin)
  let cardTimer = null
  let cardSeq = 0
  let suggestedWin = null

  // （窗口短写走模块级的 fmtWindow，档案卡与状态卡共用同一套口径）

  async function lookupCard(name) {
    const seq = ++cardSeq
    const text = String(name || '').trim()
    suggestedWin = null
    cardUseWin.style.display = 'none'
    if (!text) {
      cardText.textContent = '档案卡：填模型名后自动查窗口 / 价格 / 能力（查本地目录，不联网）'
      return
    }
    try {
      const res = await api(`/api/llm/catalog?q=${encodeURIComponent(text)}&limit=1`)
      if (seq !== cardSeq) return                    // 打字快，只认最后一次请求
      const m = res && res.match
      if (!m) {
        cardText.textContent = `档案卡：目录里没有「${text}」—— 认不出的模型不瞎猜，按你填的窗口走`
        return
      }
      cardText.textContent = `档案卡：${m.name} —— ${m.summary}`
      suggestedWin = m.context_window
      if (suggestedWin && suggestedWin !== parseInt(win.value, 10)) {
        setLabel(cardUseWin, `用 ${fmtWindow(suggestedWin)} 窗口`)
        cardUseWin.style.display = ''
      }
    } catch (e) {
      if (seq === cardSeq) cardText.textContent = `档案卡：没查到（${e.message}）—— 不影响保存`
    }
  }
  const queueCard = (name) => {
    clearTimeout(cardTimer)
    cardTimer = setTimeout(() => lookupCard(name), 220)   // 防抖：别每敲一个字发一次
  }
  cardUseWin.addEventListener('click', () => {
    if (!suggestedWin) return
    win.value = String(suggestedWin)
    winHintEl.textContent = winHint()
    cardUseWin.style.display = 'none'
  })

  // ── 目录状态 + 刷新（目录是本地快照，过期了才需要刷）──
  const catalogText = h('span', { class: 'hint', text: '模型目录：读取中…' })
  const catalogBtn = h('button', {
    class: 'btn tiny', type: 'button', icon: 'refresh', text: '刷新目录',
    onclick: async () => {
      catalogBtn.disabled = true
      catalogText.textContent = '模型目录：正在拉取…'
      try {
        const res = await api('/api/llm/catalog/refresh', { method: 'POST' })
        if (res.ok) {
          renderCatalog(res.catalog)
          lookupCard(currentModel())      // 刷完顺手更新当前模型的档案卡
        } else {
          catalogText.textContent = `模型目录：刷新失败（${res.error}）—— 继续用现有缓存`
        }
      } catch (e) {
        catalogText.textContent = `模型目录：刷新失败（${e.message}）`
      } finally {
        catalogBtn.disabled = false
      }
    },
  })
  const catalogLine = h('div', { class: 'filter-row' }, catalogText, catalogBtn)

  function renderCatalog(c) {
    if (!c || !c.count) {
      catalogText.textContent = '模型目录：还没拉过 —— 点右边刷新（联网 1~3 秒，之后离线可用）'
      return
    }
    const age = c.age_days == null ? '刚更新'
      : c.age_days < 1 ? '今天更新'
        : c.age_days < 30 ? `${Math.round(c.age_days)} 天前更新`
          : `${Math.round(c.age_days / 30)} 个月前更新`
    catalogText.textContent = `模型目录：${c.count} 个模型 / ${c.providers} 家 · ${age}`
      + (c.stale ? ' · 已过期，建议刷新' : '')
      + ` · ${c.price_note || '目录挂牌价'}`
  }

  // ── 拉模型列表（useDraft=false = 不带草稿，按生效配置含推断端点拉）──
  const pullBtn = h('button', { class: 'btn', icon: 'plug', text: '连接并拉取模型', onclick: () => pullModels() })
  const pullHint = h('p', { class: 'hint', text: '' })
  async function pullModels({ useDraft = true } = {}) {
    const body = useDraft ? {
      ...(normUrl(base.value) ? { base_url: base.value.trim() } : {}),
      ...(draft.api_key ? { api_key: draft.api_key } : {}),
    } : {}
    pullHint.textContent = '拉取模型列表中…'
    pullBtn.disabled = true
    try {
      const res = await api('/api/llm/models', { method: 'POST', body })
      if (res.ok) {
        renderModelPicker(res.models || [])
        pullHint.textContent = `拉到 ${res.count} 个模型 —— 在下面选一个`
        if (manualOn() && draft.model) pullHint.textContent += `（${draft.model} 不在列表里，已切到手输）`
      } else {
        renderModelPicker([])
        pullHint.textContent = `没拉到：${res.error} —— 手输模型名即可`
      }
    } catch (e) {
      renderModelPicker([])
      pullHint.textContent = `拉取失败：${e.message} —— 手输模型名即可`
    } finally {
      pullBtn.disabled = false
    }
  }

  // ── 模式切换：字段可见性 / 占位符 / 按钮高亮 ──
  function syncThirdPartyWarn() {
    thirdPartyWarn.style.display = mode === 'custom' && isThirdPartyEndpoint(base.value) ? '' : 'none'
  }

  function syncMode() {
    for (const [key, btn] of Object.entries(modeBtns)) {
      btn.className = 'seg-item' + (key === mode ? ' on' : '')
      btn.setAttribute('aria-selected', key === mode ? 'true' : 'false')
    }
    modeDesc.textContent = MODE_INFO[mode][1]
    const hasVendors = vendors.length > 0
    vendorRow.style.display = mode === 'preset' && hasVendors ? '' : 'none'
    if (mode === 'preset' && hasVendors) {
      const match = presetByUrl(urlByMode.preset) || presetByUrl(cur.base_url)
      if (match) vendorSel.value = match.base_url
      urlByMode.preset = vendorSel.value
      base.value = vendorSel.value
      base.readOnly = true
      base.placeholder = '选厂商自动填官方端点'
    } else {
      base.readOnly = false
      base.value = urlByMode[mode] || ''
      base.placeholder = mode === 'preset'
        ? '后端没下发厂商清单 —— 直接填官方端点，或重启服务'
        : 'OpenAI 兼容端点，例：http://localhost:11434/v1 或 https://openrouter.ai/api/v1'
    }
    syncThirdPartyWarn()
  }

  // ── 高级选项（沿用旧表单）──
  const effort = h('select', { class: 'input narrow' },
    EFFORT_OPTIONS.map(([v, t]) => h('option', { value: v, text: t })))
  effort.value = cur.reasoning_effort || ''
  const noThink = h('input', { type: 'checkbox' })
  noThink.checked = !!cur.thinking_unsupported
  // 上下文窗口：整数 ≥ 8000；留空 = 清掉页面设置，回落到环境变量 / 默认；预设 32K / 128K / 300K / 1M
  const win = h('input', {
    class: 'input narrow', type: 'number', min: '8000', step: '1', id: 'llm-window',
    placeholder: '留空 = 跟随默认',
  })
  win.value = cur.context_window != null ? String(cur.context_window) : ''
  const WINDOW_PRESETS = [['32K', 32000], ['128K', 128000], ['300K', 300000], ['1M', 1000000]]
  const ratio = (store.state && store.state.summary_ratio != null) ? store.state.summary_ratio : 0.4
  const winHint = () => {
    const raw = win.value.trim()
    if (!raw) return `留空 = 清掉页面设置，回落到环境变量 / 默认窗口（触发线 = 窗口 × ${ratio}）`
    const n = parseInt(raw, 10)
    return Number.isFinite(n) && n >= 8000
      ? `触发线 = 窗口 × ${ratio} ≈ ${Math.round(n * ratio)} token（提示估算到这个数就滚动压缩）`
      : `触发线 = 窗口 × ${ratio}（窗口要 ≥ 8000 的整数；留空 = 跟随环境变量 / 默认）`
  }
  const winHintEl = h('p', { class: 'hint', text: winHint() })
  win.addEventListener('input', () => { winHintEl.textContent = winHint() })

  const reload = async () => { await refreshGlobals(); route() }

  // 三个操作共用一副骨架：执行 → 按结果写 flash → 刷新全局并重渲染（文案各异，形状相同）
  const runOp = async (op, failLabel = '保存失败') => {
    try { store.flash = await op() }
    catch (e) { store.flash = { text: `${failLabel}：${e.message}`, kind: 'error' } }
    await reload()
  }

  const apply = () => runOp(async () => {
    const next = await api('/api/llm', {
      method: 'PUT',
      body: {
        model: currentModel(),
        base_url: mode === 'preset' && vendors.length ? vendorSel.value : base.value.trim(),
        reasoning_effort: effort.value, thinking_unsupported: noThink.checked,
        ...(apiKey.value ? { api_key: apiKey.value } : {}),   // 留空 = 不动已保存的
        context_window: win.value.trim(),   // 空串 = 清掉页面设置（后端回落到环境变量 / 默认）
      },
    })
    return next.ready
      ? { text: `已切到 ${next.model}（${next.base_url}）—— 下一个请求就用新的`, kind: 'ok' }
      : { text: `已保存，但仍缺 ${(next.missing || []).join('、')} —— /api/talk 走角色卡 rules 回复`, kind: 'error' }
  })

  const reset = async () => {
    const ok = await confirmDialog({
      title: '恢复环境变量默认？',
      message: '会清掉页面保存的模型 / 端点 / 思考档位 / 上下文窗口 / 明文 key，回到环境变量那一层。',
      confirmText: '恢复默认',
      danger: true,
    })
    if (!ok) return
    return runOp(async () => {
      await api('/api/llm', { method: 'DELETE' })
      return { text: '已清掉页面设置，回到环境变量那一层', kind: 'ok' }
    }, '清除失败')
  }

  // 只删 key，模型/端点/思考档位留着
  const clearKey = async () => {
    const ok = await confirmDialog({
      title: '删掉页面保存的明文 key？',
      message: '模型 / 端点 / 思考档位会保留；key 将回落到环境变量或 api_key.txt。',
      confirmText: '删掉明文 key',
      danger: true,
    })
    if (!ok) return
    return runOp(async () => {
      await api('/api/llm', { method: 'PUT', body: { api_key: '' } })
      return { text: '已删掉明文 key，改回环境变量 / api_key.txt 那一把', kind: 'ok' }
    }, '清除失败')
  }

  syncMode()
  renderModelPicker([])   // 先把手输框填上已配的模型名；拉到列表后再换成下拉
  lookupCard(draft.model) // 已有配置的话，进页面就看到它的档案卡
  api('/api/llm/catalog?limit=1')
    .then((r) => renderCatalog(r.catalog))
    .catch(() => { catalogText.textContent = '模型目录：读取失败（不影响对话）' })

  // 跨页一次性提示统一由 route() 消费（保存 / 删除 / 重置统计都走那里）
  const kids = []
  kids.push(
    modelStatusCard(cur),
    usagePanelNode(),
    card(
      h('div', { class: 'sec-title', text: '连接方式' }),
      modeRow, modeDesc,
      vendorRow,
      h('label', { class: 'filter-row' }, h('span', { class: 'hint flabel', text: '端点：' }), base),
      thirdPartyWarn,
      h('label', { class: 'filter-row' }, h('span', { class: 'hint flabel', text: 'API Key：' }), apiKey),
      h('div', { class: 'filter-row' }, pullBtn),
      pullHint,
      h('div', { class: 'filter-row' },
        h('label', { class: 'hint flabel', for: 'llm-model', text: '模型：' }), modelSelect, modelManual),
      cardLine,
      catalogLine),
    card(
      h('div', { class: 'sec-title', text: '高级选项' }),
      h('label', { class: 'filter-row' }, h('span', { class: 'hint flabel', text: '深度思考：' }), effort),
      h('p', { class: 'hint', text: '建议：对话推荐 off 或 low —— 档位玩家自选，不做自动切换' }),
      h('label', { class: 'filter-row' }, noThink,
        h('span', { class: 'hint', text: '该模型不认思考参数 —— 勾上后一律不下发（不支持深度思考的模型选这个，效果等于关闭且不会报错）' })),
      h('div', { class: 'filter-row' },
        h('label', { class: 'hint flabel', for: 'llm-window', text: '上下文窗口：' }), win,
        ...WINDOW_PRESETS.map(([t, v]) => h('button', {
          class: 'btn tiny', type: 'button', text: t,
          onclick: () => { win.value = String(v); winHintEl.textContent = winHint() },
        }))),
      winHintEl),
    card(
      h('div', { class: 'sec-title', text: '保存' }),
      ...(cur.api_key && cur.api_key.from_page
        ? [banner('已保存的 key 是明文存在 store/llm_config.json —— 不要分享、不要提交这个文件（store/ 已在 .gitignore，不会进仓库）', 'error'),
           h('div', { class: 'filter-row' },
             h('button', { class: 'btn tiny danger', icon: 'trash', text: '删掉明文 key（改用环境变量）', onclick: clearKey }))]
        : [h('p', { class: 'hint', text: '填了 key 就是明文存盘（store/ 不进仓库，但本机能读到）；更安全的是留空、用环境变量 NPC_API_KEY。' })]),
      h('div', { class: 'filter-row' },
        h('button', { class: 'btn primary', icon: 'check', text: '保存并应用', onclick: apply }),
        h('button', { class: 'btn', icon: 'rotate', text: '恢复环境变量默认', onclick: reset }))))
  box.replaceChildren(...kids)

  // 已配了 key 且有端点/模型可推断才自动拉，别拿空配置乱撞
  if (cur.api_key && cur.api_key.present) {
    if (normUrl(cur.base_url) || cur.model) pullModels({ useDraft: false })
    else pullHint.textContent = '选好连接方式、填 key 后点「连接并拉取模型」'
  } else {
    pullHint.textContent = '填 key 后点「连接并拉取模型」（也可以保存后再回来拉）'
  }
}

/** 模型页「当前状态」卡片（GET /api/llm 的展示面）。 */
function modelStatusCard(cur) {
  return card(
    h('div', { class: 'sec-title', text: '当前状态' }),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '接上了吗' }),
      h('span', { class: 'v', text: cur.ready
        ? `是（端点为${cur.source === 'inferred' ? '按模型名推断值' : '配置值'}）`
        : `否 —— 缺 ${(cur.missing || []).join('、')}` })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '值来自' }),
      h('span', { class: 'v', text: ORIGIN_TEXT[cur.origin] || cur.origin })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '深度思考' }),
      h('span', { class: 'v', text: cur.reasoning_effort || '不指定' })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '实际下发' }),
      h('span', { class: 'v', text: !cur.thinking_effort
        ? '一个思考参数都不发'
        : (['off', 'disabled', 'none'].includes(cur.thinking_effort)
          ? '关闭思考（thinking: disabled）' : `发 ${cur.thinking_effort}`) })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: '上下文窗口' }),
      h('span', { class: 'v', text: cur.context_window != null
        ? `${cur.context_window} token`
        : '未取到（旧后端？）' })),
    h('div', { class: 'kv' }, h('span', { class: 'k', text: 'API Key' }),
      h('span', { class: 'v', text: cur.api_key && cur.api_key.present
        ? `${cur.api_key.masked}（来自 ${cur.api_key.source || '未知'}）`
        : '未配置 —— 在本页上方填写，或放环境变量 NPC_API_KEY / 工程根 api_key.txt' })),
    ...(cur.api_key && cur.api_key.perm_hint
      ? [h('p', { class: 'hint', text: cur.api_key.perm_hint })]
      : []))
}

// 成本面板接在模型页：换脑决策与花费直接相关，放一起看。
// 用 /api/state 的 usage（store.state 里已有，route() 拉过），不必再发一次请求。
function usagePanelNode() {
  const usage = store.state && store.state.usage
  const onReset = async () => {
    const ok = await confirmDialog({
      title: '清空花费统计？',
      message: '只删 store/usage_ledger.jsonl，聊天记录与记忆都不动。',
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

const PAGES = [
  { key: 'overview', label: '总览', icon: 'overview', render: renderOverview },
  { key: 'model', label: '模型', icon: 'cpu', render: renderModel },
  { key: 'graph', label: '关系网', icon: 'network', render: renderGraph },
  { key: 'mods', label: 'Mod / 能力', icon: 'plug', render: renderMods },
  { key: 'memory', label: '记忆卡', icon: 'note', render: renderMemory },
  { key: 'chat', label: '聊天记录', icon: 'message', render: renderChat },
  { key: 'play', label: '试对话', icon: 'play', render: renderPlay },
  { key: 'personas', label: '角色卡', icon: 'users', render: renderPersonas },
]

function currentKey() {
  const key = (location.hash || '').replace(/^#\/?/, '')
  return PAGES.some((p) => p.key === key) ? key : PAGES[0].key
}

function renderNav() {
  const key = currentKey()
  $('#nav').replaceChildren(...PAGES.map((p) => h('button', {
    class: `nav-item${p.key === key ? ' active' : ''}`,
    'aria-current': p.key === key ? 'page' : null,
    'aria-label': p.label,
    'data-label': p.label,        // 窄屏收成图标轨时作为悬停浮层文案
    icon: p.icon,
    onclick: () => { location.hash = `#/${p.key}` },
  }, h('span', { class: 'label', text: p.label }))))
}

let routeSeq = 0

async function route() {
  const seq = ++routeSeq
  const key = currentKey()
  renderNav()
  const page = PAGES.find((p) => p.key === key)
  const view = $('#view')
  // 同页刷新（点「刷新」/ 保存后重渲染）保留列表滚动位置；切页则回到顶部
  const prevKey = view.dataset.key || ''
  const prevScroll = prevKey === key ? ($('.mem-list', view)?.scrollTop || 0) : 0
  view.dataset.key = key
  view.replaceChildren(stateBlock('', '加载中…'))
  try {
    await refreshGlobals()
    if (seq !== routeSeq) return          // 期间又切了页：旧路由作废，别把旧页面画到新页面上
    await page.render(view)
    if (seq !== routeSeq) return
    if (prevScroll) {
      const list = $('.mem-list', view)
      if (list) list.scrollTop = prevScroll
    }
    // 跨页一次性提示统一在这里消费（删卡 / 保存 / 重置统计 / 模拟报到…）
    if (store.flash) {
      const flash = store.flash
      store.flash = null
      const b = banner(flash.text, flash.kind)
      const head = view.querySelector('.page-head')
      if (head) head.after(b)          // 放在页头下方，与正文同一缩进
      else view.prepend(b)
    }
  } catch (e) {
    if (seq !== routeSeq) return
    view.replaceChildren(pageHead(page.label, '出错了'), banner(e.message, 'error'))
  }
}

window.addEventListener('hashchange', route)
route()
