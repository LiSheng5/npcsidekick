/* 失控NPC Console · 页面：角色卡。 */
'use strict'
// ── 页面：角色卡 ──────────────────────────────────────────

// 新建卡的骨架：除 id 外全是可选的。想怎么写就怎么写，用不上的键直接删掉。
const NEW_PERSONA_TPL = {
  id: '', name: '', profile: '', voice: '', relations: [],
  rules: { replies: {}, fallback: '嗯。' },
  entity_synonyms: {},
}

// 与后端 core/paths.py 的 NPC_ID_RE 同口径（Python 的 \w 含中文，JS 用 Unicode 属性转义）。
// `_` 开头是模板/说明文件的保留前缀，不能当 NPC id。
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
    h('summary', { text: '这些字段怎么填？（点开看中文说明）' }),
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

// 角色卡可选元字段（只读展示用；写仍走上面的 JSON 编辑器，本面板不参与校验与保存）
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
          + ' —— 本面板只读，写在上面的 JSON 里。',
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
  // 重新 GET 服务端上次保存的内容，不用 textarea 里未保存的文本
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
        text: '下面是将要写入的完整 JSON（含未知字段，不含记忆/头像/聊天记录）。注意：别人的卡内容会进入系统提示词，请确认可信后再继续。',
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
        text: '默认「改名」导入为新卡；「覆盖」会整份替换现有角色卡文件（记忆与聊天记录不动）；「取消」不写入任何内容。',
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
  const err = h('p', { class: 'import-error', role: 'alert', text: '' })
  err.style.display = 'none'
  const showErr = (msg) => { err.textContent = msg; err.style.display = msg ? '' : 'none' }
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
  view.replaceChildren(pageHead('角色卡', '创建和修改 NPC 的人设',
    'personas/{id}.json —— 一张卡一个 NPC；改完保存即生效（示例：personas/_模板.json）'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  const newId = h('input', { class: 'input narrow', placeholder: '新 NPC id，如 cang' })
  // 隐藏 file input 选完立刻清空 value：保证同一个 .json 文件连续选两次也会触发 change
  const importInput = h('input', {
    type: 'file', accept: '.json,application/json', style: 'display:none',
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

  // 「打开」下拉：切换前先确认是否有未保存修改；取消时把下拉与 store.npcId 都恢复原值
  // （npcSelect 在回调前就已改了 store.npcId）
  let lastPick = ''
  let lastNpcId = store.npcId
  const openSel = npcSelect(async (id) => {
    if (!(await confirmLeaveGuard())) {
      if (openSel.tagName === 'SELECT') openSel.value = lastPick
      store.npcId = lastNpcId
      return
    }
    lastPick = id
    lastNpcId = store.npcId
    await openPersona(box, id)
  }, store.npcId)
  if (openSel.tagName === 'SELECT') lastPick = openSel.value

  view.append(
    h('div', { class: 'filter-row' },
      h('label', { class: 'hint', for: 'npc-pick', text: '打开：' }), openSel,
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
            lastPick = id
            lastNpcId = id
            if (openSel.tagName === 'SELECT') openSel.value = id
            await openPersona(box, id)
            toast(`「${id}」已存在，已打开现有角色卡（没有覆盖）`, 'warn')
            return
          }
          await openPersona(box, id, { ...NEW_PERSONA_TPL, id })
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
  const existedNotice = tpl && existed
    ? h('p', { class: 'hint', text: `「${npcId}」已存在，已打开现有角色卡（新建未覆盖）` })
    : null
  const initialText = JSON.stringify(persona, null, 2)
  const area = h('textarea', {
    class: 'input json-area', rows: '22', value: initialText,
    spellcheck: 'false', 'aria-label': `personas/${npcId}.json 内容`,
  })
  const dirtyBadge = h('span', { class: 'dirty-badge', text: '未保存', style: 'display:none' })
  const isDirty = () => area.value !== initialText
  const syncDirty = () => { dirtyBadge.style.display = isDirty() ? '' : 'none' }

  // 未保存提醒：切 NPC / 新建 / 刷新 / 切页 / 关标签页都由这一份守卫驱动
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
    try { parsed = JSON.parse(area.value) }
    catch (err) { toast(`JSON 语法错误：${err.message}`, 'error'); return }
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
        text: `已删除角色卡 ${npcId} —— ${kept.note || keptNote()}（保留了 `
              + `${kept.memory_entries ?? '?'} 条记忆、${kept.chat_messages ?? '?'} 条聊天）`,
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

  // 只读元数据面板：跟着当前 JSON 文本刷新（解析失败时保留上一次的展示），
  // 不影响 textarea 的编辑与保存。
  const meta = personaMetaPanel()
  meta.update(persona)
  area.addEventListener('input', () => {
    syncDirty()
    try { meta.update(JSON.parse(area.value)) } catch (err) { /* 输入中途的语法错误不刷新面板 */ }
  })
  area.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && ev.key.toLowerCase() === 's') {
      ev.preventDefault()      // 压掉浏览器自带的「保存网页」
      save()
    }
  })

  box.replaceChildren(h('div', { class: 'editor-json' },
    existedNotice,
    h('div', { class: 'fld-row editor-bar' },
      h('span', { class: 'hint', text: `personas/${npcId}.json` }),
      dirtyBadge,
      ...(existed ? [h('button', {
        class: 'btn tiny danger', type: 'button', icon: 'trash', text: '删除这张卡',
        onclick: remove,
      })] : []),
      h('span', { class: 'spacer' }),
      // 导出只在已保存的卡上显示（未保存的新卡还没有可导出的已存版本）
      ...(existed ? [h('button', {
        class: 'btn', type: 'button', icon: 'download', text: '导出',
        title: '把服务端上次保存的角色卡导出为 {id}.json（UTF-8、2 空格缩进，保留未知字段）',
        onclick: () => exportPersona(npcId, isDirty()),
      })] : []),
      h('button', {
        class: 'btn', type: 'button', icon: 'format', text: '格式化',
        title: '把 JSON 按 2 空格缩进重新排版（语法有错会提示）',
        onclick: format,
      }),
      h('button', {
        class: 'btn primary', type: 'button', icon: 'check', text: '保存',
        title: '保存（Ctrl+S）',
        onclick: save,
      })),
    area,
    h('p', { class: 'hint', text: '除 id 外字段全是可选的：写个 profile 自由文本就能跑，用不上的键直接删掉。Ctrl+S 可直接保存；完整示例在 personas/_模板.json（复制 → 改名成你的 id → 改成你的内容）。' }),
    meta.root,
    fieldHelp()))
}
