/* 失控NPC Console · 入口：PAGES 注册、导航与路由。其余脚本先于本文件加载（见 index.html）。 */
'use strict'
const PAGES = [
  { key: 'model', label: '模型', icon: 'cpu', render: renderModel },
  { key: 'personas', label: '角色卡', icon: 'users', render: renderPersonas },
  { key: 'play', label: '试对话', icon: 'play', render: renderPlay },
  { key: 'memory', label: '记忆卡', icon: 'note', render: renderMemory },
  { key: 'chat', label: '聊天记录', icon: 'message', render: renderChat },
  { key: 'graph', label: '关系网', icon: 'network', render: renderGraph },
  { key: 'adapters', label: '适配器 / 能力', icon: 'plug', render: renderAdapters },
  { key: 'overview', label: '总览', icon: 'overview', render: renderOverview },
]

function currentKey() {
  const key = (location.hash || '').replace(/^#\/?/, '')
  return PAGES.some((p) => p.key === key) ? key : PAGES[0].key
}

// ── 导航水滴（gooey metaball）──
// 液滴与细丝叠在导航项下面，由 SVG 滤镜 #goo 糊成相连的液滴：
//   active 滴常驻当前页；hover 滴悬停别项时在目标项放大出现、离开时原地缩回（不飞回当前页），
//   两滴之间由 .nav-bridge 细丝相连，隔几行也能连上（细丝中间收腰）。
// 落点按图标中心算，窄屏图标轨（≤860px）同样居中。
const goo = {
  layer: null, active: null, hover: null, hoverCore: null, bridge: null,
  hoverKey: '', hoverShown: false, placed: false, hotTimer: 0,
}

function ensureGoo() {
  if (goo.layer) return goo.layer
  goo.active = h('span', { class: 'nav-drop active' }, h('i'))
  goo.hoverCore = h('i')
  goo.hover = h('span', { class: 'nav-drop hover' }, goo.hoverCore)
  goo.bridge = h('span', { class: 'nav-bridge' })
  goo.layer = h('div', { class: 'nav-goo', 'aria-hidden': 'true' },
    goo.active, goo.bridge, goo.hover)
  return goo.layer
}

/** 水滴左上角坐标：让水滴中心对齐该项图标中心（相对 .nav 左上角） */
function dropPos(item) {
  const nav = $('#nav')
  const ico = $('.ico', item) || item
  const nr = nav.getBoundingClientRect()
  const ir = ico.getBoundingClientRect()
  const d = goo.active.offsetWidth || 40
  return {
    x: ir.left - nr.left + ir.width / 2 - d / 2,
    y: ir.top - nr.top + ir.height / 2 - d / 2,
  }
}

function setTransform(el, pos) {
  el.style.transform = `translate3d(${pos.x}px, ${pos.y}px, 0)`
}

/** 重新落位：jump=true 时不播过渡（首次挂载 / 窗口尺寸变化），否则由 CSS 过渡带出流动感 */
function syncGoo(jump = false) {
  const nav = $('#nav')
  if (!goo.active || !goo.active.isConnected) return
  const items = [...nav.querySelectorAll('.nav-item')]
  const active = items.find((el) => el.classList.contains('active'))
  if (!active) return
  const aPos = dropPos(active)
  const hot = items.find((el) => el.dataset.key === goo.hoverKey && el !== active)
  const bPos = hot ? dropPos(hot) : null

  // 需要瞬时落位、不播过渡的部件：
  //   jump —— 全部；hover 滴从隐藏切到显示 —— 只让外层位置瞬移（它看不见，别从旧位置滑过来）
  const instant = []
  if (jump) instant.push(goo.active, goo.hover, goo.hoverCore, goo.bridge)
  else if (hot && !goo.hoverShown) instant.push(goo.hover)
  for (const el of instant) el.style.transition = 'none'

  setTransform(goo.active, aPos)
  const d = goo.active.offsetWidth || 40
  const cx = aPos.x + d / 2
  const cy = aPos.y + d / 2
  if (hot) {
    setTransform(goo.hover, bPos)
    goo.hoverCore.style.transform = 'scale(1)'
    // 细丝从当前页水滴中心伸到悬停水滴中心；形状（中间收腰）由 CSS clip-path 负责
    const dy = bPos.y - aPos.y
    goo.bridge.style.height = `${Math.abs(dy)}px`
    goo.bridge.style.transform =
      `translate3d(${cx - d / 2}px, ${cy}px, 0) scaleY(${dy < 0 ? -1 : 1})`
  } else {
    // 离开：hover 滴原地缩小、细丝从当前页水滴中心收回（scaleY 归零），不再整枚飞回去
    goo.hoverCore.style.transform = 'scale(0)'
    goo.bridge.style.transform = `translate3d(${cx - d / 2}px, ${cy}px, 0) scaleY(0)`
  }

  if (instant.length) {
    void goo.active.offsetWidth   // 先落位再恢复过渡，免得首次加载从左上角滑进来
    for (const el of instant) el.style.transition = ''
  }
  goo.hoverShown = Boolean(hot)
  nav.classList.toggle('has-hover', Boolean(hot))
}

/** 图标反白：goo-hot = 悬停水滴罩住的那项，goo-through = 细丝穿过的中间项。
    离开时延迟移除，等水滴/细丝缩回去再恢复原色。 */
function markGoo(key) {
  const items = [...$('#nav').querySelectorAll('.nav-item')]
  const aIdx = items.findIndex((el) => el.classList.contains('active'))
  const hIdx = key ? items.findIndex((el) => el.dataset.key === key) : -1
  const hot = hIdx >= 0 && hIdx !== aIdx ? hIdx : -1
  const lo = Math.min(aIdx, hot)
  const hi = Math.max(aIdx, hot)
  const span = hi - lo || 1
  items.forEach((el, i) => {
    const isHot = i === hot
    const isThrough = hot >= 0 && aIdx >= 0 && i > lo && i < hi
    el.classList.toggle('goo-hot', isHot)
    el.classList.toggle('goo-through', isThrough)
    // 图标变白的延迟：悬停滴约 150ms 长到盖住图标；细丝按行程比例估算到达该行的时刻
    if (isHot) el.style.setProperty('--goo-delay', '150ms')
    else if (isThrough) {
      el.style.setProperty('--goo-delay', `${Math.round(70 + (Math.abs(i - aIdx) / span) * 210)}ms`)
    } else el.style.removeProperty('--goo-delay')
  })
}

function setHover(key) {
  if (key === goo.hoverKey) return
  goo.hoverKey = key
  clearTimeout(goo.hotTimer)
  if (key) markGoo(key)
  else goo.hotTimer = setTimeout(() => markGoo(''), 340)   // 等水滴与细丝缩回去再恢复原色
  syncGoo()
}

function bindGoo() {
  const nav = $('#nav')
  // 只在进入某一项时切换悬停目标：划过行间 4px 缝隙不清空，水滴不会抖一下缩回去
  nav.addEventListener('mouseover', (e) => {
    const item = e.target.closest('.nav-item')
    if (item) setHover(item.dataset.key)
  })
  nav.addEventListener('mouseleave', () => setHover(''))
  if (window.ResizeObserver) new ResizeObserver(() => syncGoo(true)).observe(nav)
  else window.addEventListener('resize', () => syncGoo(true))
}

function renderNav() {
  const key = currentKey()
  const nav = $('#nav')
  nav.replaceChildren(ensureGoo(), ...PAGES.map((p) => h('button', {
    class: `nav-item${p.key === key ? ' active' : ''}`,
    'aria-current': p.key === key ? 'page' : null,
    'aria-label': p.label,
    'data-key': p.key,
    'data-label': p.label,        // 窄屏收成图标轨时作为悬停浮层文案
    icon: p.icon,
    onclick: () => { location.hash = `#/${p.key}` },
  }, h('span', { class: 'label', text: p.label }))))
  // 导航项重建后旧悬停目标失效；active 滴沿用旧位置，过渡自然滑到新页
  goo.hoverKey = ''
  clearTimeout(goo.hotTimer)
  syncGoo(!goo.placed)
  goo.placed = true
}

let routeSeq = 0
let activeKey = ''
let guardPending = null

async function route() {
  const key = currentKey()
  // 当前页有未保存内容：先确认；取消则恢复地址 hash 与导航高亮，页面 DOM 原样保留
  if (leaveGuard && leaveGuard.dirty()) {
    const seq = ++routeSeq
    if (!guardPending) {
      guardPending = leaveGuard.confirm().finally(() => { guardPending = null })
    }
    const ok = await guardPending
    if (seq !== routeSeq) return
    if (!ok) {
      if (activeKey && currentKey() !== activeKey) {
        history.replaceState(null, '', `#/${activeKey}`)
      }
      renderNav()
      return
    }
  }
  leaveGuard = null
  const seq = ++routeSeq
  renderNav()
  activeKey = key
  const page = PAGES.find((p) => p.key === key)
  const view = $('#view')
  // 同页刷新（点「刷新」/ 保存后重渲染）保留列表滚动位置；切页则回到顶部
  const prevKey = view.dataset.key || ''
  const prevScroll = prevKey === key ? ($('.page-body', view)?.scrollTop || 0) : 0
  view.dataset.key = key
  view.replaceChildren(stateBlock('', '加载中…'))
  try {
    await refreshGlobals()
    if (seq !== routeSeq) return          // 期间又切了页：旧路由作废，别把旧页面画到新页面上
    await page.render(view)
    if (seq !== routeSeq) return
    if (prevScroll) {
      const list = $('.page-body', view)
      if (list) list.scrollTop = prevScroll
    }
    // 跨页一次性提示统一在这里消费（删卡 / 保存 / 重置统计 / 模拟报到…）
    if (store.flash) {
      const flash = store.flash
      store.flash = null
      toast(flash.text, flash.kind)
    }
  } catch (e) {
    if (seq !== routeSeq) return
    view.replaceChildren(pageHead(page.label, '出错了', ''), banner(e.message, 'error'))
  }
}

window.addEventListener('hashchange', route)

// 关闭 / 重载标签页时提醒未保存内容
window.addEventListener('beforeunload', (e) => {
  if (leaveGuard && leaveGuard.dirty()) {
    e.preventDefault()
    e.returnValue = ''
  }
})

// 首次打开：没有有效 hash 时先拉一次全局状态，按模型是否配好决定落地页
async function boot() {
  const rawKey = (location.hash || '').replace(/^#\/?/, '')
  if (!PAGES.some((p) => p.key === rawKey)) {
    await refreshGlobals()
    const state = store.state
    const ready = Boolean(state) && llmSummary(state).ok
    history.replaceState(null, '', `#/${ready ? 'play' : 'model'}`)
  }
  route()
}

bindGoo()
boot()
