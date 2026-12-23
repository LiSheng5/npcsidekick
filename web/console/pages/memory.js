/* 失控NPC Console · 页面：记忆卡。 */
'use strict'
function impClass(n) { return n >= 8 ? 'imp hi' : n >= 5 ? 'imp mid' : 'imp lo' }

// ── 页面：记忆卡 ──────────────────────────────────────────

async function renderMemory(view) {
  view.replaceChildren(pageHead('记忆卡', '查看和手动修改 NPC 记住的事',
    'store/{id}_memory.json —— 「人工手改」的界面（条目级增删改在这）'))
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
            const contentEl = $('#mem-content', box)
            if (!contentEl.value.trim()) {
              bannerFlash(box, '请先填写内容', 'error')
              contentEl.focus()
              return
            }
            try {
              await api(`/api/npcs/${npcId}/memory`, {
                method: 'POST',
                body: {
                  content: contentEl.value,
                  importance: Number($('#mem-imp', box).value || 5),
                  category: $('#mem-cat', box).value || undefined,
                },
              })
              await loadMemory(box, npcId)
              bannerFlash(box, '已添加一条记忆', 'ok')
            } catch (e) { bannerFlash(box, e.message, 'error') }
          },
        })))

    const rows = data.entries.map((e) => memoryRow(box, npcId, e))
    box.replaceChildren(compose,
      h('p', { class: 'hint', text: `${data.count} 条` }),
      ...(rows.length ? rows : [h('div', { class: 'state' }, h('p', { text: '还没有记忆。聊天时 NPC 会自己记，也可以在上面手动添加' }))]))
  } catch (e) {
    box.replaceChildren(loadFail(e))
  }
}

function memoryRow(box, npcId, entry) {
  const meta = h('div', { class: 'mem-meta' },
    h('span', { class: impClass(entry.importance), text: `imp ${entry.importance}` }),
    h('span', { class: 'chip', text: entry.category }),
    // origin 只读：有就展示来源（seed / player / imported），编辑框里不提供修改
    entry.origin ? h('span', {
      class: 'chip', text: `来源 ${entry.origin}`,
      title: '只读来源标记（seed / player / imported），不能在这里修改',
    }) : null,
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
            await loadMemory(box, npcId)
            bannerFlash(box, '已删除该条记忆', 'ok')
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
          if (!content.value.trim()) {
            bannerFlash(box, '内容不能为空', 'error')
            content.focus()
            return
          }
          try {
            await api(`/api/npcs/${npcId}/memory/${entry.id}`, {
              method: 'PUT',
              body: {
                content: content.value, importance: Number(imp.value),
                category: cat.value,
              },
            })
            await loadMemory(box, npcId)
            bannerFlash(box, '已保存修改', 'ok')
          } catch (e) { bannerFlash(box, e.message, 'error') }
        },
      }),
      h('button', { class: 'btn tiny', icon: 'x', text: '取消', onclick: () => loadMemory(box, npcId) })))
}
