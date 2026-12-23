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
  view.replaceChildren(pageHead('聊天记录', '查看、归档或删除和 NPC 的对话',
    `store/{id}_chat.jsonl —— 逐轮追加；${threshold}`))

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
 *  （只更新列表，阅读位置靠 scrollTop 补偿保持不动）。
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
      if (scroller) scroller.scrollTop = scroller.scrollHeight - fromBottom   // 视口停在原来的位置
      return
    }

    const turns = d.turns.map(chatTurnRow)
    const kids = [
      chatSummaryCard(d),
      ...(turns.length ? [h('p', { class: 'hint chat-range', text: hintText })] : []),
      h('div', { class: 'chat-turns' },
        ...(turns.length ? turns : [h('div', { class: 'state' }, h('p', { text: '还没有聊天记录' }))])),
      ...(turns.length ? [h('div', { class: 'chat-more' }, hasMore
        ? h('button', { class: 'btn load-more', icon: 'chevron-down', text: '加载更早', onclick: () => loadChat(box, npcId, offset + d.limit, true) })
        : h('div', { class: 'act-end', text: '没有更早的了' }))] : []),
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
