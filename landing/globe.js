const N = 116, R = 44, center = (N - 1) / 2
const rad = Math.PI / 180, ct = Math.cos(15 * rad), st = Math.sin(15 * rad)
const loop = 1440, segments = 240
const field = () => new Float32Array(N * N)
const clip = x => Math.max(0, Math.min(1, x))

function smooth(a, b, t) {
  const x = clip((t - a) / (b - a))
  return x * x * (3 - 2 * x)
}

function integral(t) {
  return t * t * t * (1 - .5 * t)
}

function azimuth(frame) {
  return frame < 72 ? -56 + 18 * integral(Math.max(0, frame / 72)) : (frame - 36) * .25 - 56
}

function tween(t) {
  const u = clip(t)
  return u - .33 * u * (1 - u) * (1 - 2 * u)
}

function atlas() {
  const symbols = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
  let offset = 0
  function read() {
    let n = 0, shift = 0, digit
    do {
      digit = symbols.indexOf(coastlines[offset >> 1]) >> (offset % 2 * 3) & 7
      offset++
      n |= (digit & 3) << shift
      shift += 2
    } while (digit & 4)
    return n
  }

  const width = 1440, size = 721 * width
  let src = new Uint16Array(size), dst = new Uint16Array(size)
  const edges = []
  for (let y = 0; y < size; y += width) {
    const count = read() * 2
    for (let j = 0; j < count; j++) {
      const d = read()
      edges[j] = (edges[j] || 0) + ((d >> 1) ^ -(d & 1))
      if (j & 1) src.fill(1, y + edges[j - 1], y + edges[j])
    }
    edges.length = count
  }

  for (let pass = 0; pass < 5; pass++) {
    for (let y = 0; y < size; y += width) {
      const above = (y + size - width) % size, below = (y + width) % size
      for (let x = 0; x < width; x++) {
        dst[y + x] = 4 * src[y + x] + src[above + x] + src[below + x] +
          src[y + (x ? x - 1 : width - 1)] + src[y + (x + 1 === width ? 0 : x + 1)]
      }
    }
    const tmp = src
    src = dst
    dst = tmp
  }
  const texture = new Uint16Array(size * 2)
  for (let y = 0; y < size; y += width) {
    const row = src.subarray(y, y + width)
    texture.set(row, y * 2)
    texture.set(row, y * 2 + width)
  }
  return texture
}

function surface() {
  const texture = atlas()
  const cells = new Uint16Array(N * N)
  const index = new Int32Array(N * N * 16)
  const sine = new Float32Array(index.length), cosine = new Float32Array(index.length)
  const latitude = field(), weight = field(), disc = field(), rim = field()
  const sea = field(), lines = field(), ground = field()
  let count = 0, sample = 0
  for (let i = 0; i < N * N; i++) {
    const x = (i % N - center) / R, y = (center - Math.floor(i / N)) / R
    const r = Math.hypot(x, y)
    if (r > 1.05) continue
    const z = Math.sqrt(Math.max(0, 1 - r * r))
    const shade = clip(-.55 * x + .48 * y + .68 * z)
    const spec = clip(-.60 * x + .76 * y + .14 * z)
    disc[i] = smooth(1.012, .986, r)
    rim[i] = .86 * (.34 + .69 * spec) * Math.exp(-(((r - .992) / .015) ** 2))
    sea[i] = .014 + .018 * shade
    lines[i] = .205 + .15 * shade
    ground[i] = .166 + .82 * shade + .046 * z
    weight[i] = .32 + .68 * z
    cells[count++] = i
    const scale = 6.88 * Math.sqrt(Math.max(0, 1 - (ct * y + st * z) ** 2))
    for (let j = 0; j < 16; j++) {
      const row = (j >> 1) & 3
      const col = 2 * (j & 1) + ((row & 1) ^ (j >> 3))
      const a = x + (col - 1.5) / (R * 4)
      const b = y - (row - 1.5) / (R * 4)
      const c = Math.sqrt(Math.max(0, 1 - a * a - b * b))
      const lat = Math.asin(Math.max(-1, Math.min(1, ct * b + st * c)))
      const lon = Math.atan2(a, ct * c - st * b)
      latitude[i] += Math.exp(-((Math.sin(lat * 6) * 7.3) ** 2)) / 16
      index[sample] = Math.round(360 - lat * 4 / rad) * 2880 + Math.round(lon * 4 / rad) + 720
      sine[sample] = scale * Math.sin(lon * 6)
      cosine[sample++] = scale * Math.cos(lon * 6)
    }
  }

  const gaussian = Float32Array.from({length: 16384}, (_, i) => Math.exp(-((i / 2048) ** 2)))
  const land = field(), longitude = field()

  function mapCoast(step, fraction, first, samples) {
    for (let n = 0; n < count; n++) {
      let left = 0, right = 0
      const start = n * 16 + first
      for (let j = start; j < start + samples; j++) {
        const k = index[j] + step
        left += texture[k]
        right += texture[k + 1]
      }
      land[n] = (left + fraction * (right - left)) / (samples * 32768)
    }
  }

  function meridians(c, s, first, samples) {
    for (let n = 0; n < count; n++) {
      let lon = 0
      const start = n * 16 + first
      for (let j = start; j < start + samples; j++) {
        const d = Math.abs(sine[j] * c + cosine[j] * s)
        lon += gaussian[(d * 2048 + .5) | 0]
      }
      longitude[n] = lon / samples
    }
  }

  return function terrain(body, angle, amount, half) {
    const a = angle * rad * 6
    const pos = (angle - 360 * Math.floor(angle / 360)) * 4
    const step = Math.floor(pos), fraction = pos - step
    const samples = half < 0 ? 16 : 8, first = half > 0 ? 8 : 0
    mapCoast(step, fraction, first, samples)
    meridians(Math.cos(a), Math.sin(a), first, samples)
    for (let n = 0; n < count; n++) {
      const i = cells[n]
      const grid = clip(1.375 * (weight[i] * Math.max(latitude[i], longitude[n]) - .12))
      const ocean = sea[i] + lines[i] * grid
      const continent = ground[i] * (1 - .68 * grid)
      const cover = land[n] * .43 + .57 * smooth(.12, .88, land[n])
      body[i] += amount * (disc[i] * (ocean + (continent - ocean) * cover) + rim[i])
    }
  }
}

