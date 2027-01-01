/* 失控NPC Console · 关系网（persona 的 relations 字段驱动，零依赖 SVG）：布局 / 交互 / 渲染。 */
'use strict'
// ── 页面：关系网（persona 的 relations 字段驱动，零依赖 SVG）──

const NODE_R = 36

function svgEl(tag, attrs, ...kids) {
  const node = document.createElementNS(SVG_NS, tag)
  applyAttrs(node, attrs, true)
  for (const kid of kids) if (kid) node.append(kid)
  return node
}

/** 分层布局：从度数最高的节点做 BFS 分层，同层成行（一行最多 6 个，超了自动换行）。
 *  位置完全确定、不抖动；节点多了也不重叠，配合滚轮缩放/拖拽平移看。
 *  无关系数据的孤立节点会各自成为一层，不会挤在一起。 */
function layeredLayout(nodes, edges) {
  const adj = {}
  nodes.forEach((n) => { adj[n.id] = [] })
  for (const e of edges) {
    if (e.source !== e.target && adj[e.source] && adj[e.target]) {
      adj[e.source].push(e.target)
      adj[e.target].push(e.source)
    }
  }
  const depth = {}
  // 从度数最高的开始（并列时按 id 定序，保证每次刷新位置一样）
  const seeds = nodes.map((n) => n.id).sort((a, b) => adj[b].length - adj[a].length || a.localeCompare(b))
  for (const seed of seeds) {
    if (depth[seed] !== undefined) continue
    depth[seed] = 0
    const queue = [seed]
    for (let i = 0; i < queue.length; i++) {
      for (const nb of adj[queue[i]]) {
        if (depth[nb] === undefined) { depth[nb] = depth[queue[i]] + 1; queue.push(nb) }
      }
    }
  }

  const COL_W = 168
  const ROW_H = 140
  const PER_ROW = 6
  const layers = new Map()
  for (const n of nodes) {
    const d = depth[n.id] || 0
    if (!layers.has(d)) layers.set(d, [])
    layers.get(d).push(n.id)
  }

  const pos = {}
  let y = 0
  for (const d of [...layers.keys()].sort((a, b) => a - b)) {
    const ids = layers.get(d).sort()
    ids.forEach((id, i) => {
      const row = Math.floor(i / PER_ROW)
      const col = i % PER_ROW
      const inRow = Math.min(PER_ROW, ids.length - row * PER_ROW)
      pos[id] = { x: (col - (inRow - 1) / 2) * COL_W, y: y + row * ROW_H }
    })
    y += Math.ceil(ids.length / PER_ROW) * ROW_H + 46      // 层间距
  }
  return pos
}

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))

/** 按节点包围盒收紧视图 —— 否则图会缩在画布中间一小团，标签小到看不清。
 *  pad 要盖住节点半径 + 节点下方的名字。 */
function tightViewBox(nodes, pos, pad = 80) {
  const xs = nodes.map((n) => pos[n.id].x)
  const ys = nodes.map((n) => pos[n.id].y)
  const x = Math.min(...xs) - pad
  const y = Math.min(...ys) - pad
  return {
    x, y,
    w: Math.max(...xs) + pad - x,
    h: Math.max(...ys) + pad - y,
  }
}

// 当前选中的游戏分组键（null = 还没选过，取第一个分组）；切页/刷新后保留选择
let graphGame = null

