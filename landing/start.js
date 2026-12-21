const start = document.querySelector('.start-btn');
const menu = document.querySelector('#start-menu');
const entries = [...menu.querySelectorAll('button,a')];
const preview = menu.querySelector('canvas');
const flight = document.querySelector('.flight');
const drive = flight.querySelector('.window');
const nav = document.querySelector('nav');
const navSlot = document.createElement('div');
navSlot.className = 'nav-slot';
const screen = flight.querySelector('canvas');
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const { sin, cos, abs, floor, min, max } = Math;
let distance = 0, x = 0, y = 0, targetX = 0, targetY = 0;
let frame, previous;
let previewVisible = false;
let progress = 0, returning = false;
let origin;

const mark = flight.querySelector('.scene-logo span');
const title = flight.querySelector('.window-title');

function gate(ctx, mid, horizon, elevation, unit, row, opening) {
    const left = mid - unit * 1.68, right = mid + unit * 1.68;
    const base = horizon + elevation;
    const gradient = ctx.createLinearGradient(left, 0, right, 0);
    gradient.addColorStop(0, '#38ebff');
    gradient.addColorStop(.5, '#9d73ff');
    gradient.addColorStop(1, '#ff53c8');
    ctx.beginPath();
    ctx.moveTo(left, base);
    ctx.lineTo(left, horizon - elevation * .46);
    ctx.lineTo(mid - unit, horizon - elevation);
    ctx.lineTo(mid + unit, horizon - elevation);
    ctx.lineTo(right, horizon - elevation * .46);
    ctx.lineTo(right, base);
    ctx.globalAlpha = min(1, unit * .026) * opening;
    ctx.strokeStyle = '#190839';
    ctx.lineWidth = max(1, unit * .085);
    ctx.stroke();
    ctx.lineWidth = max(.8, unit * .049);
    ctx.strokeStyle = gradient;
    ctx.stroke();
    ctx.lineWidth = max(.5, unit * .018);
    ctx.strokeStyle = '#fff';
    ctx.setLineDash([unit * .28,unit * .48]);
    ctx.lineDashOffset = unit * (distance - row);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
}

