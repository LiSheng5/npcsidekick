/* 失控NPC Console · 页面：适配器 / 能力清单。 */
'use strict'
// ── 页面：适配器 / 能力清单 ──────────────────────────────────

async function renderAdapters(view) {
  view.replaceChildren(pageHead('适配器 / 能力清单', '查看游戏是否连上、角色能做哪些动作',
    '数据来自 POST /api/capabilities 与适配器心跳'))
  const box = h('div', { class: 'page-body' }, stateBlock('', '加载中…'))
  view.append(box)

  const adapterName = h('input', { class: 'input narrow', placeholder: '适配器名，如 mygame' })
  const gameName = h('input', { class: 'input narrow', placeholder: '游戏，如 sims4（可选）' })
  const executeUrl = h('input', {
    class: 'input',
    placeholder: 'http://127.0.0.1:8766/execute（执行地址；不填 = 该适配器没有可执行的动作）',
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
              const summary = `已报到 ${r.adapter}${r.game ? `（游戏 ${r.game}）` : ''}：${r.actions.join(' / ')}`
              // 走全局 flash + route()：整页重渲染完成后再统一弹出提示
              if (warnings.length) {
                const detail = warnings
                  .map((w) => `${w.code}@${w.path}：${w.message}`)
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
      h('label', { class: 'fld' }, h('span', { text: '执行地址（可选）' }), executeUrl),
      h('label', { class: 'fld' }, h('span', { text: '动作清单 JSON' }), actionsJson)))

  try {
    const data = await api('/api/capabilities')
    const adapters = Object.entries(data.adapters || {})
    const note = h('p', {
      class: 'page-note hint',
      text: '只有在这里声明过、且给出了执行地址的动作，大脑才会调用。',
    })
    const cards = adapters.length ? adapters.map(([name, m]) => card(
      h('div', { class: 'sec-title' },
        h('span', { class: m.online ? 'dot on' : 'dot' }),
        ` ${name}　${m.online ? '在线' : '离线'}　最后心跳 ${fmtAgo(m.last_seen_s_ago)}`),
      h('div', { class: 'kv' },
        h('span', { class: 'k', text: '执行地址' }),
        h('span', {
          class: 'v',
          text: m.execute_url || '没有提供执行地址，大脑不会调用它的任何动作',
          title: m.online ? null : '心跳超时，不会调用它的任何动作',
        })),
      ...(m.actions || []).map((a) => h('div', { class: 'kv' },
        h('span', { class: 'k', text: a.name }),
        h('span', { class: 'v', text: `${a.description || ''}${a.params && Object.keys(a.params).length ? `　参数：${Object.entries(a.params).map(([k, v]) => `${k}=${typeof v === 'object' && v !== null ? JSON.stringify(v) : v}`).join('，')}` : ''}` })))))
      : [card(
          h('div', { class: 'state' },
            h('p', { text: '还没有适配器报到。启动游戏适配器后会自动出现在这里。' }),
            h('p', { class: 'hint' },
              '调试：',
              h('button', {
                class: 'btn tiny', type: 'button', text: '模拟一次报到',
                onclick: () => {
                  compose.open = true
                  compose.scrollIntoView({ block: 'nearest' })
                },
              }))))]
    // 适配器卡片单独成网格：卡片少（1 个）时 auto-fit 自动退成通栏，多时并排
    box.replaceChildren(note, h('div', { class: 'adapter-grid' }, ...cards), compose)
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}