async function renderGraph(view) {
  view.replaceChildren(pageHead('关系网', '按游戏查看角色之间的关系',
    '角色卡里的 game 字段决定它属于哪个游戏（没填的归入「未分组」）；relations 字段画关系，不跨游戏连线'))
  const box = h('div', { class: 'graph-slot' }, stateBlock('', '加载中…'))
  view.append(box)
  let data
  try {
    // 先拿全量只为游戏分组清单；选中哪个分组再单独取该组数据
    const all = await api('/api/relationships')
    const games = all.games || []
    if (!games.length) {
      box.replaceChildren(h('div', { class: 'state' },
        h('p', { text: '还没有角色卡，去「角色卡」页新建一张' })))
      return
    }
    if (graphGame === null || !games.some((g) => g.key === graphGame)) graphGame = games[0].key
    data = await api(`/api/relationships?game=${encodeURIComponent(graphGame)}`)
    data.games = games
  } catch (e) {
    box.replaceChildren(loadFail(e))
    return
  }
  if (!data.nodes.length) {
    box.replaceChildren(h('div', { class: 'state' },
      h('p', { text: '这个分组下还没有角色卡' })))
    return
  }
  drawGraph(box, data, (key) => { graphGame = key; renderGraph(view) })
}

// ── 关系图主体：drawGraph 的三个半边 ──────────────────────
// g = 一次关系图的可变状态袋（视图 / 节点位置 / 选中 / 聚焦 / 搜索词 / 指针拖拽），
// 交互绑定、内容渲染、检查器三个半边只依赖它 —— drawGraph 本体只做装配。

const GRAPH_MIN_SCALE = 0.3
const GRAPH_MAX_SCALE = 4
const ZOOM_STEP = 1.15            // 每次滚轮缩放系数
const DRAG_SLOP_PX = 4            // 小于这个位移算手抖，不算拖拽
const EDGE_LBL_CHAR_W = 6.6       // 关系标签估宽：半角字符（11px 字号，px）
const EDGE_LBL_CJK_W = 11         // 中文/全角按 11px 算 —— 用 label.length 会把中文标签算窄、溢出背景框
const EDGE_LBL_PAD = 12
const EDGE_LBL_CJK_RE = /[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]/

/** 关系标签估宽（px）：全角按 11px、半角按 6.6px，再加左右内边距。 */
function edgeLabelWidth(label) {
  let w = 0
  for (const ch of String(label)) w += EDGE_LBL_CJK_RE.test(ch) ? EDGE_LBL_CJK_W : EDGE_LBL_CHAR_W
  return Math.ceil(w) + EDGE_LBL_PAD
}

/** 搜索命中：名字 / id / 身份任一处包含搜索词（q 已小写）。 */
function graphHit(n, q) {
  return !q || `${n.name} ${n.id} ${n.identity || ''}`.toLowerCase().includes(q)
}

/** 聚焦时只留焦点节点和它的 1-hop 邻居。 */
function graphInFocus(id, focusId, edges) {
  if (!focusId) return true
  if (id === focusId) return true
  return edges.some((e) => (e.source === focusId && e.target === id)
    || (e.target === focusId && e.source === id))
}

function applyGraphView(g) {
  g.svg.setAttribute('viewBox', `${g.view.x} ${g.view.y} ${g.view.w} ${g.view.h}`)
}

/** 屏幕坐标 → 图坐标 + 归一化锚点 + 当前像素缩放比。
 *  必须还原 preserveAspectRatio=meet 留的黑边，否则缩放锚点会漂、拖动会跟手不准。 */
function graphAnchorAt(g, clientX, clientY) {
  const r = g.svg.getBoundingClientRect()
  const s = Math.min(r.width / g.view.w, r.height / g.view.h) || 1
  const nx = clamp((clientX - r.left - (r.width - g.view.w * s) / 2) / (g.view.w * s), 0, 1)
  const ny = clamp((clientY - r.top - (r.height - g.view.h * s) / 2) / (g.view.h * s), 0, 1)
  return { gx: g.view.x + nx * g.view.w, gy: g.view.y + ny * g.view.h, nx, ny, s }
}

function graphZoomAt(g, clientX, clientY, factor) {
  const a = graphAnchorAt(g, clientX, clientY)
  const scale = clamp((g.base.w / g.view.w) * factor, GRAPH_MIN_SCALE, GRAPH_MAX_SCALE)
  const w = g.base.w / scale
  const h = g.base.h / scale
  g.view = { x: a.gx - a.nx * w, y: a.gy - a.ny * h, w, h }
  applyGraphView(g)
}

