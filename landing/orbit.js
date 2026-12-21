const { sin, cos, PI, floor } = Math;

export function createPainter(canvas) {
    const ink = canvas.getContext('2d');
    let cx, cy, radius, width, top, bottom;
    return ({ geometry, time, flash }) => {
        if (geometry) {
            ({ cx, cy, radius, width, top, bottom } = geometry);
            canvas.width = Math.round(width * geometry.scale);
            canvas.height = Math.round(bottom * geometry.scale);
            ink.scale(geometry.scale, geometry.scale);
        }
        const warp = sin(Math.min(1, (time - flash) / 1.5) * PI) ** 2;
        ink.clearRect(0, 0, width, bottom);
        for (let i = 0; i < 236; i++) {
            const depth = (i * .618 + time * .072 + warp * -.18 + 1) % 1;
            const a = i * 13.27;
            const r = radius * (1 + depth ** 2 * 3.2);
            const x = floor(cx + r * cos(a)), y = floor(cy + r * .96 * sin(a));
            if (y < top || y > bottom || x > width || x < 0) continue;
            ink.globalAlpha = (.52 + .35 * sin(time * 2 + i)) * (x < cx - radius * 1.6 ? .42 : 1);
            ink.fillStyle = i % 5 ? '#a481ff' : '#cefaff';
            ink.fillRect(x, y, 1.5, 1.5);
            if (i % 13 === 0) {
                ink.fillRect(x - 2, y, 6, 1);
                ink.fillRect(x, y - 2, 1, 6);
            }
        }
        ink.globalCompositeOperation = 'lighter';
        for (let k = 0; k < 18; k++) {
            const phase = k * .19 + time * .85;
            ink.fillStyle = k < 6 ? '#16baff' : k < 12 ? '#7947ff' : '#ff2791';
            for (let i = 0; i < 144; i++) {
                const a = i * PI / 72 + time * .12;
                const wave = sin(a * 3 + phase) * .14 + sin(a * 5 - phase) * .09;
                const r = radius * (1.1 + wave * .68 + k * .015 + warp * .22);
                const x = cx + r * cos(a) * 1.13, y = cy + r * sin(a);
                const fade = Math.min(1, (x - cx + radius * 1.9) / (radius * .58), (y - top) / 18, (bottom - y - 3) / 18);
                if (fade <= 0 || x > width) continue;
                const peak = .5 + .5 * cos(a * 2 + phase);
                ink.globalAlpha = fade * (.14 + peak * .6);
                const size = .95 + peak + warp;
                ink.fillRect(x, y, size, size);
            }
        }
        ink.globalCompositeOperation = 'source-over';
        ink.globalAlpha = 1;
    };
}

if (typeof document === 'undefined') {
    self.onmessage = ({ data }) => {
        const draw = createPainter(data);
        self.onmessage = event => draw(event.data);
    };
    self.postMessage('ready');
}