function landscape(canvas, opening) {
    const ctx = canvas.getContext('2d', { alpha: false });
    const w = preview.width + (canvas.width - preview.width) * opening;
    const h = preview.height + (canvas.height - preview.height) * opening;
    ctx.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0);
    const horizon = h * (.52 + y * .12);
    const center = w * (.5 + x * .14);
    const scale = min(w * .85, h);
    const sun = scale * .205;
    const sky = ctx.createLinearGradient(0, 0, 0, horizon);
    ['#080830','#431477','#b3258a','#ff775a'].forEach((color, i) => sky.addColorStop(i / 3, color));
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, w, h);
    for (let i = 1; i < 106 + 134 * opening; i++) {
        const depth = (i * .618 - distance * .012) % 1;
        const r = scale * (.09 + (depth < 0 ? depth + 1 : depth) ** 2);
        const sx = floor(center + r * sin(i * 13));
        const sy = floor(horizon - r * abs(cos(i * 13)));
        ctx.fillStyle = i % 4 ? '#e0bafa' : '#fff8cd';
        ctx.fillRect(sx, sy, 1, 1);
        if (i % 13 === 0) {
            ctx.fillRect(sx - 1, sy, 3, 1);
            ctx.fillRect(sx, sy - 1, 1, 3);
        }
    }
    const cy = horizon - sun * .8;
    const glow = ctx.createRadialGradient(center, cy, sun * .7, center, cy, 2.2 * sun);
    glow.addColorStop(0, '#ff9555db');
    glow.addColorStop(1, '#ff377800');
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, w, horizon);
    const disc = ctx.createLinearGradient(0, cy - sun, 0, cy + sun);
    disc.addColorStop(0, '#fffca8');
    disc.addColorStop(.5, '#ffaf51');
    disc.addColorStop(1, '#ff416d');
    ctx.fillStyle = disc;
    for (let j = -floor(sun); j < sun; j++) {
        const t = j / sun;
        if (t > -.25 && (t + .25) % .16 < .052 + .05 * t) continue;
        const width = floor(Math.sqrt(sun * sun - j * j));
        ctx.fillRect(floor(center) - width, floor(cy) + j, width * 2, 1);
    }
    for (let layer = 0; layer < 2; layer++) {
        ctx.fillStyle = layer ? '#441360' : '#952063';
        ctx.beginPath();
        ctx.moveTo(0, h);
        for (let j = 0; j <= w + 3; j += 3) {
            const u = (j - center) / scale;
            const t = u * 11 + layer * 17 + distance * .018;
            const ridge = .1 + .05 * sin(t) + .036 * cos(t * 3) + .012 * sin(t * 13);
            ctx.lineTo(j, horizon - scale * min(1, abs(u) * 4) * ridge);
        }
        ctx.lineTo(w, h);
        ctx.fill();
    }
    const road = t => 1.35 * sin(t * .15) + .8 * sin(t * .29);
    const camera = road(distance) + x * 1.6;
    let far, farWidth;
    for (let row = floor(distance) + 35; row > distance + .3; row--) {
        const z = row - distance;
        const unit = scale * .86 / z;
        const elevation = max(1.25 * unit, h * .86 / z);
        const mid = center + unit * (road(row) - camera);
        const near = [];
        for (let i = -12; i <= 12; i++) {
            const k = abs(i);
            const peak = max(0, k - 2) * (.42 + .21 * sin(i * 3.8 + row * .37) + .14 * cos(i + row * .63));
            near.push([mid + unit * i * .84, horizon + elevation - peak * unit]);
        }
        if (far) {
            ctx.lineWidth = .65;
            ctx.strokeStyle = z > 19 ? '#8540aa' : z > 10 ? '#6554c4' : '#35d6da';
            for (let i = 0; i < near.length - 1; i++) {
                if (near[i][0] > w && far[i][0] > w || near[i + 1][0] < 0 && far[i + 1][0] < 0) continue;
                const roadbed = i >= 10 && i < 14;
                ctx.fillStyle = roadbed ? '#180f40' : (row + i) % 2 ? '#261158' : '#311765';
                ctx.beginPath();
                ctx.moveTo(...near[i]);
                ctx.lineTo(...far[i]);
                ctx.lineTo(...far[i + 1]);
                ctx.lineTo(...near[i + 1]);
                ctx.closePath();
                ctx.fill();
                ctx.stroke();
            }
            for (const i of [10, 12, 14]) {
                if (i === 12 && row % 3) continue;
                ctx.fillStyle = i === 12 ? '#ffda9c' : '#ff68ce';
                const width = max(.5, unit * .025);
                ctx.beginPath();
                ctx.moveTo(far[i][0] - farWidth, far[i][1]);
                ctx.lineTo(far[i][0] + farWidth, far[i][1]);
                ctx.lineTo(near[i][0] + width, near[i][1]);
                ctx.lineTo(near[i][0] - width, near[i][1]);
                ctx.fill();
            }
        }
        if (opening && row % 16 === 0) gate(ctx, mid, horizon, elevation, unit, row, opening);
        farWidth = max(.5, unit * .025);
        far = near;
    }
    ctx.fillStyle = '#05052930';
    for (let j = 1; j < h; j += 2) ctx.fillRect(0, j, w, 1);
}

function frameDrive(amount) {
    const left = origin.x * (1 - amount);
    const top = origin.y * (1 - amount);
    const sx = amount + (1 - amount) * origin.sx;
    const sy = amount + (1 - amount) * origin.sy;
    drive.style.transform = amount === 1 ? '' : `translate(${left}px,${top}px) scale(${sx},${sy})`;
    title.style.opacity = min(1, amount * 2);
    mark.style.opacity = max(0, (amount - .48) / .52);
    if (amount === 1) flight.classList.add('cruising');
}

function draw(time) {
    const dt = min((time - previous) / 1000 || 0, .06);
    previous = time;
    distance += dt * 5;
    const ease = reduced.matches ? 1 : 1 - Math.exp(-dt * 5);
    x += (targetX - x) * ease;
    y += (targetY - y) * ease;
    let amount = progress;
    if (flight.open && (progress < 1 || returning)) {
        progress = reduced.matches ? Number(!returning) : max(0, min(1, progress + dt / (returning ? -.5 : .76)));
        if (returning && !progress) {
            landscape(preview, 0);
            navSlot.replaceWith(nav);
            for (const link of nav.querySelectorAll('a')) link.inert = false;
            flight.close();
            return;
        }
        amount = (1 - cos(progress * Math.PI)) / 2;
        frameDrive(amount);
    }
    landscape(flight.open ? screen : preview, amount);
    if (!reduced.matches && (flight.open || previewVisible)) frame = requestAnimationFrame(draw);
}