/** 几何：边的端点随节点坐标实时算，节点一拖线就跟着动。 */
function graphEdgeGeom(g, e) {
  const a = g.pos[e.source]
  const b = g.pos[e.target]
  if (!a || !b) return null
  const dx = b.x - a.x
  const dy = b.y - a.y
  const len = Math.hypot(dx, dy) || 1
  const ux = dx / len
  const uy = dy / len
  const x1 = a.x + ux * NODE_R
  const y1 = a.y + uy * NODE_R
  const x2 = b.x - ux * (NODE_R + 4)
  const y2 = b.y - uy * (NODE_R + 4)
  return { x1, y1, x2, y2, mx: (x1 + x2) / 2, my: (y1 + y2) / 2 }
}

function graphPlaceEdge(g, ref) {
  const geom = graphEdgeGeom(g, ref.e)
  if (!geom) return
  ref.line.setAttribute('x1', geom.x1)
  ref.line.setAttribute('y1', geom.y1)
  ref.line.setAttribute('x2', geom.x2)
  ref.line.setAttribute('y2', geom.y2)
  ref.rect.setAttribute('x', geom.mx - ref.tw / 2)
  ref.rect.setAttribute('y', geom.my - 10)
  ref.text.setAttribute('x', geom.mx)
  ref.text.setAttribute('y', geom.my + 4)
}

function graphPlaceNode(g, id) {
  const el = g.nodeEls.get(id)
  if (el && g.pos[id]) el.setAttribute('transform', `translate(${g.pos[id].x},${g.pos[id].y})`)
}

// ── 头像：读文件 → data URI → POST → 节点显示为图片 ─────────
// 上限取不到就跳过预检，交给服务端拒绝。

function pickAvatar(g, npcId) {
  const input = h('input', {
    type: 'file', accept: 'image/png,image/jpeg,image/webp,image/gif',
    style: 'display:none',
  })
  const cleanup = () => input.remove()
  input.addEventListener('change', () => {
    const file = input.files && input.files[0]
    cleanup()
    if (!file) return
    const cap = store.state && store.state.avatar_max_bytes
    if (cap && file.size > cap) {
      toast(`图片太大（${(file.size / 1048576).toFixed(1)} MB，上限 ${(cap / 1048576).toFixed(0)} MB）`, 'error')
      return
    }
    const reader = new FileReader()
    reader.onload = async () => {
      try {
        const r = await api(`/api/npcs/${encodeURIComponent(npcId)}/avatar`,
          { method: 'POST', body: { image: String(reader.result) } })
        if (g.byId[npcId]) g.byId[npcId].avatar = r.avatar
        renderGraphContent(g)
        toast(`已设置「${(g.byId[npcId] || {}).name || npcId}」的头像`, 'ok')
      } catch (e) { toast(e.message, 'error') }
    }
    reader.onerror = () => toast('读取图片失败', 'error')
    reader.readAsDataURL(file)
  })
  input.addEventListener('cancel', cleanup)      // 用户取消时 change 不触发
  document.body.append(input)
  input.click()
}

async function removeAvatar(g, npcId) {
  try {
    await api(`/api/npcs/${encodeURIComponent(npcId)}/avatar`, { method: 'DELETE' })
    if (g.byId[npcId]) g.byId[npcId].avatar = null
    renderGraphContent(g)
    toast('已移除头像', 'ok')
  } catch (e) { toast(e.message, 'error') }
}

