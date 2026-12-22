/* 失控NPC Console · 入口：PAGES 注册、导航与路由。其余脚本先于本文件加载（见 index.html）。 */
'use strict'
const PAGES = [
  { key: 'overview', label: '总览', icon: 'overview', render: renderOverview },
  { key: 'model', label: '模型', icon: 'cpu', render: renderModel },
  { key: 'graph', label: '关系网', icon: 'network', render: renderGraph },
  { key: 'adapters', label: '适配器 / 能力', icon: 'plug', render: renderAdapters },
  { key: 'memory', label: '记忆卡', icon: 'note', render: renderMemory },
  { key: 'chat', label: '聊天记录', icon: 'message', render: renderChat },
  { key: 'play', label: '试对话', icon: 'play', render: renderPlay },
  { key: 'personas', label: '角色卡', icon: 'users', render: renderPersonas },
]

function currentKey() {
  const key = (location.hash || '').replace(/^#\/?/, '')
  return PAGES.some((p) => p.key === key) ? key : PAGES[0].key
}

function renderNav() {
  const key = currentKey()
  $('#nav').replaceChildren(...PAGES.map((p) => h('button', {
    class: `nav-item${p.key === key ? ' active' : ''}`,
    'aria-current': p.key === key ? 'page' : null,
    'aria-label': p.label,
    'data-label': p.label,        // 窄屏收成图标轨时作为悬停浮层文案
    icon: p.icon,
    onclick: () => { location.hash = `#/${p.key}` },
  }, h('span', { class: 'label', text: p.label }))))
}

let routeSeq = 0

async function route() {
  const seq = ++routeSeq
  const key = currentKey()
  renderNav()
  const page = PAGES.find((p) => p.key === key)
  const view = $('#view')
  // 同页刷新（点「刷新」/ 保存后重渲染）保留列表滚动位置；切页则回到顶部
  const prevKey = view.dataset.key || ''
  const prevScroll = prevKey === key ? ($('.mem-list', view)?.scrollTop || 0) : 0
  view.dataset.key = key
  view.replaceChildren(stateBlock('', '加载中…'))
  try {
    await refreshGlobals()
    if (seq !== routeSeq) return          // 期间又切了页：旧路由作废，别把旧页面画到新页面上
    await page.render(view)
    if (seq !== routeSeq) return
    if (prevScroll) {
      const list = $('.mem-list', view)
      if (list) list.scrollTop = prevScroll
    }
    // 跨页一次性提示统一在这里消费（删卡 / 保存 / 重置统计 / 模拟报到…）
    if (store.flash) {
      const flash = store.flash
      store.flash = null
      const b = banner(flash.text, flash.kind)
      const head = view.querySelector('.page-head')
      if (head) head.after(b)          // 放在页头下方，与正文同一缩进
      else view.prepend(b)
    }
  } catch (e) {
    if (seq !== routeSeq) return
    view.replaceChildren(pageHead(page.label, '出错了'), banner(e.message, 'error'))
  }
}

window.addEventListener('hashchange', route)
route()
