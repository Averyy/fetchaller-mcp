import { painter } from './canvas.js'

const root = document.querySelector('[data-globe]')
const canvas = root.querySelector('canvas')
const still = root.querySelector('img')
const reduced = matchMedia('(prefers-reduced-motion: reduce)')
let visible = false, cell, painted = false, starting = false
let copied = document.querySelector('.copy-btn').classList.contains('copied')
let dispatch, pointer = null

function reveal() {
  const show = painted && !reduced.matches && cell > 0
  canvas.hidden = !show
  still.hidden = show
}

async function start() {
  starting = true
  dispatch = await painter(canvas, './globe.js', () => {
    painted = true
    reveal()
  })
  if (copied) dispatch({type: 'copy'})
  playback()
}

function playback() {
  reveal()
  if (!cell || !visible || document.hidden || reduced.matches) {
    pointer = null
    canvas.style.cursor = ''
    dispatch?.({type: 'pause'})
  } else if (dispatch) {
    if (pointer === null) canvas.style.cursor = 'grab'
    dispatch({type: 'play', cell})
  } else if (!starting) start()
}

function resize() {
  const density = devicePixelRatio
  cell = Math.floor((Math.min(root.clientWidth, root.clientHeight) * density + .1) / 116)
  if (cell) {
    const side = cell * 116 / density
    const box = Number.isInteger(density) ? 2 * Math.ceil(side / 2) : side
    still.style.imageRendering = cell <= 6 ? '' : 'auto'
    still.style.width = still.style.height = canvas.style.width = canvas.style.height = box + 'px'
    still.style.transform = canvas.style.transform = side === box ? 'none' : 'scale(' + side / box + ')'
  }
  playback()
}

function gesture(event) {
  let {type, pointerId, pointerType, clientX, clientY, timeStamp} = event
  let rect
  if (type === 'pointerdown') {
    if (event.button !== 0 || !event.isPrimary || pointer !== null || reduced.matches || !dispatch) return
    rect = canvas.getBoundingClientRect()
    pointer = pointerId
    canvas.setPointerCapture(pointer)
    canvas.style.cursor = 'grabbing'
  } else if (pointer !== pointerId) return
  else if (type !== 'pointermove') {
    pointer = null
    canvas.style.cursor = 'grab'
    if (type === 'lostpointercapture') type = 'pointerup'
  }
  dispatch({type, pointerId, pointerType, clientX, clientY, timeStamp: timeStamp + performance.timeOrigin, rect})
}

for (const type of ['pointerdown', 'pointermove', 'pointerup', 'pointercancel', 'lostpointercapture']) {
  canvas.addEventListener(type, gesture)
}
document.addEventListener('fetchaller:copied', () => {
  if (dispatch) dispatch({type: 'copy'})
  else copied = true
})
document.addEventListener('visibilitychange', playback)
reduced.addEventListener('change', playback)
new ResizeObserver(resize).observe(root)
function watchDensity() {
  matchMedia('(resolution: ' + devicePixelRatio + 'dppx)').addEventListener('change', () => {
    watchDensity()
    resize()
  }, {once: true})
}
watchDensity()
const observer = new IntersectionObserver(entries => {
  visible = entries.at(-1).isIntersecting
  playback()
})
const power = root.closest('.hero-screen').getAnimations().find(a => a.animationName === 'crt-on')
const observe = () => observer.observe(root)
if (power) power.finished.then(observe, observe)
else observe()