/** 指针：空白处 = 平移画布；节点上 = 拖节点；双击空白 = 取消聚焦。 */
function bindGraphInteractions(g) {
  const svg = g.svg

  svg.addEventListener('wheel', (ev) => {
    ev.preventDefault()
    graphZoomAt(g, ev.clientX, ev.clientY, ev.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP)
  }, { passive: false })

  svg.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return
    g.suppressClick = false
    const nodeG = ev.target.closest && ev.target.closest('g.node')
    g.drag = nodeG
      ? { kind: 'node', id: nodeG.dataset.id, x: ev.clientX, y: ev.clientY,
          origin: { ...g.pos[nodeG.dataset.id] }, moved: false }
      : { kind: 'pan', x: ev.clientX, y: ev.clientY, vx: g.view.x, vy: g.view.y, moved: false }
    svg.setPointerCapture(ev.pointerId)
  })

  svg.addEventListener('pointermove', (ev) => {
    const drag = g.drag
    if (!drag) return
    const dx = ev.clientX - drag.x
    const dy = ev.clientY - drag.y
    if (!drag.moved && Math.hypot(dx, dy) < DRAG_SLOP_PX) return        // 手抖不算拖拽
    drag.moved = true
    const s = graphAnchorAt(g, ev.clientX, ev.clientY).s
    if (drag.kind === 'pan') {
      svg.classList.add('panning')
      g.view.x = drag.vx - dx / s
      g.view.y = drag.vy - dy / s
      applyGraphView(g)
      return
    }
    if (!g.pos[drag.id]) return
    g.pos[drag.id] = { x: drag.origin.x + dx / s, y: drag.origin.y + dy / s }
    graphPlaceNode(g, drag.id)
    for (const ref of g.edgeRefs) {
      if (ref.e.source === drag.id || ref.e.target === drag.id) graphPlaceEdge(g, ref)
    }
  })

  const endDrag = (ev) => {
    if (!g.drag) return
    g.suppressClick = g.drag.moved
    g.drag = null
    svg.classList.remove('panning')
    if (ev && svg.hasPointerCapture(ev.pointerId)) svg.releasePointerCapture(ev.pointerId)
  }
  svg.addEventListener('pointerup', endDrag)
  svg.addEventListener('pointercancel', endDrag)

  // 双击节点 = 聚焦（只留它和它的邻居）；双击空白 = 取消聚焦
  svg.addEventListener('dblclick', (ev) => {
    if (ev.target.closest && ev.target.closest('g.node')) return
    if (!g.focusId) return
    g.focusId = null
    renderGraphContent(g)
  })
}

