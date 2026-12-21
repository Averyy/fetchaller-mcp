const scene = document.querySelector('.night');
const road = scene.querySelector('.road');
const [sky, hills, peaks] = scene.querySelectorAll('canvas');
const { sin, cos, exp, min, max, round, floor } = Math;

function gradient(ctx, x, y, endX, endY, stops) {
    const paint = ctx.createLinearGradient(x, y, endX, endY);
    for (const [stop, color] of stops) paint.addColorStop(stop, color);
    return paint;
}

function line(ctx, x, y, endX, endY, color, width = 1) {
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(endX, endY);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
}

function glow(ctx, x, y, radius, color) {
    const paint = ctx.createRadialGradient(x, y, 0, x, y, radius);
    paint.addColorStop(0, color);
    paint.addColorStop(1, 'transparent');
    ctx.fillStyle = paint;
    ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
}

function ridge(ctx, random, horizon, side, layer) {
    const front = layer === 2;
    const stroke = ['#cd79ecaa', '#b45adbbd', '#8775ff'][layer];
    let points = [];
    for (let i = -2; i < 20; i++) {
        const x = i * (front ? 29 : 22);
        let height;
        if (front) {
            const distance = i - (side ? 3 : 1);
            height = 118 + 104 * exp(-distance * distance / 7) + sin(i * 1.7 + side) * 21 + random() * 16;
        } else if (layer === 1) height = 141 + 50 * cos(.7 * i + 1.6 * side) + random() * 49;
        else height = 100 + 37 * sin(i * 1.2 + side) + random() * 50;
        points.push([x, horizon + layer * 38 - height * (1 - min(.86, max(x - 85, 0) / 430))]);
    }
    for (let row = 0; row < 9; row++) {
        const ratio = ((8 - row) / (9 - row)) ** .8;
        const next = points.map(([x, y]) => {
            const u = x - 5 - row * .43 - 3 * random();
            const base = horizon + 148 - .25 * max(0, u) + 12 * cos(u / 54 + side) + 2 * random();
            return [u, y * ratio + base * (1 - ratio)];
        });
        for (let k = 1; k < points.length; k++) {
            const [a, b] = points[k - 1], [c, d] = points[k], [e, f] = next[k], [j, l] = next[k - 1];
            const lit = (d < b) === Boolean(side);
            ctx.beginPath();
            ctx.moveTo(a, b);
            ctx.lineTo(c, d);
            ctx.lineTo(e, f);
            ctx.lineTo(j, l);
            ctx.closePath();
            ctx.fillStyle = front ? (lit ? '#321969' : '#191345') : layer ? (lit ? '#5b2891' : '#481c86') : '#853ba5';
            ctx.fill();
            ctx.strokeStyle = stroke;
            ctx.lineWidth = .9;
            ctx.stroke();
            if (front) {
                line(ctx, a, b, e, f, '#5b56c2', .7);
                line(ctx, a, b, c, d, row ? (lit ? '#54c5f5' : '#9872f1') : '#ff8fed', row ? .9 : 1.6);
            }
        }
        points = next;
    }
}