function location(lon, lat) {
  return [Math.sin(lon * rad) * Math.cos(lat * rad), Math.sin(lat * rad), Math.cos(lon * rad) * Math.cos(lat * rad)]
}

function route([, x1, y1, x2, y2, height, bend]) {
  const a = location(x1, y1), b = location(x2, y2)
  const normal = a.map((_, j) => a[(j + 1) % 3] * b[(j + 2) % 3] - a[(j + 2) % 3] * b[(j + 1) % 3])
  const angle = Math.acos(a[0] * b[0] + a[1] * b[1] + a[2] * b[2])
  const point = new Float64Array(3)
  const line = new Float64Array(3 * (segments + 1))
  const distance = new Float64Array(segments + 1), dots = new Float32Array(segments + 1)
  for (let i = 0; i <= segments; i++) {
    const t = i / segments, arch = Math.sin(Math.PI * t)
    const l = Math.sin((1 - t) * angle), r = Math.sin(t * angle)
    for (let j = 0; j < 3; j++) point[j] = a[j] * l + b[j] * r + normal[j] * bend * arch
    const scale = (1 + height * arch) / Math.hypot(...point)
    let d = 0
    for (let j = 0; j < 3; j++) {
      const k = 3 * i + j
      line[k] = point[j] * scale
      if (i) d += (line[k] - line[k - 3]) ** 2
    }
    if (i) distance[i] = distance[i - 1] + R * Math.sqrt(d)
  }
  const length = distance[segments]
  const freq = 2 * Math.PI * Math.max(6, Math.round(length / 4.24)) / length
  for (let i = 0; i <= segments; i++) {
    dots[i] = smooth(-.48, .34, Math.cos(freq * distance[i])) * smooth(3, 5, distance[i])
  }
  return {line, distance, dots, length}
}

function fieldSet() {
  return {
    request: field(), reply: field(), dots: field(), head: field(),
    shade: field(), chip: field(), diamond: field(), glow: field()
  }
}

function clear(m) {
  m.request.fill(0)
  m.reply.fill(0)
  m.dots.fill(0)
  m.head.fill(0)
  m.shade.fill(0)
  m.chip.fill(0)
  m.diamond.fill(0)
  m.glow.fill(0)
}

function mark(m, home, x, y, z, tick, amount) {
  if (z <= 0 || amount <= 0) return
  const glyph = home ? m.diamond : m.chip
  const depth = Math.max(.09, z)
  const u = x / R, v = y / R, f = 1 / (depth * (1 + depth))
  const xx = 1 + u * u * f, yy = 1 + v * v * f, xy = u * v * f
  const extent = home ? 8 : 9
  const col = Math.round(center + x), row = Math.round(center + y)
  const strength = amount * smooth(0, .22, z)
  for (let j = row - extent; j <= row + extent; j++) {
    for (let i = col - extent; i <= col + extent; i++) {
      const dx = i - center - x, dy = j - center - y
      const ax = xx * dx + xy * dy, ay = xy * dx + yy * dy
      if (dx * dx + dy * dy > (extent + .5) ** 2) continue
      const rr0 = ax * ax + ay * ay
      const light = home ? Math.exp(-rr0 / 7.77) * (.37 + .96 * tick) : Math.exp(-rr0 / 11.10) * tick
      let pad = 0, shape = 0
      for (let k = 0; k < 9; k++) {
        const sx = (k % 3 - 1) / 3, sy = (Math.floor(k / 3) - 1) / 3
        const a = Math.abs(ax + xx * sx + xy * sy), b = Math.abs(ay + xy * sx + yy * sy)
        const lo = Math.min(a, b), hi = Math.max(a, b), rr = a * a + b * b
        if (home) {
          pad += clip(4.93 + .37 * tick - Math.sqrt(rr))
          const cut = clip(.5 + (3.99 + .30 * tick - a - b) * 2.2)
          const notch = clip(1.59 - 2 * lo) * clip(2 * hi - 8.5) * clip(10.5 + 2.8 * tick - 2 * hi)
          shape += cut * (.58 + .42 * clip(2.42 - a - b) + .10 * tick) + .78 * tick * notch
        } else {
          const under = clip(2.45 - lo) * clip(6.4 + 2.7 * tick - hi)
          pad += Math.max(clip(4.15 - Math.sqrt(rr)), .86 * tick * under)
          const cross = clip(2.16 - 2 * lo) * clip(2 * hi - 6.5) * clip(10.8 + 5 * tick - 2 * hi)
          shape += clip(.5 + (1.63 - hi) * 2.2) * (.86 + .14 * tick) + cross * tick
        }
      }
      const p = j * N + i
      m.shade[p] = Math.max(m.shade[p], strength * pad / 9)
      glyph[p] = Math.max(glyph[p], strength * shape / 9)
      m.glow[p] = home ? Math.max(m.glow[p], strength * light) : m.glow[p] + strength * light
    }
  }
}

function visible(x, y, z) {
  if (z >= .025) return 1
  return Math.max(smooth(-.10, .025, z), smooth(.981 * R, 1.016 * R, Math.sqrt(x * x + y * y)))
}

function comet(m, ray, x, y, v) {
  const col = Math.round(x), row = Math.round(y)
  for (let j = row - 5; j <= row + 5; j++) {
    for (let i = col - 5; i <= col + 5; i++) {
      const p = j * N + i
      const r = (x - i) ** 2 + (y - j) ** 2
      ray[p] += .9 * v * Math.exp(-r / (1.45 * 1.45))
      m.head[p] += 1.60 * v * Math.exp(-r / (1.04 * 1.04))
      m.glow[p] += v * Math.exp(-r / (2.12 * 2.12))
    }
  }
}

