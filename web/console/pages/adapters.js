/* 失控NPC Console · 页面：适配器 / 能力清单。 */
'use strict'
// ── 页面：适配器 / 能力清单 ──────────────────────────────────

async function renderAdapters(view) {
  view.replaceChildren(pageHead('适配器 / 能力清单', '查看游戏是否连上，以及 NPC 能做哪些动作',
    '白名单即唯一闸门：只有这里声明过、且给了执行接口的动作，大脑才可能调用'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  view.append(box)

  const adapterName = h('input', { class: 'input narrow', placeholder: '适配器名，如 mygame' })
  const gameName = h('input', { class: 'input narrow', placeholder: '游戏，如 sims4（可选）' })
  const executeUrl = h('input', {
    class: 'input',
    placeholder: 'http://127.0.0.1:8766/execute（执行接口；不填 = 该适配器没有可执行的动作）',
  })
  const actionsJson = h('textarea', {
    class: 'input', rows: '6',
    placeholder: '[\n  {"name":"cook","description":"用厨房做饭","params":{"dish":{"type":"string","description":"菜名"}}}\n]',
  })
  const compose = foldCard('模拟报到（调试用）',
    h('div', { class: 'mem-compose' },
      h('div', { class: 'fld-row' },
        h('label', { class: 'fld' }, h('span', { text: '适配器名' }), adapterName),
        h('label', { class: 'fld' }, h('span', { text: '游戏（可选）' }), gameName),
        h('button', {
          class: 'btn primary', icon: 'broadcast', text: '报到',
          onclick: async (ev) => {
            try {
              const actions = JSON.parse(actionsJson.value || '[]')
              const info = await api('/api/capabilities')
              const body = { adapter: adapterName.value.trim(),
                             protocol_version: info.protocol_version, actions }
              // game（哪个游戏）：可选，只接收 / 记录 / 回显，不参与路由与隔离
              if (gameName.value.trim()) body.game = gameName.value.trim()
              if (executeUrl.value.trim()) body.execute_url = executeUrl.value.trim()
              const r = await api('/api/capabilities', { method: 'POST', body })
              const warnings = Array.isArray(r.warnings) ? r.warnings : []
              const summary = `已登记 ${r.adapter}${r.game ? `（游戏 ${r.game}）` : ''}：${r.actions.join(' / ')}`
              // 走全局 flash + route()：整页重渲染完成后再统一弹出提示
              if (warnings.length) {
                const detail = warnings
                  .map((w) => `${w.code}@${w.path}（${w.message}）`)
                  .join('；')
                store.flash = {
                  text: `${summary}；${warnings.length} 条警告：${detail}`,
                  kind: 'warn',
                }
              } else {
                store.flash = { text: summary, kind: 'ok' }
              }
              await route()
            } catch (e) { toast(e.message, 'error') }
          },
        })),
      h('label', { class: 'fld' }, h('span', { text: '执行接口地址（可选）' }), executeUrl),
      h('label', { class: 'fld' }, h('span', { text: '动作清单 JSON' }), actionsJson)))

  try {
    const data = await api('/api/capabilities')
    const adapters = Object.entries(data.adapters || {})
    const cards = adapters.length ? adapters.map(([name, m]) => card(
      h('div', { class: 'sec-title' },
        h('span', { class: 'dot', style: m.online ? 'background:var(--green)' : 'background:var(--text-faint)' }),
        ` ${name}　${m.online ? '在线' : '离线（心跳超时 → 不调任何动作）'}　最后心跳 ${fmtAgo(m.last_seen_s_ago)}`),
      h('div', { class: 'kv' },
        h('span', { class: 'k', text: '执行接口' }),
        h('span', { class: 'v', text: m.execute_url || '（没给执行接口 → 大脑不会调它的任何动作）' })),
      h('div', { class: 'chips' }, (m.actions || []).map((a) => h('span', { class: 'chip', text: a.name }))),
      ...(m.actions || []).map((a) => h('div', { class: 'kv' },
        h('span', { class: 'k', text: a.name }),
        h('span', { class: 'v', text: `${a.description || ''}${a.params && Object.keys(a.params).length ? `　参数：${Object.entries(a.params).map(([k, v]) => `${k}=${typeof v === 'object' && v !== null ? JSON.stringify(v) : v}`).join('，')}` : ''}` })))))
      : [card(h('div', { class: 'hint', text: `还没有适配器报到（心跳超时 ${data.heartbeat_timeout_s}s）。可以在下面的「模拟报到（调试用）」里模拟一次。` }))]
    // 适配器卡片单独成网格：卡片少（1 个）时 auto-fit 自动退成通栏，多时并排
    box.replaceChildren(h('div', { class: 'adapter-grid' }, ...cards), compose)
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}