function refresh() {
    cancelAnimationFrame(frame);
    previous = undefined;
    if (document.hidden || (menu.hidden && !flight.open)) return;
    const canvas = flight.open ? screen : preview;
    const pixel = max(1, Math.ceil(canvas.clientWidth / 540));
    canvas.width = Math.max(1, Math.round(canvas.clientWidth / pixel));
    canvas.height = Math.max(1, Math.round(canvas.clientHeight / pixel));
    if (flight.open) {
        drive.style.transform = '';
        const from = preview.getBoundingClientRect();
        const to = screen.getBoundingClientRect();
        origin = {
            x: from.left + preview.clientLeft - to.left,
            y: from.top + preview.clientTop - to.top,
            sx: preview.clientWidth / to.width,
            sy: preview.clientHeight / to.height
        };
        drive.style.transformOrigin = screen.offsetLeft + 'px ' + screen.offsetTop + 'px';
    }
    draw(performance.now());
}

function toggle(open, focus = 0) {
    start.setAttribute('aria-expanded', open);
    menu.hidden = !open;
    targetX = targetY = 0;
    if (open && !mark.childElementCount) {
        mark.replaceChildren(...[...mark.textContent].map((char, i) => {
            const letter = document.createElement('span');
            letter.className = 'chrome';
            letter.style.animationDelay = -i * .23 + 's';
            letter.textContent = char;
            return letter;
        }));
    }
    if (open) entries.at(focus).focus();
    refresh();
}

start.addEventListener('click', () => toggle(menu.hidden));
start.addEventListener('keydown', event => {
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        event.preventDefault();
        toggle(true, event.key === 'ArrowUp' ? -1 : 0);
    }
});
menu.addEventListener('keydown', event => {
    const index = entries.indexOf(document.activeElement);
    const move = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: -1 }[event.key];
    if (move !== undefined) {
        event.preventDefault();
        entries.at(move % entries.length).focus();
    } else if (event.key === ' ' && event.target.matches('a')) {
        event.preventDefault();
        event.target.click();
    }
});
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !menu.hidden && !flight.open) {
        toggle(false);
        start.focus({ preventScroll: true });
    }
});
function dismiss(event) {
    if (!menu.hidden && !flight.open && !start.contains(event.target) && !menu.contains(event.target)) toggle(false);
}
document.addEventListener('pointerdown', dismiss);
document.addEventListener('focusin', dismiss);
menu.addEventListener('click', event => {
    if (event.target.closest('a')) toggle(false);
});
menu.querySelector('.preview').addEventListener('click', () => {
    nav.replaceWith(navSlot);
    flight.append(nav);
    for (const link of nav.querySelectorAll('a')) link.inert = true;
    flight.showModal();
    refresh();
});
function returnToMenu() {
    if (returning) return;
    returning = true;
    targetX = targetY = 0;
    flight.classList.remove('cruising');
    flight.classList.add('returning');
    if (reduced.matches) refresh();
}
flight.querySelector('.win-ctrl').addEventListener('click', returnToMenu);
flight.addEventListener('cancel', event => {
    event.preventDefault();
    returnToMenu();
});
flight.addEventListener('click', event => {
    if (event.target === flight || event.target === nav) returnToMenu();
});
flight.addEventListener('close', () => {
    returning = false;
    progress = 0;
    flight.classList.remove('returning');
    entries[0].focus({ preventScroll: true });
    refresh();
});
function steer(horizontal, vertical) {
    targetX = max(-1, min(1, horizontal));
    targetY = max(-1, min(1, vertical));
    if (reduced.matches) refresh();
}
function point(event) {
    if (returning || progress < 1) return;
    const box = screen.getBoundingClientRect();
    steer((event.clientX - box.left) * 2 / box.width - 1, (event.clientY - box.top) * 2 / box.height - 1);
}
screen.addEventListener('pointerdown', point);
screen.addEventListener('pointermove', point);
flight.addEventListener('keydown', event => {
    const delta = { ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1] }[event.key];
    if (!delta) return;
    event.preventDefault();
    steer(targetX + delta[0] * .2, targetY + delta[1] * .2);
});
new IntersectionObserver(entries => {
    previewVisible = entries.at(-1).isIntersecting;
    if (!menu.hidden) refresh();
}).observe(preview);
document.addEventListener('visibilitychange', refresh);
reduced.addEventListener('change', refresh);
window.addEventListener('resize', refresh);