function traffic() {
  const x = new Float32Array(segments + 1), y = new Float32Array(segments + 1), z = new Float32Array(segments + 1)
  const kernel = new Float32Array(30)
  return function exchange(m, path, t, send, wait, back, boost, c, s) {
    const {line, dots, distance, length} = path
    const end = send + wait + back
    for (let i = 0, j = 0; i <= segments; i++, j += 3) {
      const q = s * line[j] + c * line[j + 2]
      x[i] = R * (c * line[j] - s * line[j + 2])
      y[i] = R * (st * q - ct * line[j + 1])
      z[i] = ct * q + st * line[j + 1]
    }
    const tick = Math.exp(-(((t - end) / 5.6) ** 2)) * boost
    mark(m, true, x[0], y[0], z[0], tick, smooth(-10, -1, t) * smooth(end + 19, end + 4, t))
    if (t <= 0 || t > end) return
    const hit = smooth(send - 6, send + 3, t) * smooth(send + wait + 13, send + wait + 2, t)
    const site = smooth(send - 6, send, t) * smooth(end - 1, send + wait + back * .67, t)
    mark(m, false, x[segments], y[segments], z[segments], hit, site)

    const pos = length * (tween(t / send) - tween((t - send - wait) / back))
    const amount = smooth(0, 6, t) * smooth(end, end - 5, t)
    const out = t < send, ray = out ? m.request : m.reply
    const turn = out ? smooth(send, send - 6, t) : smooth(send + wait, send + wait + 6, t)
    const tail = out ? 0 : .23 * turn * smooth(end + 2, end - 14, t)
    const span = Math.min(34, length * .62)
    let head = 0
    for (let i = 0; i <= segments; i++) {
      const d = pos - distance[i]
      if (d > 0) head = i
      const delta = out ? d : -d
      const dash = dots[i] * smooth(-1, 1, d) * amount / .67
      const core = smooth(-1.3, .5, delta) * smooth(span, 6.5, delta) * turn * amount / .94
      const trail = tail * smooth(.6, 4, delta) / .69
      if (dash + core + trail === 0) continue
      const vis = visible(x[i], y[i], z[i])
      if (!vis) continue
      const l = i ? i - 1 : i, r = i < segments ? i + 1 : i
      const speed = Math.sqrt((x[r] - x[l]) ** 2 + (y[r] - y[l]) ** 2) / (r - l)
      const power = vis * speed / 1.77245
      const a = x[i] + center, b = y[i] + center
      const col = Math.round(a) - 2, row = Math.round(b) - 2
      for (let k = 0; k < 5; k++) {
        const u = (a - col - k) ** 2, v = (b - row - k) ** 2
        if (dash) {
          kernel[k] = Math.exp(-u / (.67 * .67))
          kernel[k + 5] = Math.exp(-v / (.67 * .67)) * dash * power
        }
        if (core) {
          kernel[k + 10] = Math.exp(-u / (.94 * .94))
          kernel[k + 15] = Math.exp(-v / (.94 * .94)) * core * power
        }
        if (trail) {
          kernel[k + 20] = Math.exp(-u / (.69 * .69))
          kernel[k + 25] = Math.exp(-v / (.69 * .69)) * trail * power
        }
      }
      for (let j = 0; j < 5; j++) {
        let p = (row + j) * N + col
        for (let k = 0; k < 5; k++, p++) {
          if (dash) m.dots[p] += kernel[k] * kernel[j + 5]
          if (core) ray[p] += kernel[k + 10] * kernel[j + 15]
          if (trail) ray[p] += kernel[k + 20] * kernel[j + 25]
        }
      }
    }
    if (turn) {
      const u = (pos - distance[head]) / (distance[head + 1] - distance[head])
      const a = x[head] + u * (x[head + 1] - x[head])
      const b = y[head] + u * (y[head + 1] - y[head])
      const depth = z[head] + u * (z[head + 1] - z[head])
      comet(m, ray, a + center, b + center, turn * amount * visible(a, b, depth))
    }
  }
}

function blur(width, gain, temp) {
  const radius = Math.floor(width * 2.8)
  const w = new Float32Array(radius + 1)
  let sum = 0
  for (let k = 0; k <= radius; k++) {
    w[k] = Math.exp(-((k / (width * 1.414)) ** 2))
    sum += w[k] * (k ? 2 : 1)
  }
  for (let k = 0; k <= radius; k++) w[k] /= sum
  const [w0, w1, w2] = w
  function pass(src, dst, factor, add) {
    for (let y = radius; y < N - radius; y++) {
      const start = y * N
      let left = 0, right = N - 1
      while (left < N && !src[start + left]) left++
      if (left === N) continue
      while (!src[start + right]) right--
      left = Math.max(radius, left - radius)
      right = Math.min(N - 1 - radius, right + radius)
      let i = start + left, j = y + left * N
      for (let x = left; x <= right; x++, i++, j += N) {
        let v = src[i] * w0 + (src[i - 1] + src[i + 1]) * w1 + (src[i - 2] + src[i + 2]) * w2
        for (let k = 3; k <= radius; k++) v += (src[i - k] + src[i + k]) * w[k]
        dst[j] = (add ? dst[j] : 0) + v * factor
      }
    }
  }
  return (src, dst, add = false) => {
    temp.fill(0)
    pass(src, temp, 1, false)
    pass(temp, dst, gain, add)
  }
}

function pack(r, g, b, fade) {
  const a = Math.min(1, 1 - fade + Math.max(r, g, b) / 216)
  const scale = a ? 1 / a : 0, bg = 1 - (1 - fade) * scale
  const red = Math.min(255, r * scale + bg * 26 + .5)
  const lime = Math.min(255, g * scale + bg * 10 + .5)
  const blue = Math.min(255, b * scale + bg * 36 + .5)
  return (a * 255 + .5) << 24 | blue << 16 | lime << 8 | red
}

