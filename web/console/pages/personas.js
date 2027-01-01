/* 失控NPC Console · 页面：角色卡。 */
'use strict'
// ── 页面：角色卡 ──────────────────────────────────────────

// 新建卡的骨架：除 id 外全是可选的。想怎么写就怎么写，用不上的键直接删掉。
const NEW_PERSONA_TPL = {
  id: '', name: '', profile: '', voice: '', relations: [],
  rules: { replies: {}, fallback: '嗯。' },
  entity_synonyms: {},
}

// 结构化人设五项：与 profile 互斥（写了 profile，这五项会被后端全部忽略）
const STRUCTURED_KEYS = ['identity', 'personality', 'speech_style', 'voice_samples', 'taboos']

// 与后端 core/paths.py 的 NPC_ID_RE 同口径（Python 的 \w 含中文，JS 用 Unicode 属性转义）。
// `_` 开头是模板/说明文件的保留前缀，不能当角色 id。
const NPC_ID_RE = /^[\p{L}\p{N}_.-]{1,64}$/u

function npcIdProblem(id) {
  if (!id) return 'id 不能为空'
  if (id === '.' || id === '..') return 'id 不能是 . 或 ..'
  if (id.startsWith('_')) return 'id 不能以下划线开头（那是模板/说明文件的保留前缀）'
  if (!NPC_ID_RE.test(id)) return 'id 只能用字母（含中文）/数字/下划线/点/连字符，长度 1–64'
  return ''
}

function fieldHelp() {
  // 字段说明由 /api/state 下发（单一来源：console_api.PERSONA_FIELD_HELP），前端只渲染
  const rows = (store.state && store.state.persona_field_help) || []
  return h('details', { class: 'fld-help' },
    h('summary', { text: '这些字段怎么填？' }),
    h('div', { class: 'fld-table-wrap' },
      h('table', { class: 'fld-table' },
        h('thead', {},
          h('tr', {},
            h('th', { text: '字段' }), h('th', { text: '中文名' }), h('th', { text: '怎么填' }))),
        h('tbody', {}, rows.map(([key, cn, desc]) => h('tr', {},
          h('td', {}, h('code', { text: key })),
          h('td', { text: cn }),
          h('td', { text: desc })))))))
}

// 文案由后端下发，前端只展示。
const keptNote = () => (store.state && store.state.delete_kept_note)
  || '（数据在 store/ 保留，删卡不连带删记忆）'

// 角色卡可选元字段（只读展示用；写仍走表单或 JSON 编辑器，本面板不参与校验与保存）
const PERSONA_META_KEYS = ['schema_version', 'summary', 'author', 'license', 'rating', 'tags', 'requires']

function personaMetaValue(value) {
  return typeof value === 'string' ? value : JSON.stringify(value)
}

/** 只读元数据面板：update(persona) 把当前 JSON 对象的元字段渲染成表格。 */
function personaMetaPanel() {
  const body = h('div', { class: 'fld-table-wrap' })
  const root = h('details', { class: 'fld-help persona-meta' },
    h('summary', { text: '元数据（只读）' }),
    body)
  const update = (persona) => {
    const rows = PERSONA_META_KEYS
      .filter((k) => persona && Object.prototype.hasOwnProperty.call(persona, k)
        && persona[k] !== undefined)
      .map((k) => [k, personaMetaValue(persona[k])])
    if (!rows.length) {
      body.replaceChildren(h('p', {
        class: 'hint',
        text: '这张卡没有元字段（可选：schema_version / summary / author / license / rating / tags / requires）'
          + '，本面板只读，写在上面的原文里。',
      }))
      return
    }
    body.replaceChildren(h('table', { class: 'fld-table' },
      h('thead', {}, h('tr', {},
        h('th', { text: '元字段' }), h('th', { text: '值' }))),
      h('tbody', {}, rows.map(([key, value]) => h('tr', {},
        h('td', {}, h('code', { text: key })),
        h('td', { text: value }))))))
  }
  return { root, update }
}

// ── 角色卡导入 / 导出 ──────────────────────────────────────
// 角色卡 JSON 本身就是分享文件：不套外壳、不改 schema_version、不加 format_version，
// 也不带记忆、头像或聊天记录。导入/导出只用现有的 GET / PUT /api/personas/{id}。
// 外来内容一律走 textContent（h 的 text）渲染，绝不拼 HTML。

