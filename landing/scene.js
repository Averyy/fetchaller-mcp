import { painter } from './canvas.js';

const hero = document.querySelector('.hero-screen');
const globe = hero.querySelector('.hero-globe');
const orbit = hero.querySelector('.orbit');
const dialog = document.querySelector('.flight');
const music = document.querySelector('.music');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const visible = new Set();
const { sin, PI, floor } = Math;
let drawOrbit, geometry, last, frame, time = 0;
let flash = !reduced.matches && hero.querySelector('.copy-btn.copied') ? 0 : -2;

function sizeOrbit() {
    const tagline = hero.querySelector('.hero-tagline');
    const stacked = globe.offsetWidth < 250;
    geometry = {
        scale: Math.min(1.5, devicePixelRatio),
        width: hero.clientWidth,
        top: stacked ? tagline.offsetTop + tagline.offsetHeight : 0,
        bottom: orbit.clientHeight,
        cx: globe.offsetLeft + globe.offsetWidth / 2,
        cy: globe.offsetTop + globe.offsetHeight / 2,
        radius: globe.offsetWidth * .415
    };
    paintOrbit();
}

function paintOrbit() {
    if (!drawOrbit) return;
    drawOrbit({ geometry, time, flash });
    geometry = null;
}

painter(orbit, './orbit.js', null, !reduced.matches).then(draw => {
    drawOrbit = draw;
    sizeOrbit();
});

function marquee(box) {
    const name = document.getElementById('flight-title').textContent;
    const words = name + '   ***   ' + document.querySelector('.specs').textContent + '   ***   ';
    let spacing, amplitude, center, elapsed = 0;
    function resize() {
        if (!box.clientWidth) return;
        box.replaceChildren(document.createElement('span'));
        const size = parseFloat(getComputedStyle(box.firstChild).fontSize);
        spacing = size * .72;
        amplitude = (box.clientHeight - size) * .32;
        const capacity = box.clientWidth / spacing;
        center = (capacity - name.length) / 2;
        while (box.children.length < capacity + 1) box.append(document.createElement('span'));
        draw();
    }
    function draw(delta = 0) {
        elapsed += delta;
        const still = reduced.matches;
        const shift = still ? 0 : elapsed * 7;
        const first = floor(shift);
        for (let n = 0; n < box.children.length; n++) {
            const glyph = box.children[(first + n) % box.children.length];
            const letter = still ? name.charAt(n) : words[(first + n) % words.length];
            if (glyph.textContent !== letter) glyph.textContent = letter;
            if (!letter || letter === ' ') continue;
            const x = still ? n + center : n + first - shift;
            const rise = sin(x * .28 + elapsed * 2);
            glyph.style.transform = 'translate(' + (x * spacing).toFixed(2) + 'px,calc(-50% + ' + (amplitude * rise).toFixed(2) + 'px))';
            glyph.style.color = rise > .25 ? '#ff9bf3' : '#95fcff';
        }
    }
    new ResizeObserver(resize).observe(box);
    reduced.addEventListener('change', resize);
    return draw;
}
const strip = document.querySelector('.marquee');
const drawStrip = marquee(strip);

async function compose(context) {
    const rate = 24000, tick = 2880;
    const score = context.createBuffer(1, tick * 256, rate);
    const mix = score.getChannelData(0);
    const roots = [38,34,41,36,38,34,31,33];
    const tune = [
        [74,77,81,84,81,77,76,72], [74,77,82,81,77,74,72,69],
        [72,76,77,81,84,81,79,77], [76,72,67,72,76,79,81,72],
        [74,77,81,86,84,81,77,76], [77,82,81,77,74,70,74,77],
        [79,77,74,70,67,70,74,77], [76,73,69,76,81,76,73,69]
    ];
    const hz = note => 440 * 2 ** ((note - 69) / 12);
    let noise = 1;
    for (let row = 0; row < 256; row++) {
        if (row % 4 === 0) await new Promise(resolve => setTimeout(resolve, 0));
        const bar = floor(row / 16) % 8;
        const root = roots[bar];
        const chord = [0, [0,4,6].includes(bar) ? 3 : 4, 7, 12];
        const bass = hz(root + (row % 4 === 2 ? 12 : 0));
        const arp = hz(root + 24 + chord[row % 4]);
        const lead = hz(tune[bar][floor(row / 2) % 8]);
        for (let i = 0; i < tick; i++) {
            const index = row * tick + i;
            const t = i / rate, beat = (i + row % 4 * tick) / rate;
            const p = t + row % 2 * tick / rate;
            const env = Math.min(1, i / 60, (tick - i) / 120);
            const phrase = Math.min(1, p * 250, (.24 - p) * 18);
            const kick = .17 * sin(2 * PI * (52 * beat + 3 * (1 - Math.exp(-50 * beat)))) * Math.exp(-18 * beat);
            noise = noise * 16807 % 2147483647;
            const hat = (noise / 1073741824 - 1) * (row % 8 === 4 ? .13 : .038) * Math.exp(-t * (row % 8 === 4 ? 21 : 70));
            const chip = (p * lead % 1 < .32 + .1 * sin(index / rate * 4) ? .065 : -.04) * phrase;
            const notes = (.09 * (1 - 4 * Math.abs(t * bass % 1 - .5)) +
                .04 * (2 * (t * arp % 1) - 1) * Math.exp(-11 * t)) * env;
            const melody = chip * (row < 128 ? .85 : 1.1);
            mix[index] += notes + melody + kick + hat;
            mix[(index + 3 * tick) % mix.length] += melody * .32;
        }
    }
    const source = context.createBufferSource();
    source.buffer = score;
    source.loop = true;
    source.connect(context.destination);
    source.start();
}

let audio;
function syncSound() {
    if (!audio) return;
    if (!document.hidden && music.getAttribute('aria-pressed') === 'true') audio.resume();
    else audio.suspend();
}
function setMusic(on) {
    music.setAttribute('aria-pressed', on);
    syncSound();
}
music.addEventListener('click', () => {
    if (!audio) {
        audio = new AudioContext();
        compose(audio);
    }
    setMusic(music.getAttribute('aria-pressed') !== 'true');
});
window.addEventListener('pagehide', () => setMusic(false));
document.addEventListener('visibilitychange', syncSound);

function render(now) {
    const delta = last ? Math.max(0, Math.min(.06, (now - last) / 1000)) : 0;
    last = now;
    let active = false;
    if (!dialog.open && visible.has(hero) && !hero.inert) {
        time += delta;
        paintOrbit();
        active = true;
    }
    if (!dialog.open && visible.has(strip)) {
        drawStrip(delta);
        active = true;
    }
    if (active && !reduced.matches) frame = requestAnimationFrame(render);
}

function update() {
    cancelAnimationFrame(frame);
    last = 0;
    if (!document.hidden) render(performance.now());
}
const view = new IntersectionObserver(entries => {
    for (const entry of entries) {
        if (entry.isIntersecting) visible.add(entry.target);
        else visible.delete(entry.target);
    }
    update();
}, { rootMargin: '-51px 0px -44px' });
view.observe(hero);
view.observe(strip);
const orbitSize = new ResizeObserver(sizeOrbit);
orbitSize.observe(globe);
orbitSize.observe(hero);
new MutationObserver(update).observe(dialog, { attributeFilter: ['open'] });
new MutationObserver(update).observe(hero, { attributeFilter: ['inert'] });
document.addEventListener('fetchaller:copied', () => { if (!reduced.matches) flash = time; });
document.addEventListener('visibilitychange', update);
reduced.addEventListener('change', update);
