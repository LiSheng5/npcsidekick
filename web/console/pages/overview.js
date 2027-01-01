/* 失控NPC Console · 页面：总览。依赖 base.js 的通用组件与 app.js 的路由。 */
'use strict'
// ── 页面：总览 ────────────────────────────────────────────

/** 首次使用引导：按模型 / 角色卡的状态给出下一步，只突出一个主操作。 */
function nextStepCard(state, llm) {
  const hasPersonas = state.npcs > 0
  const rows = []
  const step = (ok, text) => h('div', { class: `next-step${ok ? ' ok' : ''}` },
    h('span', { class: 'next-step-ico', 'aria-hidden': 'true' }, icon(ok ? 'check' : 'arrow-right')),
    h('span', { text }))
  if (!llm.ok) {
    rows.push(step(false, `还缺模型配置：${llmMissingText(state.llm && state.llm.missing) || '未配置'}`))
  } else {
    rows.push(step(true, `模型已接上：${llm.text}`))
  }
  rows.push(hasPersonas
    ? step(true, `已有 ${state.npcs} 张角色卡`)
    : step(false, '还没有角色卡'))
  let action = null
  if (!llm.ok) {
    action = { text: '去配置模型', icon: 'cpu', to: '#/model' }
  } else if (!hasPersonas) {
    action = { text: '去新建角色卡', icon: 'users', to: '#/personas' }
  } else {
    action = { text: '去试对话', icon: 'play', to: '#/play' }
  }
  return card(
    h('div', { class: 'sec-title', text: '下一步该做什么' }),
    h('div', { class: 'next-steps' }, rows),
    h('div', { class: 'next-action' },
      h('button', {
        class: 'btn primary', icon: action.icon, text: action.text,
        onclick: () => { location.hash = action.to },
      })))
}

async function renderOverview(view) {
  view.replaceChildren(pageHead('总览', '花费和运行状态', '服务器概况与角色数据'))
  const box = h('div', { class: 'page-body' }, stateBlock('', '加载中…'))
  view.append(box)
  try {
    const state = store.state                      // route() 已 refreshGlobals() 拉过 /api/state
    if (!state) throw new Error('服务器状态不可用（/api/state 获取失败）')
    const npcs = await api('/api/npcs')
    const adapters = Object.entries(state.adapters || {})
    const totalMem = npcs.npcs.reduce((a, n) => a + (n.memory_entries || 0), 0)
    const totalMsg = npcs.npcs.reduce((a, n) => a + (n.chat_messages || 0), 0)
    const llm = llmSummary(state)
    const now = Date.now() / 1000
    // 宽屏两列布局靠这几个类名区分卡片角色（见 styles.css「宽页布局」）
    const tagged = (node, cls) => { node.classList.add(cls); return node }
    const cards = [
      tagged(nextStepCard(state, llm), 'ov-next'),
      tagged(card(h('div', { class: 'metrics' },
        h('div', null, '角色数', h('b', { text: String(state.npcs) })),
        h('div', null, '记忆卡', h('b', { text: `${totalMem} 条`, title: '各角色记忆卡的条目总数' })),
        h('div', null, '聊天记录', h('b', { text: `${totalMsg} 条`, title: '各角色聊天记录的消息总数' })))), 'ov-metrics'),
      // 花费：完整面板（今日 / 累计 + 重置统计，二次确认）
      tagged(usagePanelNode(), 'ov-usage'),
      tagged(foldCard('运行环境',
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'store' }), h('span', { class: 'v mono', text: state.store_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'personas' }), h('span', { class: 'v mono', text: state.persona_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '模型端点' }), h('span', { class: 'v', text: llmEndpointText(state) })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '已运行' }),
          h('span', { class: 'v', text: fmtUptime(state.uptime_s), title: `${state.uptime_s}s` })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '心跳超时' }),
          h('span', { class: 'v', text: `${state.heartbeat_timeout_s}s` })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '适配器' }),
          h('span', { class: 'v', text: adapters.length ? adapters.map(([m, v]) => `${m}（${v.online ? '在线' : '离线'}，${v.actions} 动作）`).join('　') : '未报到' }))), 'ov-env'),
      tagged(card(
        h('div', { class: 'sec-title', text: '各角色' }),
        npcs.npcs.length
          ? npcs.npcs.map((n) => h('div', { class: 'kv' },
              h('span', { class: 'k', text: n.npc_id }),
              h('span', {
                class: 'v',
                text: n.error
                  ? `读取失败：${n.error}`
                  : `记忆卡 ${n.memory_entries} 条　聊天记录 ${n.chat_messages} 条　最后活动 ${n.last_activity ? fmtAgo(Math.max(0, now - n.last_activity)) : '—'}`,
                title: n.last_activity ? fmtClock(n.last_activity) : null,
              })))
          : h('div', { class: 'hint', text: '还没有角色卡，去「角色卡」页新建一张' })), 'ov-npcs')
    ]
    box.replaceChildren(...cards)
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}
