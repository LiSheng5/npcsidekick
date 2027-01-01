/* 失控NPC Console · 页面：记忆卡。 */
'use strict'
function impClass(n) { return n >= 8 ? 'imp hi' : n >= 5 ? 'imp mid' : 'imp lo' }

// ── 页面：记忆卡 ──────────────────────────────────────────

async function renderMemory(view) {
  view.replaceChildren(pageHead('记忆卡', '查看和修改角色记住的事',
    'store/{id}_memory.json，记忆卡的增删改查界面'))
  const ui = { query: '', category: '', sort: 'time_desc', selected: new Set() }
  const npcId = store.npcId

  const search = h('input', {
    class: 'input', type: 'search', placeholder: '搜索记忆内容…', 'aria-label': '搜索记忆内容',
  })
  const catSel = h('select', { class: 'input narrow', 'aria-label': '按分类筛选' })
  const sortSel = h('select', { class: 'input narrow', 'aria-label': '排序' },
    h('option', { value: 'time_desc', text: '最新在前' }),
    h('option', { value: 'time_asc', text: '最早在前' }),
    h('option', { value: 'imp_desc', text: '重要性从高到低' }),
    h('option', { value: 'imp_asc', text: '重要性从低到高' }))
  sortSel.value = ui.sort
  const countHint = h('span', { class: 'hint' })
  const bulkBtn = h('button', {
    class: 'btn danger', icon: 'trash', text: '批量删除', disabled: true,
    title: '删除勾选的记忆条目（会先确认）',
  })
  const toolbar = h('div', { class: 'page-toolbar' },
    search, catSel, sortSel, h('span', { class: 'spacer' }), countHint, bulkBtn)
  const box = h('div', { class: 'page-body' })
  view.append(toolbar, box)

  if (!npcId) {
    toolbar.hidden = true
    box.replaceChildren(banner('先建一张角色卡', 'error'))
    return
  }

  let entries = []
  const listHost = h('div', { class: 'mem-list-wrap' })

  // 顶部添加表单：一次创建，加载/刷新只重画列表，不丢正在输入的内容
  const contentEl = h('input', { class: 'input', id: 'mem-content', placeholder: '要记住的事' })
  const impEl = h('input', { class: 'input x-narrow', id: 'mem-imp', type: 'number', min: '0', max: '9', value: '5' })
  const catEl = h('input', { class: 'input narrow', id: 'mem-cat', placeholder: 'general' })
  const compose = h('div', { class: 'mem-compose' },
    h('div', { class: 'fld-row' },
      h('label', { class: 'fld grow' }, h('span', { text: '内容' }), contentEl),
      h('label', { class: 'fld' }, h('span', { text: '重要性 0-9' }), impEl),
      h('label', { class: 'fld' }, h('span', { text: '分类' }), catEl),
      h('button', {
        class: 'btn primary', icon: 'plus', text: '添加',
        onclick: async () => {
          if (!contentEl.value.trim()) {
            toast('请先填写内容', 'error')
            contentEl.focus()
            return
          }
          try {
            await api(`/api/npcs/${npcId}/memory`, {
              method: 'POST',
              body: {
                content: contentEl.value,
                importance: Number(impEl.value || 5),
                category: catEl.value || undefined,
              },
            })
            contentEl.value = ''
            impEl.value = '5'
            catEl.value = ''
            await load()
            toast('已添加一条记忆', 'ok')
          } catch (e) { toast(e.message, 'error') }
        },
      })))
  box.append(compose, listHost)

  const updateBulk = () => {
    const n = ui.selected.size
    bulkBtn.disabled = !n
    setLabel(bulkBtn, n ? `批量删除（${n}）` : '批量删除')
  }

  const visibleEntries = () => {
    const q = ui.query.trim().toLowerCase()
    const list = entries.filter((e) => {
      if (q && !String(e.content || '').toLowerCase().includes(q)) return false
      if (ui.category && e.category !== ui.category) return false
      return true
    })
    const byTime = (a, b) => (b.created_at || 0) - (a.created_at || 0)
    if (ui.sort === 'time_desc') list.sort(byTime)
    else if (ui.sort === 'time_asc') list.sort((a, b) => -byTime(a, b))
    else if (ui.sort === 'imp_desc') list.sort((a, b) => (b.importance || 0) - (a.importance || 0) || byTime(a, b))
    else if (ui.sort === 'imp_asc') list.sort((a, b) => (a.importance || 0) - (b.importance || 0) || byTime(a, b))
    return list
  }

  const syncCategoryOptions = () => {
    const cats = [...new Set(entries.map((e) => e.category).filter(Boolean))].sort()
    if (ui.category && !cats.includes(ui.category)) ui.category = ''
    catSel.replaceChildren(
      h('option', { value: '', text: '全部分类' }),
      ...cats.map((c) => h('option', { value: c, text: c })))
    catSel.value = ui.category
  }

  const renderList = () => {
    // 选中的 id 可能已被删除，先清理
    const allIds = new Set(entries.map((e) => e.id))
    for (const id of [...ui.selected]) if (!allIds.has(id)) ui.selected.delete(id)
    syncCategoryOptions()
    updateBulk()
    const vis = visibleEntries()
    countHint.textContent = vis.length === entries.length
      ? `共 ${entries.length} 条`
      : `匹配 ${vis.length} / ${entries.length} 条`
    if (!entries.length) {
      listHost.replaceChildren(h('div', { class: 'state' },
        h('p', { text: '还没有记忆。聊天时角色会自己记，也可以在上面手动添加' })))
      return
    }
    if (!vis.length) {
      listHost.replaceChildren(h('div', { class: 'state' }, h('p', { text: '没有匹配的记忆。' })))
      return
    }
    listHost.replaceChildren(h('div', { class: 'card mem-list-card' },
      ...vis.map((e) => memoryRow(e))))
  }

  async function load() {
    try {
      const data = await api(`/api/npcs/${npcId}/memory`)
      entries = data.entries || []
      renderList()
    } catch (e) {
      listHost.replaceChildren(loadFail(e))
    }
  }

  search.addEventListener('input', () => {
    ui.query = search.value
    ui.selected.clear()
    renderList()
  })
  catSel.addEventListener('change', () => {
    ui.category = catSel.value
    ui.selected.clear()
    renderList()
  })
  sortSel.addEventListener('change', () => {
    ui.sort = sortSel.value
    renderList()
  })
  bulkBtn.addEventListener('click', async () => {
    const ids = [...ui.selected]
    if (!ids.length) return
    const ok = await confirmDialog({
      title: `删除选中的 ${ids.length} 条记忆？`,
      message: ['删除后不可撤销。', '只删选中的条目，记忆卡里的其他条目不动。'],
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      for (const id of ids) {
        await api(`/api/npcs/${npcId}/memory/${id}`, { method: 'DELETE' })
      }
      ui.selected.clear()
      await load()
      toast(`已删除 ${ids.length} 条记忆`, 'ok')
    } catch (e) {
      await load()
      toast(e.message, 'error')
    }
  })

  function memoryRow(entry) {
    const selected = ui.selected.has(entry.id)
    const cb = h('input', {
      type: 'checkbox', class: 'mem-check', checked: selected,
      'aria-label': `选择这条记忆：${entry.content.slice(0, 20)}`,
    })
    cb.addEventListener('change', () => {
      if (cb.checked) ui.selected.add(entry.id)
      else ui.selected.delete(entry.id)
      updateBulk()
      row.classList.toggle('selected', cb.checked)
    })
    const ageSec = entry.created_at ? Math.max(0, Date.now() / 1000 - entry.created_at) : null
    const meta = h('div', { class: 'mem-meta' },
      h('span', {
        class: impClass(entry.importance), text: String(entry.importance),
        title: `重要性 ${entry.importance}（0–9）`,
      }),
      h('span', { class: 'chip', text: entry.category }),
      // origin 只读：有就展示来源（seed / player / imported），编辑框里不提供修改
      entry.origin ? h('span', {
        class: 'chip', text: `来源 ${entry.origin}`,
        title: '只读来源标记（seed / player / imported），不能在这里修改',
      }) : null,
      h('span', { text: fmtAgo(ageSec), title: fmtClock(entry.created_at) }),
      h('span', { text: fmtClock(entry.created_at) }))

    const row = h('div', { class: `mem-row${selected ? ' selected' : ''}` },
      cb,
      h('code', { class: 'mem-id', text: entry.id.slice(0, 6), title: `完整 id：${entry.id}` }),
      h('div', { class: 'mem-main' },
        h('div', { class: 'mem-content', text: entry.content }),
        meta),
      h('div', { class: 'mem-actions' },
        h('button', {
          class: 'btn tiny', icon: 'edit', text: '编辑',
          onclick: () => row.replaceWith(editRow(entry)),
        }),
        h('button', {
          class: 'btn danger tiny', icon: 'trash', text: '删除',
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
              ui.selected.delete(entry.id)
              await load()
              toast('已删除该条记忆', 'ok')
            } catch (e) { toast(e.message, 'error') }
          },
        })))
    return row
  }

  function editRow(entry) {
    const content = h('textarea', { class: 'input', rows: '3', value: entry.content })
    const imp = h('input', { class: 'input x-narrow', type: 'number', min: '0', max: '9', value: String(entry.importance) })
    const cat = h('input', { class: 'input narrow', value: entry.category })
    return h('div', { class: 'mem-row editing' },
      h('div', { class: 'mem-main' },
        content,
        h('div', { class: 'fld-row' },
          h('label', { class: 'fld' }, h('span', { text: '重要性' }), imp),
          h('label', { class: 'fld' }, h('span', { text: '分类' }), cat))),
      h('div', { class: 'mem-actions' },
        h('button', {
          class: 'btn primary tiny', icon: 'check', text: '保存',
          onclick: async () => {
            if (!content.value.trim()) {
              toast('内容不能为空', 'error')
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
              await load()
              toast('已保存修改', 'ok')
            } catch (e) { toast(e.message, 'error') }
          },
        }),
        h('button', { class: 'btn tiny', icon: 'x', text: '取消', onclick: () => renderList() })))
  }

  await load()
}