/** 最小弹窗骨架（confirmDialog 只有两键且放不下多行 JSON）：Esc / 点遮罩返回 cancelValue。 */
function personaModal({ title, wide = false, content = [], actions = [], cancelValue = null, focusIndex = 0, focusEl = null, submitIndex = -1 }) {
  return new Promise((resolve) => {
    const dlg = h('dialog', { class: `modal${wide ? ' modal-wide' : ''}`, 'aria-label': title })
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      if (dlg.open) dlg.close()
      dlg.remove()
      resolve(value)
    }
    const btns = actions.map((a) => h('button', {
      class: a.className || 'btn', type: 'button', text: a.text,
      onclick: () => (a.onClick ? a.onClick(finish, btns) : finish(a.value)),
    }))
    dlg.append(h('div', { class: 'modal-card' },
      h('h2', { class: 'modal-title', text: title }),
      ...content,
      h('div', { class: 'modal-actions' }, btns)))
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(cancelValue) })   // Esc
    dlg.addEventListener('click', (e) => { if (e.target === dlg) finish(cancelValue) })  // 点遮罩
    if (submitIndex >= 0) {
      dlg.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.target.tagName !== 'BUTTON') {
          e.preventDefault()
          btns[submitIndex].click()
        }
      })
    }
    document.body.append(dlg)
    dlg.showModal()
    const target = focusEl || btns[focusIndex]
    if (target) target.focus()
  })
}