function phosphor() {
  const temp = field(), base = field(), soft = field(), warm = field(), cool = field(), ember = field()
  const cut = blur(.91, 3.25, temp)
  const narrow = blur(.83, .129 * .34, temp), middle = blur(2.08, .052 * .34, temp)
  const wide = blur(4.12, .018 * .34, temp)
  const sparks = blur(.92, .40 * .34, temp), trails = blur(1.02, .24 * .34, temp)
  const mask = new Float32Array(6), grain = new Float32Array(6)
  const palette = new Uint32Array(8192 * 16)
  for (let j = 0; j < 8192; j++) {
    const power = j / 4096, green = 245 * (1 - Math.exp(-2.31 * power))
    for (let k = 0; k < 16; k++) {
      const bright = power - k * .001
      const white = bright > .715 ? 1 - Math.exp(-1.02 * (bright - .715)) : 0
      palette[j * 16 + k] = pack(40 * bright + 179 * white, green, 49 * bright + 140 * white, 1)
    }
  }
  const colors = new Uint32Array(6)
  return function tint(pixels, pitch, body, m, weight) {
    for (let i = 0; i < base.length; i++) {
      base[i] = weight * Math.max(m.request[i], m.reply[i], m.dots[i])
      ember[i] = weight * m.glow[i]
    }
    cut(base, base)
    sparks(ember, ember)
    for (let i = 0; i < base.length; i++) {
      const open = 1 - m.shade[i] * weight
      base[i] = body[i] * (1 - .91 * clip(base[i])) * open
      const peach = clip(m.request[i] * weight * 1.86) * open
      const mint = clip(m.reply[i] * weight * 1.77) * open
      const path = clip(m.dots[i] * weight * 1.63) * open * (1 - clip(peach + mint))
      warm[i] = m.request[i] * weight + path * .20
      cool[i] = m.reply[i] * weight
      m.request[i] = peach
      m.reply[i] = mint
      m.dots[i] = path
      m.head[i] = clip(m.head[i] * weight) * open
    }
    soft.fill(0)
    narrow(base, soft)
    middle(base, soft, true)
    wide(base, soft, true)
    trails(warm, warm)
    trails(cool, cool)
    const size = N * pitch, midRow = Math.ceil(pitch / 2)
    mask[0] = pitch === 3 ? .91 : .896
    mask[1] = 1
    mask[2] = pitch === 2 ? .34 : 0
    mask[3] = .18 * .91
    mask[4] = .18
    mask[5] = .18 * .18
    for (let k = 0; k < 6; k++) grain[k] = mask[k] ** .40
    pixels.fill(0)
    for (let i = 0; i < base.length; i++) {
      const peach = m.request[i], mint = m.reply[i], path = m.dots[i], point = m.head[i]
      const diamond = m.diamond[i] * weight, chip = clip(m.chip[i] * weight)
      const alpha = (peach + mint + path) * (1 - point) + point
      const cover = clip(alpha + 2 * diamond + chip)
      if (base[i] + soft[i] + ember[i] + warm[i] + cool[i] + cover < .0005) continue
      const diffuse = soft[i]
      const count = pitch === 3 ? 6 : 3
      if (cover + warm[i] + cool[i] + ember[i] < .0001) {
        const j = Math.min(15, (diffuse * 200 + .5) | 0)
        for (let k = 0; k < count; k++) {
          const power = base[i] * mask[k] + .71 * diffuse
          colors[k] = palette[(((power * 4096 + .5) | 0) << 4) + j]
        }
      } else {
        const di = clip(diamond * 2), hot = clip((diamond - .6) * 2.5)
        const dotR = chip * 247 + di * 47 + hot * 208
        const dotG = (chip + di) * 255
        const dotB = chip * 214 + di * 142 + hot * 113
        const rayR = (peach * 255 + mint * 65 + path * 255) * (1 - point) + 255 * point
        const rayG = (peach * 147 + mint * 255 + path * 171) * (1 - point) + 255 * point
        const rayB = (peach * 92 + mint * 176 + path * 131) * (1 - point) + 255 * point
        const shineR = warm[i] * 255 + cool[i] * 65 + ember[i] * 247
        const shineG = warm[i] * 147 + cool[i] * 255 + ember[i] * 255
        const shineB = warm[i] * 92 + cool[i] * 176 + ember[i] * 214
        for (let k = 0; k < count; k++) {
          const main = base[i] * mask[k], bright = main + .51 * diffuse
          const green = 1 - Math.exp(-2.31 * (main + .71 * diffuse))
          const white = bright > .715 ? 1 - Math.exp(-1.02 * (bright - .715)) : 0
          const gain = .88 + .12 * mask[k], fade = 1 - cover * grain[k]
          const r = (40 * bright + 179 * white) * fade + rayR * gain + dotR * grain[k] + shineR
          const g = 245 * green * fade + rayG * gain + dotG * grain[k] + shineG
          const b = (49 * bright + 140 * white) * fade + rayB * gain + dotB * grain[k] + shineB
          colors[k] = pack(r, g, b, fade)
        }
      }
      const p = (Math.floor(i / N) * size + i % N) * pitch
      if (pitch === 3) {
        pixels[p] = pixels[p + 1] = colors[0]
        pixels[p + 2] = colors[3]
        pixels[p + size] = pixels[p + size + 1] = colors[1]
        pixels[p + size + 2] = pixels[p + 2 * size] = pixels[p + 2 * size + 1] = colors[4]
        pixels[p + 2 * size + 2] = colors[5]
      } else if (pitch === 1) {
        pixels[p] = colors[1]
      } else {
        const mid = p + midRow * size, end = p + (pitch - 1) * size
        for (let col = 0; col < pitch - 1; col++) {
          pixels[p + col] = colors[0]
          pixels[mid + col] = colors[1]
          pixels[end + col] = colors[2]
        }
        pixels[p + pitch - 1] = pixels[mid + pitch - 1] = pixels[end + pitch - 1] = colors[2]
      }
    }
    if (pitch > 3) {
      for (let start = 0; start < pixels.length; start += pitch * size) {
        for (let row = 1; row < pitch - 1; row++) {
          if (row === midRow) continue
          const from = start + (row < midRow ? 0 : midRow) * size
          pixels.copyWithin(start + row * size, from, from + size)
        }
      }
    }
  }
}

