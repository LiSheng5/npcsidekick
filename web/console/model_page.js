/* 失控NPC Console · 模型页：状态 + 连接方式向导 + 模型档案卡。 */
'use strict'
// ── 页面：模型 / 路由 ────────────────────────────────────

// 档位与后端 _EFFORT_VALUES 同口径（minimal/xhigh 按端点方言归一，映射见 docs/reference/config.md）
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
  runtime: '本次改的（立即生效，已落盘）',
}

async function renderModel(view) {
  view.replaceChildren(pageHead('模型', '选厂商、填 Key、挑一个模型，保存后立即生效',
    '厂商直连 / 自定义端点（含 OpenRouter 等第三方网关）→ 填 key → 自动拉模型列表选模型；改完立即生效，并记进 store/llm_config.json'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  view.append(box)

  let cur
  try {
    cur = await api('/api/llm')
  } catch (e) {
    box.replaceChildren(banner(`加载失败：${e.message}`, 'error'))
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
    '这个地址不是厂商官方端点：如果是你自建的服务器没问题；如果是第三方中转 / 聚合网关（OpenRouter、One API 等），对话内容与 API Key 都会经过运营方，对方技术上可以看到。请确认你信任这个地址。',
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
      base.placeholder = 'OpenAI 兼容端点，例：http://localhost:11434/v1 或 https://openrouter.ai/api/v1'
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
      : { text: `已保存，但仍缺 ${llmMissingText(next.missing)} —— /api/talk 走角色卡 rules 回复`, kind: 'error' }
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

  // 表单是否有未保存的修改 —— 测试只测「已保存的配置」，草稿没保存就先提示。
  // 基准值在页面初始化完成后抓一次（未配置时页面会先填上默认厂商端点，不能直接和 cur 比）
  const formState = () => ({
    base: normUrl(mode === 'preset' && vendors.length ? vendorSel.value : base.value),
    model: currentModel(),
    effort: effort.value,
    noThink: noThink.checked,
    win: win.value.trim(),
    apiKey: apiKey.value,
  })
  let baseline = null
  const isDirty = () => {
    if (!baseline) return false
    const now = formState()
    return Object.keys(now).some((k) => now[k] !== baseline[k])
  }

  const testResult = h('div', { class: 'test-result' })
  const testBtn = h('button', { class: 'btn', icon: 'send', text: '发一句测试', onclick: () => runTest() })
  async function runTest() {
    if (isDirty()) {
      testResult.replaceChildren(banner('表单有未保存的修改 —— 先点「保存并应用」，再发测试', 'warn'))
      return
    }
    testBtn.disabled = true
    testResult.replaceChildren(h('p', { class: 'hint', text: '正在用已保存的配置发一句测试…' }))
    try {
      const res = await api('/api/llm/test', { method: 'POST' })
      if (res.ok) {
        testResult.replaceChildren(banner(
          `测试成功（${res.elapsed_ms} ms）${res.reply ? `：模型回复「${res.reply}」` : '：模型已响应'}`, 'ok'))
      } else {
        testResult.replaceChildren(banner(
          `测试失败（${res.elapsed_ms} ms）：${res.error || '未知错误'}`, 'error'))
      }
    } catch (e) {
      testResult.replaceChildren(banner(`测试请求失败：${e.message}`, 'error'))
    } finally {
      testBtn.disabled = false
    }
  }

  syncMode()
  renderModelPicker([])   // 先把手输框填上已配的模型名；拉到列表后再换成下拉
  baseline = formState()  // 初始化完成后的表单值 = 未修改的基准
  lookupCard(draft.model) // 已有配置的话，进页面就看到它的档案卡
  api('/api/llm/catalog?limit=1')
    .then((r) => renderCatalog(r.catalog))
    .catch(() => { catalogText.textContent = '模型目录：读取失败（不影响对话）' })

  // 跨页一次性提示统一由 route() 消费（保存 / 删除 / 重置统计都走那里）
  // 三张卡各有语义类：宽屏（>1080）下按网格摆放 —— 左「连接方式」表单，右「状态 + 高级选项」
  const statusCard = modelStatusCard(cur)
  statusCard.classList.add('model-status-card')
  const formCard = card(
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
      catalogLine,
      ...(cur.api_key && cur.api_key.from_page
        ? [banner('已保存的 key 是明文存在 store/llm_config.json —— 不要分享、不要提交这个文件（store/ 已在 .gitignore，不会进仓库）', 'error'),
           h('div', { class: 'filter-row' },
             h('button', { class: 'btn tiny danger', icon: 'trash', text: '删掉明文 key（改用环境变量）', onclick: clearKey }))]
        : [h('p', { class: 'hint', text: '填了 key 就是明文存盘（store/ 不进仓库，但本机能读到）；更安全的是留空、用环境变量 NPC_API_KEY。' })]),
      h('div', { class: 'filter-row' },
        h('button', { class: 'btn primary', icon: 'check', text: '保存并应用', onclick: apply }),
        testBtn,
        h('button', { class: 'btn', icon: 'rotate', text: '恢复环境变量默认', onclick: reset })),
      testResult)
  formCard.classList.add('model-form-card')
  const advCard = foldCard('高级选项',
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
      winHintEl)
  advCard.classList.add('model-adv-card')
  // 右列：状态卡 + 高级选项同容器紧贴叠放（分开放会被左侧表单的行高拉出空隙）
  box.replaceChildren(h('div', { class: 'model-side' }, statusCard, advCard), formCard)

  // 已配了 key 且有端点/模型可推断才自动拉，别拿空配置乱撞
  if (cur.api_key && cur.api_key.present) {
    if (normUrl(cur.base_url) || cur.model) pullModels({ useDraft: false })
    else pullHint.textContent = '选好连接方式、填 key 后点「连接并拉取模型」'
  } else {
    pullHint.textContent = '填 key 后点「连接并拉取模型」（也可以保存后再回来拉）'
  }
}

/** 模型页顶部状态卡：一行结论 + 默认收起的详细状态（GET /api/llm 的展示面）。 */
function modelStatusCard(cur) {
  const missing = cur.missing || []
  const statusLine = cur.ready
    ? `已接上 · ${cur.model || '（未命名模型）'}`
    : `未接上 · 缺 ${llmMissingText(missing) || '（未知）'}`
  return card(
    h('div', { class: 'model-status', title: cur.ready ? null : `缺 ${llmMissingRaw(missing)}` },
      h('span', { class: 'dot', style: cur.ready ? 'background:var(--green)' : 'background:var(--red)' }),
      h('span', { text: statusLine })),
    ...(cur.api_key && cur.api_key.perm_hint
      ? [h('p', { class: 'hint', text: cur.api_key.perm_hint })]
      : []),
    h('details', { class: 'fld-help' },
      h('summary', { text: '详细状态' }),
      h('div', { class: 'model-status-detail' },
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
            : '未配置 —— 在「连接方式」里填写，或放环境变量 NPC_API_KEY / 工程根 api_key.txt' })))))
}