async function exportPersona(npcId, dirty) {
  // 重新 GET 服务端上次保存的内容，不用表单或 textarea 里未保存的文本
  try {
    const res = await api(`/api/personas/${encodeURIComponent(npcId)}`)
    const data = res.persona
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      throw new Error('服务端返回的角色卡不是 JSON 对象')
    }
    // 手写的卡可能缺 id 或 id 写错：导出时强制对齐当前文件名（npcId），其余字段含未知字段原样保留
    const card = { ...data, id: npcId }
    const blob = new Blob([JSON.stringify(card, null, 2)], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = h('a', { href: url, download: `${npcId}.json` })
    document.body.append(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    if (dirty) toast('导出的是上次保存的版本（页面有未保存修改）', 'info')
    else toast(`已导出 ${npcId}.json`)
  } catch (e) {
    toast(`导出失败：${e.message}`, 'error')
  }
}

function previewImportDialog(card) {
  return personaModal({
    title: '预览导入的角色卡',
    wide: true,
    cancelValue: false,
    focusIndex: 0,
    content: [
      h('p', {
        class: 'modal-msg',
        text: '下面是将要写入的完整 JSON（含未知字段，不含记忆卡、头像或聊天记录）。注意：别人的卡内容会进入系统提示词，请确认可信后再继续。',
      }),
      h('pre', { class: 'import-json-preview', text: JSON.stringify(card, null, 2) }),
    ],
    actions: [
      { text: '取消', value: false },
      { text: '继续导入', className: 'btn primary', value: true },
    ],
  })
}

function chooseImportConflict(id) {
  return personaModal({
    title: `角色卡「${id}」已存在`,
    cancelValue: 'cancel',
    focusIndex: 2,   // 「改名」为默认项：主按钮 + 初始焦点
    content: [
      h('p', {
        class: 'modal-msg',
        text: '默认「改名」导入为新卡；「覆盖」会整份替换现有角色卡文件（记忆卡与聊天记录不动）；「取消」不写入任何内容。',
      }),
    ],
    actions: [
      { text: '取消', value: 'cancel' },
      { text: '覆盖', className: 'btn', value: 'overwrite' },
      { text: '改名', className: 'btn primary', value: 'rename' },
    ],
  })
}

/** 建议改名 id：默认 {id}-2，被占用就递增后缀；总长不超过 64（超长截断原 id 前缀）。 */
async function suggestImportId(baseId) {
  for (let n = 2; n < 100000; n++) {
    const suffix = `-${n}`
    const candidate = [...baseId].slice(0, 64 - suffix.length).join('') + suffix
    try {
      await api(`/api/personas/${encodeURIComponent(candidate)}`)
      continue                                // 已被占用：试下一个序号
    } catch (e) {
      if (e.status === 404) return candidate  // 空闲可用
      throw e
    }
  }
  throw new Error('找不到可用的改名 id')
}

/** 改名输入弹窗：默认填入空闲建议名；确认时校验 npcIdProblem + GET 查重（错误显示在弹窗内，不被 modal 挡住）。 */
function promptImportRename(originalId, initialId) {
  const input = h('input', {
    class: 'input import-rename-input', type: 'text', value: initialId,
    maxlength: '64', 'aria-label': '新角色卡 id',
  })
  const err = h('p', { class: 'import-error', role: 'alert', text: '', hidden: true })
  const showErr = (msg) => { err.textContent = msg; err.hidden = !msg }
  let busy = false
  return personaModal({
    title: `为「${originalId}」改名导入`,
    cancelValue: null,
    focusEl: input,
    submitIndex: 1,
    content: [
      h('p', { class: 'modal-msg', text: '输入新 id：将保存为 personas/{新 id}.json，并同步改写卡内 id 字段。' }),
      input,
      err,
    ],
    actions: [
      { text: '取消', value: null },
      {
        text: '用这个 id 导入', className: 'btn primary',
        onClick: async (finish, btns) => {
          if (busy) return
          const value = input.value.trim()
          const problem = npcIdProblem(value)
          if (problem) { showErr(problem); input.focus(); return }
          busy = true
          btns[1].disabled = true
          try {
            await api(`/api/personas/${encodeURIComponent(value)}`)
            showErr(`「${value}」已被占用，请换一个 id`)
          } catch (e) {
            if (e.status === 404) { finish(value); return }
            showErr(`查重失败，未写入：${e.message}`)
          } finally {
            busy = false
            btns[1].disabled = false
          }
        },
      },
    ],
  })
}

async function importPersonaFile(file) {
  // 导入前沿用现有未保存守卫：用户取消则不进入任何导入步骤，原卡编辑内容不动
  if (!(await confirmLeaveGuard())) return

  let parsed
  try {
    parsed = JSON.parse(await file.text())
  } catch (e) {
    toast(`导入失败：JSON 解析错误（${e.message}）`, 'error')
    return
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    toast('导入失败：角色卡顶层必须是 JSON 对象（不能是数组/null/标量）', 'error')
    return
  }
  if (typeof parsed.id !== 'string') {
    toast('导入失败：角色卡缺少字符串类型的 id（不会自动猜 id）', 'error')
    return
  }
  const idErr = npcIdProblem(parsed.id)
  if (idErr) {
    toast(`导入失败：${idErr}`, 'error')
    return
  }

  if (!(await previewImportDialog(parsed))) return

  let targetId = parsed.id
  try {
    const choice = await checkImportConflict(targetId)
    if (choice === 'cancel') return
    if (choice === 'rename') {
      const suggested = await suggestImportId(parsed.id)
      const newId = await promptImportRename(parsed.id, suggested)
      if (!newId) return
      targetId = newId
    }

    // 404（直接保存）、改名、覆盖三条路径汇合：卡内 id 与目标路径 id 保持一致
    const card = { ...parsed, id: targetId }
    await api(`/api/personas/${encodeURIComponent(targetId)}`, { method: 'PUT', body: card })
  } catch (e) {
    toast(`导入中止：${e.message}`, 'error')
    return
  }

  store.npcId = targetId
  store.flash = { text: `已导入角色卡 ${targetId}`, kind: 'ok' }
  setLeaveGuard(null)      // 导入已成功：重渲染整页刷新下拉并直接打开这张卡
  await route()
}

/** 查重名：404 → 'save'；已存在 → 让用户选改名/覆盖/取消；其它 GET 错误抛出让上层中止（不写入）。 */
async function checkImportConflict(id) {
  try {
    await api(`/api/personas/${encodeURIComponent(id)}`)
  } catch (e) {
    if (e.status === 404) return 'save'
    throw e
  }
  return chooseImportConflict(id)
}

async function renderPersonas(view) {
  view.replaceChildren(pageHead('角色卡', '创建和修改角色的人设',
    'personas/{id}.json，一张卡一个角色；改完保存即生效（示例：personas/_模板.json）'))
  const box = h('div', { class: 'page-body' }, stateBlock('', '加载中…'))
  const newId = h('input', { class: 'input narrow', placeholder: '新角色 id，如 cang' })
  // 隐藏 file input 选完立刻清空 value：保证同一个 .json 文件连续选两次也会触发 change
  const importInput = h('input', {
    type: 'file', accept: '.json,application/json', hidden: true,
    'aria-label': '选择角色卡 JSON 文件',
    onchange: async () => {
      const file = importInput.files && importInput.files[0]
      try {
        if (file) await importPersonaFile(file)
      } catch (e) {
        toast(`导入失败：${e.message}`, 'error')
      } finally {
        importInput.value = ''
      }
    },
  })

  view.append(
    h('div', { class: 'page-toolbar' },
      h('span', { class: 'spacer' }), newId,
      h('button', {
        class: 'btn', icon: 'plus', text: '新建',
        onclick: async () => {
          const id = newId.value.trim()
          const problem = npcIdProblem(id)
          if (problem) { toast(problem, 'error'); return }
          if (!(await confirmLeaveGuard())) return
          if (store.personas.some((p) => p.id === id)) {
            // 已存在：打开现有卡，绝不拿空模板覆盖它
            newId.value = ''
            store.npcId = id
            setLeaveGuard(null)
            await route()
            toast(`「${id}」已存在，已打开现有角色卡（没有覆盖）`, 'warn')
            return
          }
          store.npcId = id
          setLeaveGuard(null)
          await route()
        },
      }),
      h('button', {
        class: 'btn', type: 'button', icon: 'upload', text: '导入',
        title: '从 .json 文件导入角色卡（预览确认后再写入，重名可改名或覆盖）',
        onclick: () => importInput.click(),
      }),
      importInput),
    box)
  await openPersona(box, store.npcId)
}

/** 深比较用的规范 JSON（键排序），用于「未保存」判断与忽略键顺序。 */
function canonValue(v) {
  if (Array.isArray(v)) return v.map(canonValue)
  if (v && typeof v === 'object') {
    const out = {}
    for (const k of Object.keys(v).sort()) out[k] = canonValue(v[k])
    return out
  }
  return v
}
const canonJson = (v) => JSON.stringify(canonValue(v))

/** 关键词兜底（rules.replies）编辑器：按行编辑 关键词 → 回复。 */
function personaRepliesEditor() {
  const rows = []
  const list = h('div', { class: 'edit-rows' })
  const add = (key = '', val = '') => {
    const kEl = h('input', { class: 'input', placeholder: '关键词', 'aria-label': '关键词', value: key })
    const vEl = h('input', { class: 'input', placeholder: '回复的话', 'aria-label': '兜底回复', value: val })
    const entry = { kEl, vEl }
    const row = h('div', { class: 'fld-row edit-row' }, kEl, vEl,
      h('button', {
        class: 'btn danger tiny', type: 'button', icon: 'trash', text: '删除',
        'aria-label': '删除这条关键词回复',
        onclick: () => {
          const at = rows.indexOf(entry)
          if (at >= 0) rows.splice(at, 1)
          row.remove()
        },
      }))
    rows.push(entry)
    list.append(row)
  }
  const root = h('div', { class: 'edit-list' }, list,
    h('button', { class: 'btn tiny', type: 'button', icon: 'plus', text: '添加关键词回复', onclick: () => add() }))
  const set = (entries) => {
    rows.length = 0
    list.replaceChildren()
    for (const [k, v] of entries || []) add(String(k), typeof v === 'string' ? v : String(v ?? ''))
  }
  const read = () => {
    const out = {}
    for (const { kEl, vEl } of rows) {
      const k = kEl.value.trim()
      if (k) out[k] = vEl.value
    }
    return out
  }
  return { root, read, set }
}

/** 同义词族（entity_synonyms）编辑器：标准词 + 逗号分隔的多个叫法。 */
function personaSynonymsEditor() {
  const rows = []
  const list = h('div', { class: 'edit-rows' })
  const add = (term = '', val = '') => {
    const isOrigString = typeof val === 'string'
    const kEl = h('input', { class: 'input', placeholder: '标准词，如 玫瑰', 'aria-label': '标准词', value: term })
    const vEl = h('input', {
      class: 'input', placeholder: '同义词，逗号分隔，如 玫瑰，花儿，花',
      'aria-label': '同义词列表', value: isOrigString ? val : (Array.isArray(val) ? val.join('，') : ''),
    })
    const entry = { kEl, vEl, origString: isOrigString ? val : null }
    const row = h('div', { class: 'fld-row edit-row' }, kEl, vEl,
      h('button', {
        class: 'btn danger tiny', type: 'button', icon: 'trash', text: '删除',
        'aria-label': '删除这组同义词',
        onclick: () => {
          const at = rows.indexOf(entry)
          if (at >= 0) rows.splice(at, 1)
          row.remove()
        },
      }))
    rows.push(entry)
    list.append(row)
  }
  const root = h('div', { class: 'edit-list' }, list,
    h('button', { class: 'btn tiny', type: 'button', icon: 'plus', text: '添加同义词组', onclick: () => add() }))
  const set = (entries) => {
    rows.length = 0
    list.replaceChildren()
    for (const [term, val] of entries || []) add(String(term), val)
  }
  const read = () => {
    const out = {}
    for (const { kEl, vEl, origString } of rows) {
      const term = kEl.value.trim()
      if (!term) continue
      const parts = vEl.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean)
      out[term] = (origString !== null && parts.length === 1 && parts[0] === origString)
        ? origString : parts
    }
    return out
  }
  return { root, read, set }
}