/** 只重建图内容，**不动 view** —— 选中节点/搜索/聚焦时不该把缩放平移重置掉。 */
function renderGraphContent(g) {
  const { data } = g
  g.nodeEls = new Map()
  g.edgeRefs = []
  const q = g.query.trim().toLowerCase()
  const qRaw = g.query.trim()

  const defs = svgEl('defs')
  defs.append(
    svgEl('marker', {
      id: 'rel-arrow', viewBox: '0 0 10 10', refX: '9', refY: '5',
      markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse',
    }, svgEl('path', { d: 'M 0 0 L 10 5 L 0 10 z' })),
    svgEl('clipPath', { id: 'avatar-clip' }, svgEl('circle', { r: NODE_R })),
  )
  const parts = [defs]

  for (const e of data.edges) {
    if (!graphEdgeGeom(g, e)) continue
    const queryDim = Boolean(qRaw) && !(graphHit(g.byId[e.source] || {}, q) && graphHit(g.byId[e.target] || {}, q))
    const focusDim = Boolean(g.focusId) && e.source !== g.focusId && e.target !== g.focusId
    const grp = svgEl('g', { class: `edge${queryDim || focusDim ? ' dimmed' : ''}` })
    const line = svgEl('line', { 'marker-end': 'url(#rel-arrow)' })
    const label = e.weight === null || e.weight === undefined
      ? e.type : `${e.type} ${e.weight}`
    const tw = edgeLabelWidth(label)
    const rect = svgEl('rect', { class: 'lbl-bg', width: tw, height: 20, rx: 6 })
    const text = svgEl('text', { class: 'lbl' })
    text.textContent = label
    grp.append(line, rect, text)
    const ref = { e, line, rect, text, tw }
    graphPlaceEdge(g, ref)
    g.edgeRefs.push(ref)
    parts.push(grp)
  }

  for (const n of data.nodes) {
    const dim = !graphHit(n, q) || !graphInFocus(n.id, g.focusId, data.edges)
    const grp = svgEl('g', {
      class: `node${n.synthetic ? ' synthetic' : ''}${dim ? ' dimmed' : ''}`
        + `${n.id === g.selected ? ' on' : ''}${n.id === g.focusId ? ' focus' : ''}`,
      'data-id': n.id,
      onclick: () => {
        if (g.suppressClick) { g.suppressClick = false; return }   // 刚才是拖拽，不是点击
        g.selected = n.id === g.selected ? null : n.id
        renderGraphContent(g)
      },
      ondblclick: () => {
        g.selected = n.id
        g.focusId = g.focusId === n.id ? null : n.id
        renderGraphContent(g)
      },
    })
    const tip = svgEl('title')
    tip.textContent = `${n.name}（${n.id}）${n.identity ? ' · ' + n.identity : ''}`
    grp.append(tip, svgEl('circle', { r: NODE_R }))

    if (n.avatar) {
      grp.append(svgEl('image', {
        class: 'face', href: n.avatar,
        x: -NODE_R, y: -NODE_R, width: NODE_R * 2, height: NODE_R * 2,
        preserveAspectRatio: 'xMidYMid slice', 'clip-path': 'url(#avatar-clip)',
      }))
    } else {
      // 没头像 → 圆里一个「+」+ 一行小字，点开文件选择
      const plus = svgEl('text', { class: 'plus', y: -5 })
      plus.textContent = '+'
      const hint = svgEl('text', { class: 'add-hint', y: 15 })
      hint.textContent = '点击添加图片'
      grp.append(svgEl('g', {
        class: 'add-avatar',
        onclick: (ev) => {
          ev.stopPropagation()
          if (g.suppressClick) { g.suppressClick = false; return }
          pickAvatar(g, n.id)
        },
      }, plus, hint))
    }

    const nm = svgEl('text', { class: 'nm', y: NODE_R + 17 })
    nm.textContent = n.name || n.id
    grp.append(nm)
    g.nodeEls.set(n.id, grp)
    graphPlaceNode(g, n.id)          // 必须写入初始位置，否则节点全叠在原点
    parts.push(grp)
  }

  g.svg.replaceChildren(...parts)
  g.inspector.replaceChildren(...graphInspectorKids(g).filter(Boolean))
}