function renderer() {
  const terrain = surface(), exchange = traffic(), tint = phosphor()
  const routes = score.map(route), alternatives = throws.map(route)
  const body = field(), m = fieldSet(), second = fieldSet()

  function departure(index, state, t) {
    const {angle, frame, speed} = state
    const offset = angle - azimuth(frame)
    const extra = speed - (azimuth(frame + .5) - azimuth(frame - .5))
    const alt = index - 4
    if (alt >= 0 && alt < alternatives.length && extra > .04) {
      const error = offset - throws[alt][0]
      if (Math.abs(error - 360 * Math.round(error / 360)) < 32) return alternatives[alt]
    }
    const predicted = offset + extra * (state.events[index].send * .72 - t)
    const turn = predicted - 360 * Math.round(predicted / 360)
    if (Math.abs(turn) < 5) return routes[index]
    const phase = score[index][0] + turn * 4
    let best = index, error = Infinity
    for (let i = 0; i < score.length; i++) {
      const d = Math.abs(score[i][0] - phase)
      const distance = Math.min(d, loop - d)
      if (distance < error) {
        let busy = false
        for (let j = 0; j < state.events.length; j++) {
          const event = state.events[j]
          if (j !== index && event.path === routes[i] && frame < event.start + event.duration + 19) {
            busy = true
            break
          }
        }
        if (busy) continue
        best = i
        error = distance
      }
    }
    return routes[best]
  }

  function draw(pixels, pitch, state) {
    const {frame, angle, speed, events} = state
    const spin = Math.abs(speed) > .3
    const width = spin ? Math.SQRT1_2 * (.32 + .11 * smooth(.25, 1.9, Math.abs(speed))) : .275
    const light = .57 + .43 * smooth(0, 46, frame)
    body.fill(0)
    if (!spin) terrain(body, angle, light, -1)
    for (let n = 0; n < 2; n++) {
      const sample = n ? second : m
      const dt = n ? width : -width
      const phi = angle + speed * dt
      if (spin) terrain(body, phi, light / 2, n)
      const c = Math.cos(phi * rad), s = Math.sin(phi * rad)
      clear(sample)
      for (let i = 0; i < events.length; i++) {
        const event = events[i]
        const start = event.slot + loop * Math.floor((frame + dt + 10 - event.slot) / loop)
        const t = frame + dt - start
        if (start < 0 || t >= event.duration + 19) continue
        if (event.start !== start) {
          event.start = start
          event.path = departure(i, state, t)
        }
        exchange(sample, event.path, t, event.send, event.wait, event.back,
          start + event.duration === event.pulse ? 1.68 : 1, c, s)
      }
    }
    for (let i = 0; i < N * N; i++) {
      m.request[i] += second.request[i]
      m.reply[i] += second.reply[i]
      m.dots[i] += second.dots[i]
      m.head[i] += second.head[i]
      m.shade[i] += second.shade[i]
      m.chip[i] += second.chip[i]
      m.diamond[i] += second.diamond[i]
      m.glow[i] += second.glow[i]
    }
    tint(pixels, pitch, body, m, .5)
  }
  return draw
}

function timeline() {
  const events = score.map(([slot, , , , , , , send, wait, back]) => ({
    slot, send, wait, back, duration: send + wait + back, start: -1, pulse: -1, path: null
  }))
  return {frame: 0, angle: -56, speed: 0, events}
}

function copied(state) {
  let after = state.frame
  for (let n = 0; n < 3; n++) {
    let next = Infinity, choice
    for (const event of state.events) {
      const first = event.slot + event.duration
      const hit = first + loop * Math.max(0, Math.ceil((after - first) / loop))
      if (hit < next) {
        next = hit
        choice = event
      }
    }
    choice.pulse = next
    after = next + 1
  }
}

export function createPainter(canvas, ready) {
  const ctx = canvas.getContext('2d')
  const state = timeline(), draw = renderer()
  let image, pixels, pitch, request = 0, previous = 0
  let pointer = null, grip, origin, reach, anchor, lastMove, velocity = 0
  let touchX = 0, touchY = 0, pending = false
  let release = 0, duration = 0, drift = 0, offset = 0

  function coast(frame) {
    if (!duration) return 0
    const t = Math.min(1, (frame - release) / duration)
    return drift * duration * (t - integral(t))
  }

  function paint() {
    draw(pixels, pitch, state)
    ctx.putImageData(image, 0, 0)
  }

  function animate(time) {
    request = requestAnimationFrame(animate)
    if (previous && time > previous) state.frame += (time - previous) * .06
    previous = time
    const frame = state.frame
    if (pointer === null || pending) {
      state.angle = azimuth(frame) + offset + coast(frame)
      state.speed = azimuth(frame + .5) - azimuth(frame - .5) + coast(frame + .5) - coast(frame - .5)
    } else {
      state.speed = time - lastMove < 60 ? velocity : 0
    }
    paint()
  }

  function longitude(x) {
    const t = (x - origin) / reach
    const u = Math.min(.96, Math.max(-.96, t))
    return (Math.asin(u) + (t - u) / .28) / rad
  }

  function grab(event) {
    if (pointer !== null) return
    const rect = event.rect
    const radius = rect.width * R / N
    origin = rect.left + rect.width / 2
    const x = (event.clientX - origin) / radius
    const y = (rect.top + rect.height / 2 - event.clientY) / radius
    const z = Math.sqrt(Math.max(0, 1 - x * x - y * y))
    reach = radius * Math.max(.35, Math.sqrt(x * x + (ct * z - st * y) ** 2))
    anchor = longitude(event.clientX)
    grip = state.angle
    lastMove = event.timeStamp
    velocity = 0
    pending = event.pointerType === 'touch'
    touchX = event.clientX
    touchY = event.clientY
    pointer = event.pointerId
  }

  function move(event) {
    if (pointer !== event.pointerId) return
    if (pending) {
      const dx = Math.abs(event.clientX - touchX)
      if (dx < 5 || dx < Math.abs(event.clientY - touchY)) return
      pending = false
      grip = state.angle
    }
    const value = grip + anchor - longitude(event.clientX)
    if (value === state.angle) return
    const elapsed = event.timeStamp - lastMove
    if (elapsed > 0) {
      const speed = (value - state.angle) / (elapsed * .06)
      velocity += (Math.max(-3, Math.min(3, speed)) - velocity) * (1 - Math.exp(-elapsed / 36))
    }
    state.angle = value
    lastMove = event.timeStamp
  }

  function drop(event) {
    if (pointer === null || (event && pointer !== event.pointerId)) return
    pointer = null
    if (pending) {
      pending = false
      return
    }
    release = state.frame
    offset = state.angle - azimuth(release)
    const age = event && event.type !== 'pointercancel' ? event.timeStamp - lastMove : 500
    drift = velocity * (1 - smooth(48, 150, age)) - .25
    duration = 36 + 252 * smooth(0, 1.90, Math.abs(drift))
    const travel = drift * duration / 2
    const correction = Math.round((offset + travel) / 360) * 360 - offset
    if (Math.abs(travel) > 90 && Math.abs(correction / travel - 1) < .25) {
      if (Math.abs(correction / travel - 1) < .03) drift = 2 * correction / duration
      else duration = 2 * correction / drift
    }
  }

  return event => {
    if (event.timeStamp !== undefined) event.timeStamp -= performance.timeOrigin
    if (event.type === 'pointerdown') grab(event)
    else if (event.type === 'pointermove') move(event)
    else if (event.type === 'pointerup' || event.type === 'pointercancel') drop(event)
    else if (event.type === 'copy') copied(state)
    else if (event.type === 'pause') {
      drop()
      cancelAnimationFrame(request)
      previous = request = 0
    } else if (event.type === 'play') {
      if (event.cell !== pitch) {
        pitch = event.cell
        canvas.width = canvas.height = pitch * N
        image = ctx.createImageData(canvas.width, canvas.height)
        pixels = new Uint32Array(image.data.buffer)
        paint()
        ready()
      }
      if (!request) request = requestAnimationFrame(animate)
    }
  }
}

