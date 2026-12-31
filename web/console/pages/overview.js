/* 失控NPC Console · 页面：总览。依赖 base.js 的通用组件与 app.js 的路由。 */
'use strict'
// ── 页面：总览 ────────────────────────────────────────────

async function renderOverview(view) {
  view.replaceChildren(pageHead('总览', '用量、花费和运行状态', '服务器概况、NPC 与记忆/聊天体量'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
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
      tagged(card(h('div', { class: 'metrics' },
        h('div', null, '模型', h('b', { text: llm.text, title: llm.title || null })),
        h('div', null, '思考档位', h('b', { text: state.reasoning_effort || '默认' })),
        h('div', null, 'NPC 数', h('b', { text: String(state.npcs) })),
        h('div', null, '记忆条数', h('b', { text: String(totalMem) })),
        h('div', null, '聊天消息', h('b', { text: String(totalMsg) })),
        h('div', null, '心跳超时', h('b', { text: `${state.heartbeat_timeout_s}s` })))), 'ov-metrics'),
      // 花费：完整面板（今日 / 累计 + 重置统计，二次确认）
      tagged(usagePanelNode(), 'ov-usage'),
      tagged(foldCard('运行环境',
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'store' }), h('span', { class: 'v mono', text: state.store_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'personas' }), h('span', { class: 'v mono', text: state.persona_dir })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: 'LLM 端点' }), h('span', { class: 'v', text: llmEndpointText(state) })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '已运行' }),
          h('span', { class: 'v', text: fmtUptime(state.uptime_s), title: `${state.uptime_s}s` })),
        h('div', { class: 'kv' }, h('span', { class: 'k', text: '适配器' }),
          h('span', { class: 'v', text: adapters.length ? adapters.map(([m, v]) => `${m}（${v.online ? '在线' : '离线'}，${v.actions} 动作）`).join('　') : '未报到' }))), 'ov-env'),
      tagged(card(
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
          : h('div', { class: 'hint', text: '还没有 NPC —— personas/ 下加一个 JSON 就多一个' })), 'ov-npcs')
    ]
    // 没配齐三件套 → 顶部一条红字说清缺什么（/api/talk 此时走角色卡 rules 兜底）
    if (!llm.ok) {
      const missingRaw = llmMissingRaw(state.llm && state.llm.missing)
      cards.unshift(h('div', {
        class: 'banner error', role: 'alert',
        title: missingRaw ? `缺 ${missingRaw}` : null,
      },
        h('span', { class: 'banner-ico', 'aria-hidden': 'true' }, icon('alert')),
        h('span', { class: 'banner-text', text: `未接上大脑：${llm.title || llm.text}。未配齐时 /api/talk 走角色卡 rules 回复、不调用动作。` }),
        h('button', {
          class: 'btn tiny', icon: 'cpu', text: '去配置模型',
          onclick: () => { location.hash = '#/model' },
        })))
    }
    box.replaceChildren(...cards)
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}