/** 右侧检查器的内容：全图概况 / 选中节点详情两套视图。 */
function graphInspectorKids(g) {
  const { data, byId } = g
  const nameOf = (id) => (byId[id] || {}).name || id
  if (!g.selected) {
    const kids = [
      h('h2', { text: '关系网' }),
      h('p', { class: 'sub', text: `${data.nodes.length} 个节点　${data.edges.length} 条关系` }),
      h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '数据来源' }),
        h('p', { class: 'sub', text: data.source === 'persona'
          ? '角色卡里的 relations 字段（制作者手填）'
          : '还没有任何关系数据' }),
        h('p', { class: 'sub', text: `当前分组：${((data.games || []).find((x) => x.key === data.game) || {}).label || '全部'}` })),
      h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '操作' }),
        h('p', { class: 'sub', text: '滚轮缩放 · 拖拽空白处平移 · 拖节点调位置 · 双击节点聚焦看它的邻居' })),
    ]
    if (g.focusId) {
      kids.push(h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '聚焦中' }),
        h('div', { class: 'fld-row' },
          h('span', { class: 'chip on', text: `只显示「${nameOf(g.focusId)}」的邻居` }),
          h('button', {
            class: 'btn tiny', icon: 'x', text: '取消聚焦',
            onclick: () => { g.focusId = null; renderGraphContent(g) },
          }))))
    }
    if (data.source === 'none') {
      kids.push(h('div', { class: 'sec' },
        h('div', { class: 'sec-title', text: '怎么加' }),
        h('div', { class: 'quiet-note' },
          h('div', { text: '在 personas/{id}.json 里加可选字段：' }),
          h('div', { class: 'dbg-box', text: '"game": "模拟人生4",\n"relations": [\n  { "who": "ali", "how": "师徒", "weight": 0.8 }\n]' }))))
    }
    return kids
  }

  const node = byId[g.selected]
  const out = data.edges.filter((e) => e.source === g.selected)
  const inc = data.edges.filter((e) => e.target === g.selected)
  // 注意：replaceChildren 会把 null 变成字面量 "null" 文本节点 —— 调用方已统一滤掉
  return [
    h('h2', { text: node.name || node.id }),
    h('p', { class: 'sub', text: node.synthetic ? `${node.id}（合成节点：不在角色卡里）` : node.id }),
    node.identity
      ? h('div', { class: 'sec' },
          h('div', { class: 'sec-title', text: '身份' }), h('p', { class: 'sub', text: node.identity }))
      : null,
    h('div', { class: 'sec' },
      h('div', { class: 'sec-title', text: `发出的关系 ${out.length}` }),
      ...(out.length ? out.map((e) => h('div', { class: 'rel-row' },
        h('span', { class: 'arrow', text: '→' }),
        h('span', { class: 'chip', text: e.type }),
        h('span', { text: nameOf(e.target) })))
        : [h('div', { class: 'hint', text: '无' })])),
    h('div', { class: 'sec' },
      h('div', { class: 'sec-title', text: `收到的关系 ${inc.length}` }),
      ...(inc.length ? inc.map((e) => h('div', { class: 'rel-row' },
        h('span', { text: nameOf(e.source) }),
        h('span', { class: 'chip', text: e.type }),
        h('span', { class: 'arrow', text: '→' })))
        : [h('div', { class: 'hint', text: '无' })])),
    h('div', { class: 'inspector-actions' },
      h('button', {
        class: 'btn tiny', icon: 'image', text: node.avatar ? '换头像' : '添加头像',
        onclick: () => pickAvatar(g, node.id),
      }),
      node.avatar
        ? h('button', { class: 'btn danger tiny', icon: 'trash', text: '移除头像', onclick: () => removeAvatar(g, node.id) })
        : null,
      h('button', {
        class: 'btn tiny', icon: 'focus', text: '只看它的邻居',
        onclick: () => { g.focusId = node.id; renderGraphContent(g) },
      }),
      h('button', {
        class: 'btn tiny', icon: 'arrow-right', text: '去「角色卡」页编辑',
        onclick: () => { location.hash = '#/personas' },
      })),
  ]
}

/** 角色卡表单里的关系编辑（图编辑器）：按行编辑 who / how / weight，
 *  兼容旧写法 target / type / score 与未知附加字段。 */
