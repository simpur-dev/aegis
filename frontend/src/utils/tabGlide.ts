import type { ObjectDirective } from 'vue'

const current = ':is([aria-current]:not([aria-current="false"]), [aria-selected="true"], ' +
  '[aria-pressed="true"], [aria-expanded="true"], .ant-radio-button-wrapper-checked, .is-selected)'
const tracks = new WeakMap<HTMLElement, ReturnType<typeof createTrack>>()

// 光标前缘先走、后缘跟上。把拉伸限在按钮宽度内，跨三格时不会盖住整排标签。
function travelFrames(from: DOMRect, to: DOMRect, line: boolean): Keyframe[] {
  const dx = from.x + from.width / 2 - to.x - to.width / 2
  const stretch = Math.min(to.width * (line ? 0.48 : 0.23), Math.abs(dx) * 0.25)
  function frame(offset: number, progress: number, pull: number, easing: string) {
    const width = to.width + (from.width - to.width) * (1 - progress) + stretch * pull
    const center = to.x + to.width / 2 + dx * (1 - progress)
    const y = to.y + (from.y - to.y) * (1 - progress)
    return {
      offset, easing,
      transform: `translate3d(${center - width / 2}px,${y}px,0) scale(${width / to.width},${line ? 1 : 1 - pull * 0.055})`,
    }
  }
  return [
    frame(0, 0, 0, 'cubic-bezier(.35,0,.69,.36)'),
    frame(.26, .26, 1, 'cubic-bezier(.3,.34,.6,.82)'),
    frame(.57, .86, .32, 'cubic-bezier(.28,.65,.58,1)'),
    frame(.8, 1 + Math.min(.018, 1.6 / Math.abs(dx || 1)), -.055, 'ease-in-out'),
    frame(1, 1, 0, 'linear'),
  ]
}