/** 判断卡片当前走哪条人设路线：profile 有内容优先；否则看结构化字段；都空则默认自由人设。 */
function detectPersonaPath(p) {
  const prof = Array.isArray(p.profile) ? p.profile.join('\n') : String(p.profile || '')
  if (prof.trim()) return 'profile'
  const hasStruct = STRUCTURED_KEYS.some((k) => {
    const v = p[k]
    return Array.isArray(v) ? v.some((x) => String(x || '').trim()) : String(v || '').trim()
  })
  return hasStruct ? 'structured' : 'profile'
}

async function openPersona(box, npcId, tpl) {
  setLeaveGuard(null)
  if (!npcId) { box.replaceChildren(banner('先建一张角色卡', 'error')); return }
  // 总是先问服务端：即使点了「新建」也要确认这张卡真的不存在，
  // 否则列表缓存过期时会拿空模板覆盖真卡。
  let persona = null
  let existed = false
  try {
    persona = (await api(`/api/personas/${encodeURIComponent(npcId)}`)).persona
    existed = true
  } catch (e) {
    // 只有 404（真没这张卡）才当「新建」进编辑器；其余失败（网络/500/坏响应）
    // 一律不进编辑器 —— 否则点保存会把真卡覆盖成空模板
    if (e.status !== 404) {
      box.replaceChildren(banner(`角色卡加载失败：${e.message}（已禁用保存，避免覆盖真卡）`, 'error'))
      return
    }
  }
  if (!persona) persona = tpl || { ...NEW_PERSONA_TPL, id: npcId }
  const initialPersona = JSON.parse(JSON.stringify(persona))
  const initialText = JSON.stringify(persona, null, 2)
  const existedNotice = tpl && existed
    ? h('p', { class: 'hint', text: `「${npcId}」已存在，已打开现有角色卡（新建未覆盖）` })
    : null

  let mode = 'form'
  let personaPath = 'profile'
  let basePersona = {}
  let presentKeys = new Set()

  // ── 表单控件 ──
  const idInput = h('input', {
    class: 'input narrow', value: persona.id ?? npcId, readonly: true,
    title: 'id 与文件名一致，新建时在上方输入',
  })
  const nameInput = h('input', { class: 'input', placeholder: '游戏里怎么称呼它，如 贝拉' })
  const gameInput = h('input', { class: 'input', placeholder: '如 模拟人生4 / 上古卷轴5天际（只用于关系网分组）' })

  const profileInput = h('textarea', {
    class: 'input', rows: '8',
    placeholder: '一段自由文本，原样进系统提示词。想怎么写就怎么写。',
  })
  const identityInput = h('input', { class: 'input', placeholder: '它是谁、干什么的、处在什么处境' })
  const personalityInput = h('textarea', { class: 'input', rows: '2', placeholder: '脾气秉性、在意什么、怕什么' })
  const speechInput = h('input', { class: 'input', placeholder: '长短句、口癖、语气' })
  const voiceSamplesInput = h('textarea', { class: 'input', rows: '3', placeholder: '每行一句它真会说的话' })
  const taboosInput = h('textarea', { class: 'input', rows: '3', placeholder: '每行一条它绝不做 / 绝不说的事' })

  const profileGroup = h('div', { class: 'persona-group' },
    h('label', { class: 'fld' }, h('span', { text: '自由人设（profile）' }), profileInput))
  const structGroup = h('div', { class: 'persona-group' },
    h('div', { class: 'fld-row' },
      h('label', { class: 'fld grow' }, h('span', { text: '身份（identity）' }), identityInput),
      h('label', { class: 'fld grow' }, h('span', { text: '说话风格（speech_style）' }), speechInput)),
    h('label', { class: 'fld' }, h('span', { text: '性格（personality）' }), personalityInput),
    h('div', { class: 'fld-row' },
      h('label', { class: 'fld grow' }, h('span', { text: '语气锚点（voice_samples，每行一句）' }), voiceSamplesInput),
      h('label', { class: 'fld grow' }, h('span', { text: '忌讳（taboos，每行一条）' }), taboosInput)))

  const profileBtn = h('button', {
    class: 'seg-item', type: 'button', role: 'tab', 'aria-selected': 'false', text: '自由人设',
    onclick: () => { personaPath = 'profile'; updatePathUI() },
  })
  const structBtn = h('button', {
    class: 'seg-item', type: 'button', role: 'tab', 'aria-selected': 'false', text: '结构化人设',
    onclick: () => { personaPath = 'structured'; updatePathUI() },
  })
  const pathNote = h('p', { class: 'hint' })
  const updatePathUI = () => {
    profileGroup.hidden = personaPath !== 'profile'
    structGroup.hidden = personaPath !== 'structured'
    profileBtn.className = 'seg-item' + (personaPath === 'profile' ? ' on' : '')
    structBtn.className = 'seg-item' + (personaPath === 'structured' ? ' on' : '')
    profileBtn.setAttribute('aria-selected', String(personaPath === 'profile'))
    structBtn.setAttribute('aria-selected', String(personaPath === 'structured'))
    pathNote.textContent = personaPath === 'profile'
      ? '保存时只写入 profile；结构化人设字段会被忽略。'
      : '保存时只写入结构化人设字段；profile 会被忽略。'
  }

  // ── 高级字段 ──
  const repliesEd = personaRepliesEditor()
  const fallbackInput = h('input', { class: 'input', placeholder: '没命中关键词时说的话' })
  const voiceInput = h('input', { class: 'input narrow', placeholder: '如 zh-CN-XiaoxiaoNeural' })
  const synEd = personaSynonymsEditor()
  const relEd = relationsEditor([])

  const advanced = h('details', { class: 'persona-advanced' },
    h('summary', { text: '高级：rules / 音色 / 同义词 / 关系' }),
    h('div', { class: 'persona-advanced-body' },
      h('div', { class: 'fld' }, h('span', { text: '关键词兜底（rules.replies）' }), repliesEd.root),
      h('label', { class: 'fld' }, h('span', { text: '万能兜底（rules.fallback）' }), fallbackInput),
      h('label', { class: 'fld' }, h('span', { text: '音色（voice，需要 edge-tts）' }), voiceInput),
      h('div', { class: 'fld' }, h('span', { text: '同义词族（entity_synonyms）' }), synEd.root),
      h('div', { class: 'fld' }, h('span', { text: '关系（relations，仅用于关系网）' }), relEd.root)))

  const formPane = h('div', { class: 'persona-form' },
    h('div', { class: 'fld-row' },
      h('label', { class: 'fld' }, h('span', { text: 'id（必填）' }), idInput),
      h('label', { class: 'fld grow' }, h('span', { text: '显示名（name）' }), nameInput),
      h('label', { class: 'fld grow' }, h('span', { text: '游戏（game）' }), gameInput)),
    h('div', { class: 'persona-modes' },
      h('div', { class: 'seg', role: 'tablist', 'aria-label': '人设写法' }, profileBtn, structBtn),
      pathNote),
    profileGroup, structGroup, advanced)

  // ── 原文编辑 ──
  const area = h('textarea', {
    class: 'input json-area', rows: '22', value: initialText,
    spellcheck: 'false', 'aria-label': `personas/${npcId}.json 内容`,
  })
  const rawPane = h('div', { class: 'raw-pane', hidden: true }, area)

  // ── 表单 ↔ 对象 ──
  const arrText = (v) => (Array.isArray(v) ? v.join('\n') : String(v ?? ''))
  const linesOf = (text) => text.split('\n').map((s) => s.trim()).filter(Boolean)

  const syncFormFromPersona = (p) => {
    basePersona = JSON.parse(JSON.stringify(p))
    presentKeys = new Set(Object.keys(p))
    idInput.value = p.id ?? npcId
    nameInput.value = p.name ?? ''
    gameInput.value = p.game ?? ''
    profileInput.value = arrText(p.profile)
    identityInput.value = p.identity ?? ''
    personalityInput.value = p.personality ?? ''
    speechInput.value = p.speech_style ?? ''
    voiceSamplesInput.value = arrText(p.voice_samples)
    taboosInput.value = arrText(p.taboos)
    const replies = (p.rules && typeof p.rules.replies === 'object' && p.rules.replies) ? p.rules.replies : {}
    repliesEd.set(Object.entries(replies))
    fallbackInput.value = (p.rules && p.rules.fallback) ?? ''
    voiceInput.value = p.voice ?? ''
    const syn = (p.entity_synonyms && typeof p.entity_synonyms === 'object' && !Array.isArray(p.entity_synonyms))
      ? p.entity_synonyms : {}
    synEd.set(Object.entries(syn))
    relEd.set(Array.isArray(p.relations) ? p.relations : [])
    personaPath = detectPersonaPath(p)
    updatePathUI()
  }

  const readForm = () => {
    const out = JSON.parse(JSON.stringify(basePersona))
    const assignStr = (key, val) => {
      if (val === '' && !presentKeys.has(key)) delete out[key]
      else out[key] = val
    }
    out.id = idInput.value.trim() || npcId
    assignStr('name', nameInput.value.trim())
    assignStr('game', gameInput.value.trim())
    let prof = profileInput.value
    if (Array.isArray(basePersona.profile) && basePersona.profile.join('\n') === prof) {
      prof = basePersona.profile
    }
    assignStr('profile', prof)
    assignStr('identity', identityInput.value)
    assignStr('personality', personalityInput.value)
    assignStr('speech_style', speechInput.value)
    const vs = linesOf(voiceSamplesInput.value)
    if (!vs.length && !presentKeys.has('voice_samples')) delete out.voice_samples
    else out.voice_samples = vs
    const tb = linesOf(taboosInput.value)
    if (!tb.length && !presentKeys.has('taboos')) delete out.taboos
    else out.taboos = tb
    const baseRules = (basePersona.rules && typeof basePersona.rules === 'object' && !Array.isArray(basePersona.rules))
      ? basePersona.rules : {}
    const replies = repliesEd.read()
    const rulesOut = { ...baseRules }
    if (Object.keys(replies).length || Object.prototype.hasOwnProperty.call(baseRules, 'replies')) {
      rulesOut.replies = replies
    }
    if (fallbackInput.value !== '' || Object.prototype.hasOwnProperty.call(baseRules, 'fallback')) {
      rulesOut.fallback = fallbackInput.value
    }
    if (Object.keys(rulesOut).length || presentKeys.has('rules')) out.rules = rulesOut
    else delete out.rules
    const syn = synEd.read()
    if (!Object.keys(syn).length && !presentKeys.has('entity_synonyms')) delete out.entity_synonyms
    else out.entity_synonyms = syn
    assignStr('voice', voiceInput.value.trim())
    const rels = relEd.read()
    if (!rels.length && !presentKeys.has('relations')) delete out.relations
    else out.relations = rels
    return out
  }

  /** 按人设路线删掉另一组键：profile 路线只留 profile，结构化路线只留五项。 */
  const pruneInactive = (p, path) => {
    const out = { ...p }
    if (path === 'profile') for (const k of STRUCTURED_KEYS) delete out[k]
    else delete out.profile
    return out
  }

  const currentPersona = () => {
    if (mode === 'raw') {
      try { return JSON.parse(area.value) } catch (_) { return null }
    }
    return readForm()
  }
  const isDirty = () => {
    const cur = currentPersona()
    if (!cur) return true
    return canonJson(cur) !== canonJson(initialPersona)
  }
  const dirtyBadge = h('span', { class: 'dirty-badge', text: '未保存', hidden: true })
  const syncDirty = () => { dirtyBadge.hidden = !isDirty() }

  // 未保存提醒：切角色 / 新建 / 刷新 / 切页 / 关标签页都由这一份守卫驱动
  setLeaveGuard({
    dirty: isDirty,
    confirm: () => confirmDialog({
      title: '放弃未保存的修改？',
      message: '当前角色卡有还没保存的修改，继续会丢失这些改动。',
      confirmText: '放弃修改',
      cancelText: '继续编辑',
      danger: true,
    }),
  })

  const save = async () => {
    let parsed
    if (mode === 'raw') {
      try { parsed = JSON.parse(area.value) }
      catch (err) { toast(`JSON 语法错误：${err.message}`, 'error'); return }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        toast('角色卡顶层必须是 JSON 对象', 'error')
        return
      }
    } else {
      parsed = pruneInactive(readForm(), personaPath)
    }
    if (String(parsed.id ?? '') !== npcId) {
      toast(`角色卡 id 必须与文件名一致：${npcId}`, 'error')
      return
    }
    try {
      const r = await api(`/api/personas/${npcId}`, { method: 'PUT', body: parsed })
      store.npcId = r.npc_id || npcId
      store.flash = { text: `已保存 ${store.npcId}`, kind: 'ok' }
      setLeaveGuard(null)    // 保存成功后的重渲染不弹「放弃修改」
      await route()          // 重渲染整页：刷新「打开」下拉并显示保存结果
    } catch (e) { toast(e.message, 'error') }
  }

  // 只删当前打开的这张卡（尚未保存过的新卡不显示入口）
  const remove = async () => {
    const ok = await confirmDialog({
      title: `删掉角色卡「${npcId}」？`,
      message: [keptNote(), `只会删掉 personas/${npcId}.json，此操作不可撤销。`],
      confirmText: '删除角色卡',
      danger: true,
    })
    if (!ok) return
    try {
      const res = await api(`/api/personas/${encodeURIComponent(npcId)}`, { method: 'DELETE' })
      const kept = res.kept || {}
      store.flash = {
        text: `已删除角色卡 ${npcId}，${kept.note || keptNote()}（保留了 `
              + `${kept.memory_entries ?? '?'} 条记忆、${kept.chat_messages ?? '?'} 条聊天记录）`,
        kind: 'ok',
      }
      if (store.npcId === npcId) store.npcId = null
    } catch (e) {
      store.flash = { text: `删除失败：${e.message}`, kind: 'error' }
    }
    setLeaveGuard(null)
    await route()
  }

  const format = () => {
    let parsed
    try { parsed = JSON.parse(area.value) }
    catch (err) { toast(`JSON 语法错误：${err.message}`, 'error'); return }
    area.value = JSON.stringify(parsed, null, 2)
    syncDirty()
    meta.update(parsed)
  }

  // 只读元数据面板：跟着当前内容刷新（解析失败时保留上一次的展示），
  // 不影响表单和 textarea 的编辑与保存。
  const meta = personaMetaPanel()
  meta.update(persona)
  const syncMeta = () => {
    const cur = currentPersona()
    if (cur) meta.update(cur)
  }

  formPane.addEventListener('input', () => { syncDirty(); syncMeta() })
  area.addEventListener('input', () => {
    syncDirty()
    try { meta.update(JSON.parse(area.value)) } catch (err) { /* 输入中途的语法错误不刷新面板 */ }
  })
  const onSaveKey = (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.key.toLowerCase() === 's') {
      ev.preventDefault()      // 压掉浏览器自带的「保存网页」
      save()
    }
  }
  area.addEventListener('keydown', onSaveKey)
  formPane.addEventListener('keydown', onSaveKey)

  // ── 两档切换：表单（默认） / 查看编辑原文（双向同步）──
  const formBtn = h('button', {
    class: 'seg-item on', type: 'button', role: 'tab', 'aria-selected': 'true', text: '表单',
    onclick: () => setMode('form'),
  })
  const rawBtn = h('button', {
    class: 'seg-item', type: 'button', role: 'tab', 'aria-selected': 'false', text: '查看 / 编辑原文',
    onclick: () => setMode('raw'),
  })
  const formatBtn = h('button', {
    class: 'btn', type: 'button', icon: 'format', text: '格式化', hidden: true,
    title: '把 JSON 按 2 空格缩进重新排版（语法有错会提示）',
    onclick: format,
  })

  const setMode = (next) => {
    if (next === mode) return
    if (next === 'raw') {
      area.value = JSON.stringify(readForm(), null, 2)
    } else {
      let parsed
      try { parsed = JSON.parse(area.value) }
      catch (err) { toast(`JSON 语法错误：${err.message}`, 'error'); return }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        toast('角色卡顶层必须是 JSON 对象', 'error')
        return
      }
      syncFormFromPersona(parsed)
    }
    mode = next
    formPane.hidden = mode !== 'form'
    rawPane.hidden = mode !== 'raw'
    formBtn.className = 'seg-item' + (mode === 'form' ? ' on' : '')
    rawBtn.className = 'seg-item' + (mode === 'raw' ? ' on' : '')
    formBtn.setAttribute('aria-selected', String(mode === 'form'))
    rawBtn.setAttribute('aria-selected', String(mode === 'raw'))
    formatBtn.hidden = mode !== 'raw'
    syncDirty()
    syncMeta()
  }

  syncFormFromPersona(persona)
  syncDirty()

  box.replaceChildren(h('div', { class: 'card editor' },
    existedNotice,
    h('div', { class: 'fld-row editor-bar' },
      h('span', { class: 'hint', text: `personas/${npcId}.json` }),
      dirtyBadge,
      ...(existed ? [h('button', {
        class: 'btn danger tiny', type: 'button', icon: 'trash', text: '删除这张卡',
        onclick: remove,
      })] : []),
      h('span', { class: 'spacer' }),
      // 导出只在已保存的卡上显示（未保存的新卡还没有可导出的已存版本）
      ...(existed ? [h('button', {
        class: 'btn', type: 'button', icon: 'download', text: '导出',
        title: '把服务端上次保存的角色卡导出为 {id}.json（UTF-8、2 空格缩进，保留未知字段）',
        onclick: () => exportPersona(npcId, isDirty()),
      })] : []),
      formatBtn,
      h('button', {
        class: 'btn primary', type: 'button', icon: 'check', text: '保存',
        title: '保存（Ctrl+S）',
        onclick: save,
      })),
    h('div', { class: 'persona-tabs' },
      h('div', { class: 'seg', role: 'tablist', 'aria-label': '编辑方式' }, formBtn, rawBtn),
      h('span', { class: 'hint', text: '除 id 外均可选；Ctrl+S 保存。' })),
    formPane,
    rawPane,
    meta.root,
    fieldHelp()))
}