const score = [
  [8, -61, -9, -106, 38, 0.215, 0.49, 42, 14, 49],
  [35, -75, 48, 11, 24, 0.18, 0.145, 44, 16, 51],
  [66, -61, -9, 21, -5, 0.17, 0.33, 48, 13, 47],
  [109, -6, 15, -57, -22, 0.195, 0.31, 42, 14, 43],
  [141, 22, 48, -75, 48, 0.15, -0.16, 47, 11, 49],
  [176, 24, -12, -54, -7, 0.21, 0.27, 46, 16, 45],
  [223, -6, 15, 35, 8, 0.14, -0.21, 34, 12, 40],
  [251, 22, 48, 74, 36, 0.175, 0.15, 38, 14, 38],
  [290, 24, -12, 13, 25, 0.17, 0.2, 39, 15, 41],
  [331, 75, 31, 27, 1, 0.205, 0.24, 44, 12, 47],
  [352, 22, 48, 88, 57, 0.19, 0.145, 35, 16, 41],
  [399, 25, -13, 80, 22, 0.205, -0.315, 50, 13, 49],
  [435, 45, 55, 110, 48, 0.16, 0.235, 41, 14, 43],
  [459, 70, 37, 18, 17, 0.18, 0.24, 34, 11, 41],
  [504, 106, 28, 67, 58, 0.18, 0.1, 39, 16, 43],
  [544, 90, 59, 126, 55, 0.145, 0.245, 36, 12, 38],
  [575, 79, 22, 143, -27, 0.2, 0.19, 49, 17, 50],
  [612, 106, 28, 56, 55, 0.15, 0.1, 36, 15, 42],
  [656, 124, -26, 90, 29, 0.19, 0.24, 42, 14, 46],
  [681, 119, 43, 80, 54, 0.16, -0.21, 34, 13, 40],
  [718, 74, 22, 143, -27, 0.19, 0.26, 47, 14, 49],
  [762, 119, 43, 144, 66, 0.18, 0.21, 33, 11, 38],
  [795, 124, -26, 97, 27, 0.17, 0.29, 45, 16, 48],
  [821, 143, -27, -121, 57, 0.185, -0.3, 54, 14, 57],
  [857, 119, 43, -149, 65, 0.195, -0.37, 46, 14, 49],
  [888, 143, -27, -113, 37, 0.185, -0.56, 54, 12, 48],
  [925, 148, 65, 110, 28, 0.215, -0.36, 42, 15, 47],
  [972, -121, 57, 143, -27, 0.17, 0.43, 55, 14, 55],
  [1008, -110, 36, 148, 65, 0.185, 0.6, 47, 11, 45],
  [1048, -110, 36, -75, 48, 0.165, -0.11, 39, 16, 43],
  [1078, -149, 65, 150, 65, 0.165, 0.22, 44, 13, 40],
  [1115, -110, 36, -67, -5, 0.17, -0.34, 47, 12, 48],
  [1140, -119, 54, -75, 48, 0.155, 0.22, 37, 13, 38],
  [1189, -110, 36, -149, 65, 0.16, 0.36, 37, 14, 42],
  [1223, -61, -9, -94, 36, 0.19, 0.41, 48, 15, 52],
  [1256, -75, 48, -54, -23, 0.18, 0.18, 44, 14, 45],
  [1303, -114, 50, -90, 35, 0.16, -0.21, 36, 12, 42],
  [1334, -61, -9, -97, 38, 0.205, 0.4, 42, 15, 50],
  [1371, -75, 48, 4, 25, 0.19, 0.18, 47, 14, 48],
  [1412, -55, -23, -1, 12, 0.18, -0.35, 42, 13, 47]
]

const throws = [
  [0, 22, 48, -36, 73, .15, .19],
  [0, 25, -16, 91, 32, .20, -.39],
  [49, 112, 42, -149, 65, .18, -.32],
  [106, 143, -27, -112, 37, .18, -.32],
  [181, -108, 55, -55, -21, .15, .19],
  [249, -70, -3, 26, 16, .21, -.28],
  [278, 22, 48, 73, 46, .16, .24]
]