function createTrack(track: HTMLElement, mode: string) {
  const line = mode === 'line' || mode === 'underline'
  // 导航使用真实的渐变底。短页签使用伪元素，保留列表语义、子节点顺序和键盘导航。
  const marker = track.querySelector<HTMLElement>(':scope > .tab-glider')
  const surface = marker ?? track
  const pseudoElement = marker ? undefined : '::after'
  track.dataset.glide = mode
  const shine = marker?.querySelector<HTMLElement>('.topnav__shine')
  const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)')
  let active: HTMLElement | null = null
  let pending: { item: HTMLElement } | undefined
  let destination: DOMRect | undefined
  let flight: Animation | undefined
  let sweep: Animation | undefined
  let pulse: Animation | undefined

  function stop() {
    flight?.cancel()
    sweep?.cancel()
    pulse?.cancel()
  }

  function move(item: HTMLElement | null, animate: boolean) {
    if (active !== item) {
      active?.removeAttribute('data-glide-active')
      active = item
      active?.setAttribute('data-glide-active', '')
    }
    const target = mode === 'icon' ? item?.querySelector<HTMLElement>('.mobile-nav__icon') : item
    if (!target?.offsetWidth) {
      stop()
      if (marker) marker.hidden = true
      else track.style.removeProperty('--glide-width')
      destination = undefined
      return
    }

    // 用布局坐标避开 hover 和按压的缩放。横向滚动容器里，光标与按钮共享坐标系。
    const inset = mode === 'line' ? Math.round(target.offsetWidth * .19) : 0
    let x = target.offsetLeft
    let y = target.offsetTop
    // 包含定位的 li（流程阶段）或定位的链接（底栏图标）时，继续换算到轨道内。
    for (let p = target.offsetParent; p instanceof HTMLElement && p !== track; p = p.offsetParent) {
      x += p.offsetLeft + p.clientLeft
      y += p.offsetTop + p.clientTop
    }
    const to = new DOMRect(
      x + inset,
      y + (line ? target.offsetHeight - (mode === 'underline' ? 2 : 3) : 0),
      target.offsetWidth - inset * 2,
      line ? 2 : target.offsetHeight,
    )
    if (destination && destination.x === to.x && destination.y === to.y &&
        destination.width === to.width && destination.height === to.height) return

    // 读取正在显示的那一帧，再取消旧动画。快速改选时不用先走完上一次的路程。
    let from = destination
    if (animate && from && flight?.playState === 'running') {
      const matrix = new DOMMatrixReadOnly(getComputedStyle(surface, pseudoElement).transform)
      from = new DOMRect(matrix.e, matrix.f, from.width * matrix.a, from.height)
    }
    stop()
    destination = to
    const transform = `translate3d(${to.x}px,${to.y}px,0)`
    if (marker) {
      marker.hidden = false
      marker.style.width = `${to.width}px`
      marker.style.height = `${to.height}px`
      marker.style.transform = transform
    } else {
      track.style.setProperty('--glide-width', `${to.width}px`)
      track.style.setProperty('--glide-transform', transform)
    }
    if (!animate || reduce?.matches || !surface.animate) return
    if (pseudoElement && (typeof KeyframeEffect === 'undefined' || !('pseudoElement' in KeyframeEffect.prototype))) return

    // 换行的按钮只在目标位置展开光条，不横穿另一行文字。
    if (!from || Math.abs(from.y - to.y) > 5) {
      flight = surface.animate([
        { transform: `translate3d(${to.x + to.width * .21}px,${to.y}px,0) scaleX(.58)`, opacity: 0 },
        { transform, opacity: 1 },
      ], { duration: 215, easing: 'ease-out', pseudoElement })
      return
    }
    const distance = Math.abs(from.x - to.x)
    const duration = (line ? 265 : 330) + Math.min(145, distance * .42)
    flight = surface.animate(travelFrames(from, to, line), { duration, pseudoElement })
    if (shine) {
      const stops = ['translateX(-110%)', 'translateX(172%)']
      if (from.x > to.x) stops.reverse()
      sweep = shine.animate([
        { opacity: 0, transform: stops[0] }, { opacity: .64, offset: .53 }, { opacity: 0, transform: stops[1] },
      ], { duration })
    }
    const glyph = item?.querySelector<HTMLElement>('.topnav__number, .mobile-nav__icon > .anticon')
    pulse = glyph?.animate([
      { transform: 'scale(.92)' }, { transform: 'translateY(-1px) scale(1.11)', offset: .56 },
      { transform: 'none' },
    ], { duration, easing: 'ease-out' })
  }

  function sync(animate: boolean) {
    const selected = pending?.item ?? track.querySelector<HTMLElement>(`:scope > ${current}, :scope > li > ${current}`)
    if (!animate || active !== selected) move(selected, animate)
  }
  const onResize = () => sync(false)
  const resize = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null
  function observeSize() {
    resize?.disconnect()
    resize?.observe(track)
    for (const item of track.children) if (item !== marker) resize?.observe(item)
  }
  const changes = new MutationObserver((records) => {
    if (records.some(r => r.type === 'childList' && r.target === track)) observeSize()
    sync(true)
  })
  changes.observe(track, {
    subtree: true, childList: true,
    attributeFilter: ['aria-current', 'aria-pressed', 'aria-expanded', 'aria-selected', 'class'],
  })
  observeSize()
  sync(false)
  reduce?.addEventListener('change', stop)
  return {
    preview(item: HTMLElement) {
      const intent = { item }
      pending = intent
      sync(true)
      return () => {
        if (pending !== intent) return
        pending = undefined
        sync(true)
      }
    },
    destroy() {
      pending = undefined
      changes.disconnect()
      resize?.disconnect()
      reduce?.removeEventListener('change', stop)
      stop()
    },
  }
}

/** 仅用于互斥切换组。选中语义仍由 Vue 和路由持有。 */
export const vGlide: ObjectDirective<HTMLElement> = {
  mounted(el, { arg }) {
    tracks.set(el, createTrack(el, arg ?? 'line'))
  },
  beforeUnmount(el) {
    tracks.get(el)?.destroy()
    tracks.delete(el)
  },
}

// 懒加载开始前就给出反馈。守卫取消、重定向和重复点击都以路由最终的 aria-current 为准。
export async function navigateWithGlide(event: MouseEvent, navigate: (event: MouseEvent) => Promise<unknown>) {
  const item = event.currentTarget as HTMLAnchorElement
  const track = item.parentElement && tracks.get(item.parentElement)
  if (!track || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
      event.shiftKey || event.altKey || item.target === '_blank') return navigate(event)
  const settle = track.preview(item)
  try {
    return await navigate(event)
  } finally {
    settle()
  }
}