function relationsEditor(initial) {
  const rows = []
  const list = h('div', { class: 'edit-rows' })
  const addRow = (rel) => {
    const src = rel && typeof rel === 'object' ? rel : {}
    const legacyWho = src.who === undefined && src.target !== undefined
    const legacyHow = src.how === undefined && src.type !== undefined
    const extra = {}
    for (const [k, v] of Object.entries(src)) {
      if (!['who', 'target', 'how', 'type', 'weight', 'score'].includes(k)) extra[k] = v
    }
    const who = h('input', {
      class: 'input', 'aria-label': '关系对象',
      placeholder: '对象，如 玩家 或 ali',
      value: src.who ?? src.target ?? '',
    })
    const how = h('input', {
      class: 'input', 'aria-label': '关系名称',
      placeholder: '关系，如 师徒 / 朋友',
      value: src.how ?? src.type ?? '',
    })
    const weight = h('input', {
      class: 'input x-narrow', type: 'number', step: '0.1', min: '0', max: '1',
      'aria-label': '关系权重', placeholder: '权重',
      value: src.weight ?? src.score ?? '',
    })
    const entry = { who, how, weight, legacyWho, legacyHow, extra }
    const row = h('div', { class: 'fld-row edit-row' },
      who, how, weight,
      h('button', {
        class: 'btn danger tiny', type: 'button', icon: 'trash', text: '删除',
        'aria-label': '删除这条关系',
        onclick: () => {
          const at = rows.indexOf(entry)
          if (at >= 0) rows.splice(at, 1)
          row.remove()
        },
      }))
    rows.push(entry)
    list.append(row)
  }
  const addBtn = h('button', {
    class: 'btn tiny', type: 'button', icon: 'plus', text: '添加关系',
    onclick: () => addRow(),
  })
  const root = h('div', { class: 'edit-list' }, list, addBtn)
  const set = (rels) => {
    rows.length = 0
    list.replaceChildren()
    for (const rel of Array.isArray(rels) ? rels : []) addRow(rel)
  }
  set(initial)
  const read = () => rows.map((r) => {
    const out = { ...r.extra }
    const w = r.who.value.trim()
    const hw = r.how.value.trim()
    if (w) out[r.legacyWho ? 'target' : 'who'] = w
    if (hw) out[r.legacyHow ? 'type' : 'how'] = hw
    const wt = r.weight.value.trim()
    if (wt !== '') {
      const n = Number(wt)
      if (Number.isFinite(n)) out.weight = n
    }
    return out
  }).filter((r) => Object.keys(r).length > 0)
  return { root, read, set }
}

function drawGraph(box, data, onGameChange) {
  const basePos = layeredLayout(data.nodes, data.edges)
  const byId = {}
  data.nodes.forEach((n) => { byId[n.id] = n })
  const g = {
    data, byId, basePos,
    base: tightViewBox(data.nodes, basePos),   // 初始视图（「复位」也回到这里）
    pos: {},
    view: null,
    selected: null,
    focusId: null,
    query: '',
    nodeEls: new Map(),
    edgeRefs: [],
    suppressClick: false,
    drag: null,
    svg: svgEl('svg', { class: 'graph-svg', preserveAspectRatio: 'xMidYMid meet' }),
    inspector: h('div', { class: 'inspector' }),
    canvas: h('div', { class: 'graph-canvas' }),
  }
  for (const id of Object.keys(basePos)) g.pos[id] = { ...basePos[id] }
  g.view = { ...g.base }

  const resetAll = () => {
    g.pos = {}
    for (const id of Object.keys(g.basePos)) g.pos[id] = { ...g.basePos[id] }
    g.view = { ...g.base }
    applyGraphView(g)
    renderGraphContent(g)
  }
  const gameSel = h('select', {
    class: 'input narrow', title: '选择游戏分组', 'aria-label': '选择游戏分组',
    onchange: (ev) => { if (onGameChange) onGameChange(ev.target.value) },
  }, (data.games || []).map((g) => h('option', {
    value: g.key, text: `${g.label}（${g.count}）`,
  })))
  gameSel.value = data.game || ''

  const toolbar = h('div', { class: 'toolbar' },
    gameSel,
    h('input', {
        class: 'input graph-search', placeholder: '搜索角色…',
        oninput: (ev) => { g.query = ev.target.value; renderGraphContent(g) },
      }),
    h('button', { class: 'btn', icon: 'locate', text: '复位', title: '视图与节点位置都回到初始', onclick: resetAll }),
    h('button', { class: 'btn', icon: 'refresh', text: '刷新', onclick: () => route() }),
    h('span', { class: 'hint', text: '滚轮缩放 · 拖拽空白处平移 · 拖节点调位置 · 双击节点聚焦' }))

  bindGraphInteractions(g)
  g.canvas.replaceChildren(toolbar, g.svg)
  renderGraphContent(g)
  applyGraphView(g)
  box.replaceChildren(h('div', { class: 'graph-wrap' }, g.canvas, g.inspector))
}
