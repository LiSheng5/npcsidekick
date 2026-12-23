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
const PERSONA_META_KEYS = ['schema_version', 'author', 'license', 'rating', 'tags', 'requires']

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
        text: '这张卡没有元字段（可选：schema_version / author / license / rating / tags / requires）'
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

async function renderPersonas(view) {
  view.replaceChildren(pageHead('角色卡', '创建和修改 NPC 的人设',
    'personas/{id}.json —— 一张卡一个 NPC；改完保存即生效（示例：personas/_模板.json）'))
  const box = h('div', { class: 'mem-list' }, stateBlock('', '加载中…'))
  const newId = h('input', { class: 'input narrow', placeholder: '新 NPC id，如 cang' })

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
          if (problem) { bannerFlash(box, problem, 'error'); return }
          if (!(await confirmLeaveGuard())) return
          if (store.personas.some((p) => p.id === id)) {
            // 已存在：打开现有卡，绝不拿空模板覆盖它
            newId.value = ''
            store.npcId = id
            lastPick = id
            lastNpcId = id
            if (openSel.tagName === 'SELECT') openSel.value = id
            await openPersona(box, id)
            bannerFlash(box, `「${id}」已存在，已打开现有角色卡（没有覆盖）`, 'warn')
            return
          }
          await openPersona(box, id, { ...NEW_PERSONA_TPL, id })
        },
      })),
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
    catch (err) { bannerFlash(box, `JSON 语法错误：${err.message}`, 'error'); return }
    try {
      const r = await api(`/api/personas/${npcId}`, { method: 'PUT', body: parsed })
      store.npcId = r.npc_id || npcId
      store.flash = { text: `已保存 ${store.npcId}`, kind: 'ok' }
      setLeaveGuard(null)    // 保存成功后的重渲染不弹「放弃修改」
      await route()          // 重渲染整页：刷新「打开」下拉并显示保存结果
    } catch (e) { bannerFlash(box, e.message, 'error') }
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
    catch (err) { bannerFlash(box, `JSON 语法错误：${err.message}`, 'error'); return }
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
