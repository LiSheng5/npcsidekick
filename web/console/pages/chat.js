/* 失控NPC Console · 页面：聊天记录（含归档查看 / 恢复 / 删除）。 */
'use strict'
// ── 页面：聊天记录 ────────────────────────────────────────

// 聊天记录每页条数（请求 limit 与「加载更早」的步进共用，别再各写一个 200）
const CHAT_PAGE_SIZE = 200

async function renderChat(view) {
  // 压缩阈值由 NPC_SUMMARY_RATIO / NPC_SUMMARY_KEEP_RECENT 决定（/api/state 下发），页面不写死
  const s = store.state || {}
  const threshold = (s.summary_ratio != null && s.summary_keep_recent != null)
    ? `提示用到上下文窗口 ${Math.round(s.summary_ratio * 100)}% 时旧轮次被压成摘要（保留最近 ${s.summary_keep_recent} 轮）`
    : '提示超压缩阈值时旧轮次被压成摘要（阈值见 /api/state）'
  view.replaceChildren(pageHead('聊天记录', '查看、归档或删除聊天记录',
    `store/{id}_chat.jsonl，逐轮追加；${threshold}`))

  const box = h('div', { class: 'chat-section' }, stateBlock('', '加载中…'))
  const archivesHost = h('div', { class: 'archive-section', hidden: true })
  const body = h('div', { class: 'page-body' }, box, archivesHost)

  let tab = 'chat'
  const tabChat = h('button', { class: 'seg-item on', type: 'button', role: 'tab', 'aria-selected': 'true', text: '聊天记录' })
  const tabArch = h('button', { class: 'seg-item', type: 'button', role: 'tab', 'aria-selected': 'false', text: '归档记录' })
  const tabBar = h('div', { class: 'seg', role: 'tablist', 'aria-label': '聊天记录视图' }, tabChat, tabArch)
  const search = h('input', {
    class: 'input chat-search', type: 'search', placeholder: '搜索已显示的消息…', 'aria-label': '搜索聊天记录',
  })

  const archiveBtn = h('button', {
    class: 'btn', icon: 'archive', text: '归档',
    title: '把当前聊天记录与滚动摘要移入归档并清空（之后可查看或恢复）',
  })
  const deleteBtn = h('button', {
    class: 'btn danger', icon: 'trash', text: '删除',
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

  const applySearch = () => {
    const q = search.value.trim().toLowerCase()
    const host = box.querySelector('.chat-turns')
    if (!host) return
    host.querySelector('.chat-no-match')?.remove()
    let visible = 0
    for (const turn of host.querySelectorAll('.turn')) {
      const hit = !q || (turn.dataset.search || '').includes(q)
      turn.hidden = !hit
      if (hit) visible += 1
    }
    if (q && !visible) {
      host.append(h('div', { class: 'state chat-no-match' }, h('p', { text: '没有匹配的消息。' })))
    }
  }
  box._applySearch = applySearch

  const applyTab = () => {
    box.hidden = tab !== 'chat'
    archivesHost.hidden = tab !== 'archive'
    tabChat.className = 'seg-item' + (tab === 'chat' ? ' on' : '')
    tabArch.className = 'seg-item' + (tab === 'archive' ? ' on' : '')
    tabChat.setAttribute('aria-selected', String(tab === 'chat'))
    tabArch.setAttribute('aria-selected', String(tab === 'archive'))
    for (const el of [search, archiveBtn, deleteBtn]) el.hidden = tab !== 'chat'
    if (tab === 'chat') applySearch()
  }
  tabChat.addEventListener('click', () => { tab = 'chat'; applyTab() })
  tabArch.addEventListener('click', () => { tab = 'archive'; applyTab() })
  search.addEventListener('input', applySearch)

  archiveBtn.addEventListener('click', async () => {
    const npcId = store.npcId
    if (!npcId) return
    const ok = await confirmDialog({
      title: '归档当前聊天记录？',
      message: [
        '当前聊天记录与滚动摘要会移入归档并清空，角色之后的聊天记录从空白开始。',
        '记忆卡不受影响；归档后可在本页「归档」里查看、恢复或删除。',
      ],
      confirmText: '归档',
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat/archive`, { method: 'POST' })
      await refresh(npcId)
      toast('已归档，当前聊天记录已清空', 'ok')
    } catch (e) { toast(e.message, 'error') }
  })

  deleteBtn.addEventListener('click', async () => {
    const npcId = store.npcId
    if (!npcId) return
    const ok = await confirmDialog({
      title: '删除全部聊天记录？',
      message: [
        '将永久删除该角色的全部聊天记录与滚动摘要，不可撤销。',
        '记忆卡不受影响。',
      ],
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    try {
      await api(`/api/npcs/${npcId}/chat`, { method: 'DELETE' })
      await refresh(npcId)
      toast('聊天记录已删除', 'ok')
    } catch (e) { toast(e.message, 'error') }
  })

  const hasNpc = Boolean(store.npcId)
  syncActions(hasNpc)
  view.append(
    h('div', { class: 'page-toolbar' },
      tabBar, search, h('span', { class: 'spacer' }),
      archiveBtn, deleteBtn),
    body)
  await refresh(store.npcId)
  applyTab()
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
  const searchText = `${m.content || ''} ${tools.map((t) => t.name || '').join(' ')}`.toLowerCase()
  return h('div', { class: 'turn', 'data-search': searchText },
    h('div', { class: isMe ? 'bubble me' : 'bubble npc', text: m.content }),
    toolLine,
    h('div', { class: isMe ? 'turn-meta me' : 'turn-meta npc', text: `${isMe ? '玩家' : '角色'}　${fmtClock(m.ts)}` }))
}

function chatSummaryCard(d) {
  const pct = Math.min(100, (d.estimated_tokens / d.summary_threshold) * 100)
  const s = store.state || {}
  const thresholdTip = (s.summary_ratio != null && s.summary_keep_recent != null)
    ? `提示用到上下文窗口 ${Math.round(s.summary_ratio * 100)}% 时旧轮次被压成摘要（保留最近 ${s.summary_keep_recent} 轮）`
    : '提示超压缩阈值时旧轮次被压成摘要'
  return card(
    h('div', { class: 'card-head' },
      h('div', { class: 'sec-title', text: '摘要' }),
      h('span', {
        class: 'hint',
        text: `${fmtWindow(d.estimated_tokens)} / ${fmtWindow(d.summary_threshold)} token`,
        title: thresholdTip,
      })),
    h('div', { class: 'bar' }, h('i', { class: 'bar-fill', 'data-pct': String(pct) })),
    h('details', { class: 'fld-help' },
      h('summary', { text: '详细状态' }),
      h('div', { class: 'kv' }, h('span', { class: 'k', text: '已折进摘要' }),
        h('span', { class: 'v', text: `${d.summary.covered} 条消息` })),
      d.summary.summary
        ? h('div', { class: 'dbg-box', text: d.summary.summary })
        : h('div', { class: 'hint', text: '还没有摘要，未到压缩阈值' })))
}

/** 加载聊天记录。offset = 已看过的最新条数；append=true 时把更早的一页 prepend 到上方
 *  （只更新列表，阅读位置靠 scrollTop 补偿保持不动）。
 *  box._chatSeq 防切角色后旧请求迟到覆盖新选择。 */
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
      const scroller = box.closest('.page-body')
      const fromBottom = scroller ? scroller.scrollHeight - scroller.scrollTop : 0
      if (turnsHost) turnsHost.prepend(...d.turns.map(chatTurnRow))
      const hintEl = box.querySelector('.chat-range')
      if (hintEl) hintEl.textContent = hintText
      moreHost.replaceChildren(hasMore
        ? h('button', { class: 'btn', icon: 'chevron-down', text: '加载更早', onclick: () => loadChat(box, npcId, offset + d.limit, true) })
        : h('div', { class: 'act-end', text: '没有更早的了' }))
      if (scroller) scroller.scrollTop = scroller.scrollHeight - fromBottom   // 视口停在原来的位置
      box._applySearch?.()
      return
    }

    const turns = d.turns.map(chatTurnRow)
    const kids = [
      chatSummaryCard(d),
      ...(turns.length ? [h('p', { class: 'hint chat-range', text: hintText })] : []),
      h('div', { class: 'chat-turns' },
        ...(turns.length
          ? turns
          : [h('div', { class: 'state' },
              h('p', { text: '还没有聊天记录。在「试对话」里聊几句，或在游戏里和角色说话。' }))])),
      ...(turns.length ? [h('div', { class: 'chat-more' }, hasMore
        ? h('button', { class: 'btn', icon: 'chevron-down', text: '加载更早', onclick: () => loadChat(box, npcId, offset + d.limit, true) })
        : h('div', { class: 'act-end', text: '没有更早的了' }))] : []),
    ]
    box.replaceChildren(...kids)
    box._applySearch?.()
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
  // 动态进度条宽度用 CSS 变量写入（不写行内 style 文本以外的实现）
  for (const node of box.querySelectorAll('.bar-fill')) {
    node.style.width = `${node.dataset.pct}%`
  }
}

/** 加载该角色的归档列表（时间倒序）；每行可查看 / 恢复 / 删除。 */
async function loadArchives(host, npcId) {
  const seq = (host._archSeq = (host._archSeq || 0) + 1)
  if (!npcId) { host.replaceChildren(); return }
  try {
    const d = await api(`/api/npcs/${npcId}/chat/archives`)
    if (seq !== host._archSeq) return
    const rows = d.archives.map((a) => archiveRow(host, npcId, a))
    host.replaceChildren(
      h('div', { class: 'sec-title', text: `归档记录（${d.count}）` }),
      ...(rows.length
        ? [h('div', { class: 'card archive-list-card' }, ...rows)]
        : [h('div', { class: 'state' }, h('p', { text: '还没有归档的聊天记录' }))]))
  } catch (e) {
    if (seq !== host._archSeq) return
    host.replaceChildren(banner(`归档列表加载失败：${e.message}`, 'error'))
  }
}

function archiveMoreBtn(host, npcId, archiveId, offset, limit, hasMore) {
  return hasMore
    ? h('button', {
        class: 'btn', icon: 'chevron-down', text: '加载更早',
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
      const scroller = host.closest('.page-body')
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
      ...(turns.length ? [h('p', { class: 'hint archive-range', text: hintText })] : []),
      h('div', { class: 'chat-turns' },
        ...(turns.length ? turns : [h('div', { class: 'state' }, h('p', { text: '这份归档没有消息' }))])),
      ...(turns.length ? [h('div', { class: 'archive-more' }, archiveMoreBtn(host, npcId, archiveId, offset, d.limit, hasMore))] : []))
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
    class: 'btn danger tiny', icon: 'trash', text: '删除',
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
      const chatBox = host.closest('.page-body')?.querySelector('.chat-section')
      await loadChat(chatBox, npcId, 0)
      await loadArchives(host, npcId)
      if (chatBox) toast('已恢复归档为当前聊天记录', 'ok')
    } catch (e) { toast(e.message, 'error') }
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
      toast('归档已删除', 'ok')
    } catch (e) { toast(e.message, 'error') }
  })

  return h('div', { class: 'archive-row' },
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