const coastlines = 'AAAAAAAAAAAAAAisem1j2kx2kR_BVuT_BXuT_RVuT_BXuTNoS6BXSNqC6BXSN4R6BNSN6R7BPw9vh_vZU4RRzBNKaU6RAr17nOvWCYyPUAYyPOCYyPUSpB-p053Vn-q0z9vh_vh-my-miRIyR23inXMSTO4xjRIMOqxjRIyRPeNSTO18p8s5nfm1UkkVNAROPkJPeNChxphM4xrRay5hMoxlhRIy0hvP89MmtMMCRW4hMT-j2M8ti-mh9lhByK9np1V8tUm2VMSWIqhMMSWIqMkhRMWBoMk55vNtk68Ovsq-ctl6nMl2i0kiktykty0vim0ym06BMqv5vNvsq-ctlq_7nUnn506-KPwBtJQBoMxCPgRtBAQpMxyiCOqNB1dtk69ctl6krnUv0puz2ty00yBMsNkW2U8M8dsky2fsmMmsymcOwBYeAjJuxBMBhTIMhNOwBYeIhJuxBMBhTYMhNOwBYeAhJuxBMAhDJMhNVvpn59O3850qsMlv5_U98M19N1uNl2N01O21Om8P0tV2tV28WUVcgZMwRCrMMx8NPVmNu0huN0yky_x1y-jnOm0ytO0nh-k5piZMwRCrMMzMUVO1Xndt7-pkqs68rkO9u61O1up-kh--x-3iqipirhJOSqZMxMUVOVcjBUSYzZmhqipibMxRSrhJmxp2xpirhtMk0x2P0nz-cu3zn15BMV0ZnU9e_t5kV1958N3vM22PksXPwpiObSYTBPwpiONNSqphJxB23xlP00huP-9xvc8njnc8vy8NsvMPYMlM1Wnsp3U3_5v7m6u6sfk2P8nXPYKMO4ZakJ4BjJiRVNMhMLPohJyBPtkp-OtenX3V4BTRMq6hZa5BjJMO45hZK4BjJiRVPMNMJUYKyBPviZ96kptlx83x98yC1vqlXlPtr-pvqursruq3Ml052q-pm6kmx-2hv3h83h98yCNaMhJIiZLiaBWohZKKaiJDiaIVoRjJKIiZDyU-tMPkPuvilc8emd8sh9Nm0x8Pk9hlOk0h8z_l5RNMRRNZQAPMThJqZBK6RTRTNJRAO8CWRhqZB2lMOCWRhqJDyhBWRhqJJ4Ronpu59pt70ruq0r_M1Pt1MkuO89WNMIM-Pkd08xnP0txsvpRIMKbRNMIMKJANChRJBoJIMMZJqZIMaZANBhRZBwJIMKJ5Pm8Wk-WOBhRVA4S6ZIMMVBoP16Wu8Wm-WUplPns6_qkMvdv1p3P3UluMlsMn7X1im3y03iKjDhVqKAtJS6ZzDBs1x-PsXsmM2nM-M0zWPphDBBpNJCPZeICAnZQgKjDBlM1WtXv_7nk5vql5Wm9Wu-WUbMAoBMALRgKNOQoBMILQgKjBQNgBYDSUbMAoBMILRoKjxBAgpevP_87mkp3qu5c09W0-WVpxxRIgpRYDIoKjxBCgpBYBJyajxBIgppMtM1Ov87tk58qt5dm9W2-WV5hxBAwhiNuMmOm8ztkh8ysxdV5xxRIICaBLraPMOQABALYJV5hxBIIQYDLrKPMOgxRR4aBJpKPOOixhJAXLAZV7hxBMOKQXbJJW5hxBM15XlO_NvqPnM_978kp96l5dm8Wm9WU8kxnWu3h_i3Us3xPuj0x0xvhmkh9lxsmx9lh2jSOgZMhBoSAZUMOhZMRQVAZ5hxJMjJMgmkxslhuye86RCMASQILPMKCACIY7hRhBQCAJhSCMAQQ1OnUl7V02W23WUMKCQ6BQIJUMKMAQPACYjSCMASPCCJ5hh_y3U01hckMkM0tM0sMmx2x-xU85hhBPILQpZ5hhBPJLQoJ7hR4BZBCNLPMM4JZBCNJNMN8inhcstMkuMmi_x_phpJXLILNMN4aBIrhpJXLILMMlxP8vMkvMui8x9hhpMVBYhhpMVBJrh526nWvuOv1M3q2p8x91in2qJTSBZrZNQKAJNZSKAbNrRSBJpJDSBYrZNSKILNZSKAZUrBqlP_lOv0M9srte9tz28h0vis0yt0iv1i91iCUSPRRQBJjSUSPTTABYhCUQPRRQBJjCUmhO0-x3X8lZCKALUg5PtX9vq8Xvl5Ntqv5u5_W_96ebUaAYYaCaJUYQIaKCKLUYQIY2i1hvhcuJZUAAIKCaYLUSQYACaJbUAQIKCYIJPAAIICkxlW--ymySCClrvU_-6uNlsp2Nt37uk5_es-O2lPusPk8VsnW-sWWAQIWrMjRCSIbWAAAWpMzRKSYJcQQom505W1858UvVtMt706-7mMtmp3cns71cssP03V2mWssWWCgMshmx1UutynVkty0ymxekW8fklh1M8mj8cmmzCAPDYBMSIC5bWQ4ZALyRKRBfxCAPLaBMSJC5bWili0Vk3ylXk0i8y0xmhuitilytikJQIxCARQSoxZOJKYWIAQSKNOzJQIxSABQSpxZOJKYU4NIASK0i9xuiuX2kzlcUIICSaKKYUACQSaACJUKIASaKKYUAIAKaSAdhCARQQTApLUIAQKYQAdjSABQQTCpLPIIIKKCw25BQRRQQC5RAARBBC5BBBpPQRAwBAN8xduM2j-hsjui1XOIYCKSIOCohJIAAPAY15W3renPtdlV39ys9hn0yBRNnBMRB89yBA7MQQBxRBNnRMBAoBAuPsOuye0j8x9eTxNw1i3fTBAZKRYTBAbKBITBAbKRZTJAZKAYTJAbKQIMKBnP31j_2x0viRBOhCnhRJUzKhRJOhCjRBUzChRIOhCjBBUzChRIOhCbCgmyly8cDJINTIAZCQYMIBonW2mP82VP62pvW99rtfnkMt959X23OmmP-mPmnPsnP22VPKOzCBQSMzBwZWBSgj8VOKOzCBQaOqn616PCBSMxBSBYAiZOCCSRCMxRABYAiZOQKCBSMxRQBYASxRSQKSgZOAKADSMxRCRAAiZOCKABSMxBQQCCgZOSKABSKOCCCAgiJOMCAIQUMzRQQCCiJOSCAAihZNMQg0U81jvOmVkXsmqRQAQMKNSCRSMwhBCAghpi2ti8tyRSIQiKAOCCAghKIOMSASiaAPCCnn61e325vqm79P_3pM0uV-uVP2h2h9yly8U22z3OuW2d0khsbAPCOOBghKWB5RgxBSiaMDo6vOt-p9qs69Un97nf3nM11q0O325vP_15lM00UktV0uV8uVVRCPwxBSBRBoKS6BMOAKaaIVAAPgxJCBTB4CotOv9pk6s5lpsplU_vr-OlW1e9elc_e9clPmlVssV0uV2uVWARCYMKCBTQxCISKgRQKaSaWKAAIOKABRQhTBQKgR_25udl8ptq2r2rs73q9pkxlsinsyusi-syijNs2xuPkP0M2V2Uk_x_dsvj8fk3y-Nk8xtOunhlz-hfWASBVMQKISRKWKAAVMBACCAqxSRKpiBSBRAgshlpy1Om-xvxkhlisytPmtjnP0U8e0e2d0X0Nsx2x0pS6JMVQIICADVAPgpCSBQQZiS-j2i9hmPsvjsP-P2e2e-d2XuNe8NuOOUhlPk0zsP8P0e8e-d-X-WuPOUAQQRAwhKQKACAOUAARRCyhiJSBAAwhyBQBAAwhiBCRBA4hyp2N9m7uPvOnenf9dtcvWlPkuVuvVPMMSACKAQPMOQRIAAAPMMSAKKQAUMOQQKAplpvq8h0ti-tiiBCC4BBRQgiBAQqRARAiiBCC6BBQSgiBAQoRAQA4hBuux8c0-hdme8kxsjmyN2M8V-OPCQqRASB7hBS4BIQR7hBQqBBQBrRQi0z1M-c-UkikphBQIAKNMQSAQ5R4-O90rlXnn5-Nn0p3rnj9miknyuni-n6hBDSdQAQhiBXV_35nenk6e_cnfvctV1qd-9Us_UUCPQQqDAAKUM4BSwdkekfucuVkjc-PmPUCABCAAKRUMIICQBSJiSAIQBAQBgSAImMACAmP-P-yUPiKsN88hkeu8i8z_yvi2y1yXs6hhCCAAAI6RUQCKQKQOiui3P0vjlXkf8XsW-W-V0iXOq_p3PnvrkXlf1XtW9W3VQOMDiJASROqJSQBAyRkV2_x3dk8y9zXeQRNiRhyyni0injnrhxhBUCKxR9W9l6udt8qlMnW9Vvctc2vVs1VPawRgCC1qkh-tysuyhjkj1UmtztXukxvy0iuykiX-zBOMBAIiJOgRRRagJUyRQVlVvW_W1X3ctXusVutV00V20VOgRv052Vlkh9x8xU8jnikyBMMdWBMQROiRdWRMCDPgRdWp9q-6P9qkq_h_syutyBM2P02htUmd0Xmcmic-P-POiRJCMABOgRAQMSLOgRBQMABOCKAgRIpBQBQ-h3h-pBQRBapRQRRIgBQhkz8z-x8hBQQ4BMCKSPpBQB4Bk0Vm0VNAICIPpJABQ4BOAI65X1OtOtj2ty_tyJAByBAPoBCQyW0OuNmrBMISCANRIQIINgBRCIoJCAAAfNgBRSAqBCAAAwJMACIQk3Vs3VOgCQCAgxxJUICCRiyBUACAAMUPgCQCAihik0yk06JUICMBQONMPgCQgBQMON6JUASMAgxphxBUACMIS86BMICUAd9N1V-8VmlWPRASUBhRMMPgBQgCIMQMPgBRgCIMiRNRCS2xPuU-XNgBQIhipBMCCIUyJSRq05v5t6mj-vy20qBMAOIi0ytrBMCOISOMRKOkhmM8nhBMAOAOMCCCQMACQCMCIiCqRQQd3fnlh_vim1iBQwzd8f0lhRAhRCMACMAiRQhRQNCAWAnj10is1qBQwS6RoRQxC4hRNCAWCPSDRh-jvMTRQYIAMaKKSSBQIISJYKAklWmlWDBBaKABDBBqRJovXn-i8uy0vyn0iu0qRAYIIoBAYABqRBaJAqRAYIIoBIYABqRAYIAqBAYIIwRBaoN3MlOnM0kWmmWOCALNMBAOMIYohJIwRAYohBBqRAYohfsO2MNKQAQBNMAAAMANCAIQQOnu69d3268V_f3M1vq9W3U_zk0y10yJSAAACwJiJQAgBwBQAAAKyBQAAA2z3M8kxBQABJIyBgJYABROKCIBRAOKKIABAN2vy8d01i8V8fkNmvykc23xnMNAYAhBoBBBJSpRABIMKMIIINiBALohhBABpROIII__p0XktVmsWu9W89WOAIARNKyBRDJqRROCIAANCwBABBoRAOIABATAOAKIATAOIAIKTKOAIAKTKMoRQxsP0_iRNAAAMoBRBiBNACQMoRBBiBNAKAMoBQAiBNKIQMKACQMAIKAMIAAQMACKQDBh0U8tbAAADRBaAAQLBBYAIADRAYAIADRRYAIADRRYAAALRRYIIADQRYIIADRQYIIADRRYAIALRRZIAADRRZIIAMAa4-y9ui11iBBDPOgBRDPOhBBDPOgJRDzMhBADBgBRDThBBDRgBjZYIMZMDRgBjZYKNYMDBgs8ys8yJjZOVq2pvM1XklXmlXOYMzpSBAyBjZOVIKAOZMzpSRBYA-2zmkhkPs8ZQKALQBYAAQDSBYBKADAAaQKALwZwZAOBODyZwZBOBODzZIDzJILzZIDzJICz0z9TYICThJ78rkM0kX2kXslXmmXMYgKQhBTURIMYgKQhBDUTIDRJYBARDBJYAKRDBIZAILDRJZBAJDRJZAKJDRIZAKLCh8ynTBJCJRAJCJRALKJRAJBJABJBBJIBJIJJIBJIBJJBJIRJKBJKRKSRKQRKSRKSBKSRKSRKQRKSAAAAAAAAAAAAAAAI02zsfJJJZLJJJJZJZJJJZhJh89x89h8lymniuvyuviJrNUNs5XmhJpNWPs5XmhZpNUNs5XmZJtx6hvMbpjqxMbrz6xMbpjqxMrJdWPmZDdUNcbqz6hbDdUNcbo1y6hbTvhqhbN4NWPcb4NUNca6_xsXaojTDdcaqjTNojTDPQTVSDPY9N1d385n9x3nh_3anxMTVanxMN4B7MmZ4B6M0W-2xs9RnBPQnBPQnRVS3V4B6OOVQ3hpS6OOVQ3xpC6zpS6jpC6zpC7lMt9r2dvmP0tM0kXMgNVOVw88ik9iBs5ipCdgBspypSdYgNXOVubgNVOVYgNXMVYgNVOVIw82KABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABIABA'

if (typeof document === 'undefined') {
  self.onmessage = ({data}) => {
    const dispatch = createPainter(data, () => self.postMessage('painted'))
    self.onmessage = ({data}) => dispatch(data)
  }
  self.postMessage(typeof requestAnimationFrame === 'function' ? 'ready' : 'fallback')
}
