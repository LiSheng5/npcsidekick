/* 失控NPC Console · 页面：试对话（真流式 + 动作回报闭环）。 */
'use strict'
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
        toast(`清空试对话记录失败：${e.message}`, 'error')
        return
      }
    }
    turns.replaceChildren(playEmpty())
    framesBox.textContent = '帧序列会显示在这里'
    toast('已清空试对话记录（上下文已归零）', 'ok')
  }

  const head = pageHead('试对话（独立窗口）',
    '在这里和 NPC 聊几句，记录与正式聊天分开',
    'POST /api/talk 真流式（delta / action / audio / done）；试对话单独存 store/{id}_play_chat.jsonl，不混入主「聊天记录」；动作由大脑同步调适配器执行（结果不写记忆卡，只回到本轮上下文）',
    h('button', { class: 'btn', icon: 'eraser', text: '清屏', onclick: () => { clearPlay() } }))
  head.classList.add('play-head')
  view.replaceChildren(head)

  // 模型没配好：对话区顶部常驻提示 + 去配置入口
  const llm = llmSummary(store.state)
  const modelWarn = llm.ok ? null : h('div', { class: 'banner warn play-model-warn' },
    h('span', { class: 'banner-ico', 'aria-hidden': 'true' }, icon('alert')),
    h('span', { class: 'banner-text', text: '还没接上模型，现在只会用角色卡的固定回复' }),
    h('button', {
      class: 'btn tiny', icon: 'cpu', text: '去配置',
      onclick: () => { location.hash = '#/model' },
    }))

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

  // 适配器选择：只把在线适配器传给 /api/talk。
  // 传离线适配器会刷新它的心跳（后端 touch），页面上会假装在线 —— 离线项直接禁用。
  const adaptersState = (store.state && store.state.adapters) || {}
  const adapterNames = Object.keys(adaptersState)
  const onlineAdapters = adapterNames.filter((m) => adaptersState[m].online)
  let adapterChoice = onlineAdapters[0] || ''
  const adapterSelect = adapterNames.length
    ? h('select', { class: 'input' },
        h('option', { value: '', text: onlineAdapters.length ? '不指定（仅一个在线适配器时自动用它）' : '不指定（当前没有在线适配器）' }),
        ...adapterNames.map((m) => h('option', {
          value: m,
          text: `${m}（${adaptersState[m].online ? '在线' : '离线'} · ${adaptersState[m].actions} 动作）`,
          disabled: !adaptersState[m].online,
        })))
    : h('span', { class: 'hint', text: '还没有适配器报到 —— 去「适配器 / 能力」页的「模拟报到（调试用）」模拟一次' })
  if (adapterNames.length) {
    adapterSelect.value = adapterChoice
    adapterSelect.addEventListener('change', () => { adapterChoice = adapterSelect.value })
  }

  // 右栏只放调试项；整栏可收起，默认收起（对话区占满宽度）
  const debug = h('div', { class: 'play-debug', id: 'play-debug', hidden: true },
    h('div', { class: 'sec-title', text: '调试' }),
    h('label', { class: 'fld' }, h('span', { text: 'observation' }), obs),
    h('label', { class: 'fld' },
      h('span', { text: `语音播报${ttsReady ? '' : '（未装 edge-tts）'}` }),
      h('div', { class: 'fld-row' }, voiceOn,
        h('span', { class: 'hint', text: ttsReady
          ? '台词流走完后整段合成；收到 audio 帧自动播放'
          : 'pip install edge-tts 后可用；缺依赖时纯文本保底' }))),
    framesBox)

  const debugToggle = h('button', {
    class: 'btn', type: 'button', icon: 'format', text: '调试',
    'aria-expanded': 'false', 'aria-controls': 'play-debug',
    title: '展开 / 收起右侧调试栏（observation、语音播报、帧序列）',
  })

  const toolbar = h('div', { class: 'play-toolbar' },
    h('div', { class: 'play-pick' }, h('span', { class: 'hint', text: 'NPC：' }),
      npcSelect((id) => { loadHistory(id) })),
    h('div', { class: 'play-pick' }, h('span', { class: 'hint', text: '适配器：' }), adapterSelect),
    h('span', { class: 'spacer' }),
    debugToggle)

  const wrap = h('div', { class: 'play-wrap' },
    h('div', { class: 'play-chat' },
      modelWarn,
      turns,
      h('div', { class: 'composer' }, input, stopBtn, sendBtn)),
    debug)

  const setDebugOpen = (open) => {
    wrap.classList.toggle('debug-open', open)
    debug.hidden = !open
    debugToggle.setAttribute('aria-expanded', String(open))
    setLabel(debugToggle, open ? '收起调试' : '调试')
  }
  debugToggle.addEventListener('click', () => {
    setDebugOpen(!wrap.classList.contains('debug-open'))
  })

  view.append(toolbar, wrap)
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
          adapter: adapterChoice || undefined, channel: 'play' },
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
 * 动作结果不写记忆卡（只作为工具消息回到本轮上下文，完整约定见 docs/spec/protocol.md §3.3）。
 */
function actionReportCard(npcId, act) {
  const status = act.status || (act.ok ? 'done' : 'failed')
  const pending = status === 'running' || status === 'unknown'
  const desc = {
    done: act.ok ? '已完成 —— 结果已作为工具消息回到本轮上下文（不写记忆卡）' : '已执行但失败 —— 结果已回到本轮上下文',
    failed: '没做成（适配器连不上 / 响应非法）—— 结果已回到本轮上下文',
    running: '适配器说还在做 —— 已登记为待定动作，等适配器回报后销账',
    unknown: '同步等待超时 —— 不代表没做成，已登记为待定动作，等适配器回报后销账',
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