function paint() {
    const w = scene.clientWidth, h = scene.clientHeight;
    if (!w || !h) return;
    const phone = narrow.matches;
    const width = phone ? 390 : 1440;
    const height = phone ? 844 : min(1024, max(900, h));
    const horizon = phone ? 450 : 536;
    const scale = min(2, devicePixelRatio, Math.sqrt(5600000 / (w * h)));
    let seed = 38927;
    const random = () => (seed = Math.imul(seed, 1664525) + 1013904223 >>> 0) / 4294967296;

    function layer(canvas, top, size, drift = 0) {
        const margin = still.matches ? 0 : Math.ceil(w * drift);
        const span = round(w * scale);
        const extra = round(margin * scale);
        canvas.width = span + 2 * extra;
        canvas.height = round(h * scale * size / height);
        canvas.style.left = -margin + 'px';
        canvas.style.width = w + 2 * margin + 'px';
        canvas.style.top = top / height * 100 + '%';
        canvas.style.height = size / height * 100 + '%';
        const ctx = canvas.getContext('2d', { alpha: canvas !== sky });
        ctx.translate(extra, 0);
        ctx.scale(span / width, canvas.height / size);
        ctx.translate(0, -top);
        if (margin) {
            const shift = w * drift;
            loop(canvas, [
                { transform: 'translateX(' + -shift + 'px)' },
                { transform: 'translateX(' + shift + 'px)' }
            ], { duration: 12000, delay: -6000, direction: 'alternate', easing: 'cubic-bezier(.37,0,.63,1)' });
        }
        return ctx;
    }
    const ctx = layer(sky, 0, height);
    const far = layer(hills, horizon - 240, 420, .004);
    const near = layer(peaks, horizon - 240, 420, .012);
    ctx.fillStyle = gradient(ctx, 0, 0, 0, height, [
        [0,'#060722'], [.17,'#0d103c'], [.37,'#25207c'], [.48,'#7334a6'],
        [.56,'#ff68bd'], [.6,'#ffa797'], [.66,'#48168d'], [1,'#0b0728']
    ]);
    ctx.fillRect(0, 0, width, height);
    for (let i = 0; i < 90; i++) {
        const x = random() * width, y = 370 + 140 * random(), length = 14 + random() ** 2 * 210;
        ctx.fillStyle = 'rgba(241,135,255,' + (.05 + random() * .13) + ')';
        ctx.fillRect(x, y, length, round(random() * 2) + .5);
    }
    for (let i = 0; i < width * .67; i++) {
        const x = round(random() * width), y = floor(45 + 410 * random()), light = random();
        const size = light > .7 ? 1.5 : 1;
        ctx.fillStyle = light > .85 ? '#fff6ff' : light > .45 ? '#999bff' : '#5c63b9';
        ctx.fillRect(x, y, size, size);
    }
    const stars = phone ? [[12,258,3],[375,123,3],[155,72,3],[215,20,4]] :
        [[45,148,2],[167,232,3],[99,345,2],[1308,107,2],[1380,181,3],[1268,284,2],[1372,378,2],[1044,686,3]];
    for (const [x, y, r] of stars) {
        glow(ctx, x, y, 16, '#40c6ff6b');
        ctx.fillStyle = '#98deff';
        ctx.fillRect(x - r * 2, y - .5, r * 4, 1);
        ctx.fillRect(x - .5, y - r * 2, 1, r * 4);
        ctx.fillStyle = '#fff';
        ctx.fillRect(x - 1, y - 1, 2, 2);
    }
    if (!phone) for (const [x, y, length] of [[77,225,92],[1342,295,145],[136,179,46]]) {
        ctx.fillStyle = gradient(ctx, x, y, x + length, y - length * .37, [[0,'#ebfbff'],[.08,'#a6c8ff77'],[1,'#8474ff00']]);
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x + length, y - length * .37);
        ctx.lineTo(x, y + 2);
        ctx.fill();
        glow(ctx, x, y, 5, '#33edff99');
    }
    ctx.fillStyle = gradient(ctx, 0, horizon, 0, height, [[0,'#8120a7'],[.08,'#340e72'],[.49,'#151151'],[1,'#080b2a']]);
    ctx.fillRect(0, horizon, width, height - horizon);
    for (let i = -230; i <= 230; i++) {
        line(ctx, width / 2, horizon, width / 2 + i * (phone ? 41 : 85), height, '#913fdd83');
    }
    for (let i = 18; i < 94; i++) {
        const y = horizon + 2000 / i;
        line(ctx, 0, y, width, y, '#be51f790', 1.2);
    }
    for (const side of [0, 1]) {
        for (const plane of [far, near]) {
            plane.save();
            if (side) {
                plane.translate(width, 0);
                plane.scale(-1, 1);
            }
            if (phone) plane.scale(.58, .88);
        }
        ridge(far, random, horizon, side, 0);
        ridge(far, random, horizon, side, 1);
        ridge(near, random, horizon, side, 2);
        far.restore();
        near.restore();
    }
    drive(horizon, height, h);
    if (!lanes[0].isConnected) road.append(...lanes);
}

const still = matchMedia('(prefers-reduced-motion: reduce)');
const narrow = matchMedia('(max-width: 600px)');
const moves = new Map();
const lanes = Array.from({ length: 15 }, () => document.createElement('i'));

function loop(element, frames, timing) {
    const current = moves.get(element);
    if (current) {
        current.effect.setKeyframes(frames);
        return;
    }
    const move = element.animate(frames, { ...timing, iterations: Infinity });
    if (document.hidden) move.pause();
    moves.set(element, move);
}

function drive(horizon, height, pixels) {
    const position = depth => (horizon + 2000 / depth) * pixels / height;
    lanes.forEach((lane, index) => {
        const depth = index + 4;
        lane.style.top = still.matches ? position(depth) + 'px' : '0';
        lane.style.opacity = depth === 18 ? 0 : 1;
        if (still.matches) return;
        const ratio = (depth - 1) / depth;
        const easing = `cubic-bezier(.333333,${ratio / 3},.666667,${1 - 1 / (3 * ratio)})`;
        loop(lane, [
            { transform: 'translateY(' + position(depth) + 'px)', opacity: depth === 18 ? 0 : 1 },
            { transform: 'translateY(' + position(depth - 1) + 'px)', opacity: 1 }
        ], { duration: 1350, easing });
    });
}

document.addEventListener('visibilitychange', () => {
    for (const move of moves.values()) document.hidden ? move.pause() : move.play();
});
still.addEventListener('change', () => {
    for (const move of moves.values()) move.cancel();
    moves.clear();
    paint();
});
new ResizeObserver(paint).observe(scene);
