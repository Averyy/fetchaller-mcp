const one = selector => document.querySelector(selector);
const all = selector => Array.from(document.querySelectorAll(selector));
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const compact = matchMedia('(max-width: 900px)');
const notice = one('#notice');

one('.close-monitor').addEventListener('click', () => {
    const screen = one('.hero-screen');
    if (screen.inert) return;
    screen.inert = true;
    const message = document.createElement('div');
    message.className = 'joke';
    message.innerHTML = "Ah ah ah...<span>You didn't say the magic word</span>";
    notice.textContent = message.innerText;
    screen.append(message);
    setTimeout(() => {
        screen.classList.remove('on');
        screen.classList.add('off');
        setTimeout(() => {
            message.remove();
            screen.classList.replace('off', 'on');
            screen.inert = false;
            notice.textContent = '';
        }, reduced.matches ? 0 : 720);
    }, 1500);
});

function whenNear(section, initialize) {
    const events = ['focusin', 'pointerdown', 'click', 'keydown'];
    const observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) start();
    }, { rootMargin: '32px 0px' });
    function start() {
        observer.disconnect();
        for (const type of events) section.removeEventListener(type, start, true);
        initialize();
    }
    for (const type of events) section.addEventListener(type, start, true);
    observer.observe(section);
}

const flight = one('.flight');
const setup = one('#setup');
one('#setup-code').replaceChildren(...one('#install-code').cloneNode(true).childNodes);
whenNear(setup, () => {
    const wizard = one('.wizard');
    const steps = all('[data-step]');
    const paths = all('.path');
    const stepBack = one('#step-back');
    const stepNext = one('#step-next');
    const stepPause = one('#step-pause');
    const stepDuration = 8000;
    const stepClock = one('.step-meter i').animate([], { duration: stepDuration, fill: 'both' });
    const setupCanvas = document.createElement('canvas');
    const setupInk = setupCanvas.getContext('2d');
    const cube = one('.package canvas').getContext('2d');
    setupCanvas.setAttribute('aria-hidden', 'true');
    let setupFrame, waveHeight, readingTimer;
    let stepIndex = steps.indexOf(one('.steps [aria-current]'));
    let setupVisible = false;
    let stepReadable = false;
    let cubeOffset = 0, lastPreview;
    let hoveringSetup = matchMedia('(hover: hover)').matches && setup.matches(':hover');
    let pressingSetup = false;
    let touchingSetup = false;
    let keyboardSetup = false;
    let setupPaused = false;

    for (const selector of ['#setup-code > span', '#settings-code .tool', '#claude-md-code .tool']) {
        all(selector).forEach((line, index) => line.style.setProperty('--row', index));
    }

    function paintCube(turn) {
        const { sin, cos, PI } = Math;
        const angle = turn * PI + .5;
        const tilt = .48 + .58 * sin(2 * angle);
        const points = [];
        cube.clearRect(0, 0, 160, 166);
        for (let n = 0; n < 96; n++) {
            const t = n * 2.4 + angle;
            const r = 16 + (n * 31 + turn * 54) % 90;
            cube.fillStyle = n % 5 ? '#a0adfc' : '#ff9dec';
            cube.fillRect(80 + r * cos(t), 83 + r * sin(t), 1.4, 1.4);
        }
        for (let n = 0; n < 8; n++) {
            const x = n & 1 ? 1 : -1, y = n & 2 ? 1 : -1, z = n & 4 ? 1 : -1;
            const u = z * cos(angle) - x * sin(angle);
            const depth = u * cos(tilt) + y * sin(tilt);
            const zoom = 38 / (1 - depth * .15);
            points.push([80 + zoom * (x * cos(angle) + z * sin(angle)),
                82 + zoom * (y * cos(tilt) - u * sin(tilt)), depth]);
        }
        const faces = [[0,1,3,2],[4,5,7,6],[0,2,6,4],[1,3,7,5],[0,1,5,4],[2,3,7,6]];
        faces.forEach((face, i) => {
            if (face.reduce((sum, n) => sum + points[n][2], 0) <= .6) return;
            const hue = [192,313,261][i >> 1];
            const outline = inset => {
                cube.beginPath();
                face.forEach((n, j) => {
                    const [x,y] = points[n], opposite = points[face[(j + 2) % 4]];
                    cube.lineTo(x + (opposite[0] - x) * inset, y + (opposite[1] - y) * inset);
                });
                cube.closePath();
            };
            outline(0);
            const metal = cube.createLinearGradient(0, 24, 0, 140);
            for (const [pos, light] of [[0,80],[.35,39],[.48,78],[.49,14],[1,56]]) {
                metal.addColorStop(pos, 'hsl(' + hue + ',88%,' + light + '%)');
            }
            cube.fillStyle = metal;
            cube.fill();
            cube.strokeStyle = '#ddffff';
            cube.stroke();
            outline(.08);
            cube.fillStyle = '#0c092b';
            cube.fill();
            cube.strokeStyle = metal;
            for (let j = 0; j < 5; j++) {
                outline(.11 + .07 * j + turn * .21 % .07);
                cube.stroke();
            }
        });
    }

    function paintSetup() {
        const ctx = setupInk;
        if (!ctx) return;
        const { width, height } = setupCanvas;
        const t = stepClock.currentTime / 1000;
        if (cube) paintCube(cubeOffset + stepIndex + stepClock.currentTime / stepDuration);
        const { sin, cos, floor, PI } = Math;
        ctx.clearRect(0, 0, width, height);
        if (steps[stepIndex].dataset.step === 'restart') {
            const cx = width / 2, cy = height * .43;
            for (let i = 0; i < 210; i++) {
                const depth = (i * .618 + t * .28) % 1;
                const a = i * 12.87 + t * .12;
                const r = .06 + depth ** 3 * .63;
                const x = floor(cx + width * r * cos(a)), y = floor(cy + height * r * sin(a));
                ctx.fillStyle = i % 3 ? '#98ccff' : '#fff';
                const size = 1 + floor(depth * 2);
                ctx.fillRect(x, y, size, size);
                if (i % 9 === 0 && depth > .62) {
                    ctx.fillRect(x - 3, y, 8, 1);
                    ctx.fillRect(x, y - 3, 1, 8);
                }
            }
            for (let i = 0; i < 12; i++) {
                const z = (i / 12 + t * .18) % 1;
                const r = .05 + z ** 2 * .71;
                ctx.strokeStyle = 'hsla(' + (200 + 86 * z) + ',100%,70%,' + sin(PI * z) * .75 + ')';
                ctx.beginPath();
                for (let n = 0; n <= 32; n++) {
                    const a = n * PI / 16 + t * .36 + z * 1.6;
                    const lobe = 1 + .12 * sin(4 * a + z * 7 + t);
                    ctx.lineTo(cx + width * r * lobe * cos(a), cy + height * r * lobe * sin(a));
                }
                ctx.stroke();
            }
        } else {
            const terminal = stepIndex === 0;
            for (let i = 0; i < 15; i++) {
                const phase = t * 1.7 + i * .15;
                ctx.strokeStyle = 'hsla(' + (179 + i * 9 + stepIndex * 9) + ',100%,68%,.88)';
                ctx.beginPath();
                for (let x = 0; x <= width; x += 2) {
                    const u = x / width;
                    const v = .5 + .25 * sin(u * 10 + phase) + .19 * sin(u * 14 - phase * 1.45);
                    ctx.lineTo(x, waveHeight * v);
                }
                ctx.stroke();
                if (terminal) {
                    ctx.setTransform(-1, 0, 0, -1, width, height);
                    ctx.beginPath();
                    for (let x = 0; x <= width; x += 2) {
                        const u = x / width;
                        ctx.lineTo(x, waveHeight * (.5 + .28 * sin(u * 9 - phase) + .18 * sin(u * 15 + phase)));
                    }
                    ctx.stroke();
                    ctx.resetTransform();
                }
            }
        }
        if (stepClock.playState === 'running') setupFrame = requestAnimationFrame(paintSetup);
    }

    function fitSetupCanvas() {
        cancelAnimationFrame(setupFrame);
        setupCanvas.width = Math.round(setupCanvas.clientWidth / 1.5);
        setupCanvas.height = Math.round(setupCanvas.clientHeight / 1.5);
        waveHeight = stepIndex ? setupCanvas.height :
            Math.max(0, (setupCanvas.height - one('#setup-code').offsetHeight / 1.5) / 2 - 6);
        paintSetup();
        if (!wizard.querySelector('.current')) syncStepClock();
    }
    one('#install .crt-screen').prepend(setupCanvas);
    new ResizeObserver(fitSetupCanvas).observe(setupCanvas);

    function previewCube(now) {
        if (lastPreview) cubeOffset += (now - lastPreview) / stepDuration;
        lastPreview = now;
        paintCube(cubeOffset);
        setupFrame = requestAnimationFrame(previewCube);
    }

    function holdingStep() {
        if (!setupVisible || document.hidden || reduced.matches || setupPaused || flight.open ||
            hoveringSetup || touchingSetup || pressingSetup || readingTimer ||
            (keyboardSetup && setup.contains(document.activeElement)) ||
            setup.querySelector('.path[open], [data-busy]')) return true;
        const selection = getSelection();
        return selection && !selection.isCollapsed && selection.getRangeAt(0).intersectsNode(setup);
    }

    function syncStepClock() {
        cancelAnimationFrame(setupFrame);
        lastPreview = 0;
        const held = holdingStep();
        if (held || !stepReadable) {
            stepClock.pause();
            if (!held && cube && !wizard.querySelector('.current')) setupFrame = requestAnimationFrame(previewCube);
        } else if (stepClock.currentTime >= stepDuration) {
            showStep((stepIndex + 1) % steps.length, true);
        } else {
            stepClock.play();
            setupFrame = requestAnimationFrame(paintSetup);
        }
    }

    function resetStepClock() {
        stepClock.effect.setKeyframes([stepIndex, stepIndex + 1].map(n => ({
            transform: 'scaleX(' + n / steps.length + ')'
        })));
        stepClock.currentTime = reduced.matches ? stepDuration : 0;
        syncStepClock();
    }

    function showStep(index, automatic = false) {
        if (!steps[index]) return;
        clearTimeout(readingTimer);
        readingTimer = null;
        const before = steps[stepIndex];
        const after = steps[index];
        const panel = document.getElementById(after.dataset.step);
        if (before === after && panel.classList.contains('current')) {
            resetStepClock();
            return;
        }
        all('.transfer').forEach(sheet => sheet.remove());
        before.removeAttribute('aria-current');
        after.setAttribute('aria-current', 'step');
        const previousPanel = document.getElementById(before.dataset.step);
        previousPanel.classList.remove('current');
        previousPanel.hidden = true;
        panel.hidden = false;
        if (before !== after) {
            stepReadable = false;
            stepView.disconnect();
            stepView.observe(panel.querySelector('#setup-code, .paper, p'));
        }
        panel.classList.remove('reading');
        panel.classList.add('current');
        if (!reduced.matches) {
            const rect = wizard.getBoundingClientRect();
            const from = (compact.matches ? after.querySelector('i') : one('.package')).getBoundingClientRect();
            const to = panel.querySelector('h3 i').getBoundingClientRect();
            for (let n = 0; n < 3; n++) {
                const sheet = document.createElement('i');
                sheet.className = n === 2 ? after.querySelector('i').className + ' transfer' : 'sprite doc transfer';
                sheet.setAttribute('aria-hidden', 'true');
                sheet.style.left = to.left - rect.left + 'px';
                sheet.style.top = to.top - rect.top + 'px';
                sheet.style.setProperty('--x', from.left + from.width / 2 - 8 - to.left + 'px');
                sheet.style.setProperty('--y', from.top + (compact.matches ? 0 : from.height * .73) - to.top + 'px');
                sheet.style.setProperty('--lag', n * 145 + 'ms');
                sheet.onanimationend = () => sheet.remove();
                wizard.append(sheet);
            }
        }
        stepIndex = index;
        (panel.querySelector('.crt-screen, p') || panel.querySelector('h3')).prepend(setupCanvas);
        one('#step-status').textContent = 'Step ' + (index + 1) + ' of ' + steps.length;
        const focus = document.activeElement;
        stepBack.disabled = index === 0;
        stepNext.disabled = index === steps.length - 1;
        if (!automatic && focus.disabled) after.focus({ preventScroll: true });
        resetStepClock();
        fitSetupCanvas();
    }

    stepClock.pause();
    stepClock.onfinish = syncStepClock;
    const stepView = new IntersectionObserver(entries => {
        for (const entry of entries) {
            const panel = entry.target.closest('.file');
            if (panel.hidden) continue;
            stepReadable = entry.intersectionRatio >= .5;
            if (stepReadable && !panel.classList.contains('current')) showStep(stepIndex, true);
            else syncStepClock();
        }
    }, { rootMargin: '-51px 0px -44px', threshold: .5 });
    stepView.observe(one('#setup-code'));
    stepPause.addEventListener('click', () => {
        setupPaused = !setupPaused;
        const label = setupPaused ? 'Resume' : 'Pause';
        stepPause.querySelector('b').textContent = label;
        stepPause.setAttribute('aria-label', label + ' automatic steps');
        wizard.classList.toggle('paused', setupPaused);
        syncStepClock();
    });

    setup.addEventListener('pointerenter', event => {
        if (event.pointerType === 'mouse') {
            hoveringSetup = true;
            syncStepClock();
        }
    });
    setup.addEventListener('pointerleave', event => {
        if (event.pointerType === 'mouse') {
            hoveringSetup = false;
            syncStepClock();
        }
    });
    setup.addEventListener('pointerdown', () => {
        pressingSetup = true;
        keyboardSetup = false;
        syncStepClock();
    });
    function releaseSetup() {
        if (!pressingSetup) return;
        pressingSetup = false;
        syncStepClock();
    }
    window.addEventListener('pointerup', releaseSetup);
    window.addEventListener('pointercancel', releaseSetup);
    window.addEventListener('blur', releaseSetup);
    function holdPaper() {
        clearTimeout(readingTimer);
        readingTimer = setTimeout(() => {
            readingTimer = null;
            syncStepClock();
        }, 1200);
        syncStepClock();
    }
    all('#setup .paper, #install .crt-screen').forEach(paper => paper.addEventListener('scroll', holdPaper));
    function setupTouch(event) {
        touchingSetup = Array.from(event.touches).some(touch => setup.contains(touch.target));
        if (!touchingSetup && event.target.closest('.file')) holdPaper();
        else syncStepClock();
    }
    for (const type of ['touchstart', 'touchend', 'touchcancel']) {
        setup.addEventListener(type, setupTouch, { passive: true });
    }
    setup.addEventListener('focusin', event => {
        keyboardSetup = event.target !== setup && event.target.matches(':focus-visible');
        syncStepClock();
    });
    setup.addEventListener('keydown', event => {
        keyboardSetup = event.target !== setup;
        syncStepClock();
    }, true);
    setup.addEventListener('focusout', () => {
        keyboardSetup = false;
        queueMicrotask(syncStepClock);
    });
    document.addEventListener('selectionchange', syncStepClock);
    document.addEventListener('visibilitychange', syncStepClock);
    reduced.addEventListener('change', resetStepClock);
    const stepActivity = new MutationObserver(syncStepClock);
    stepActivity.observe(setup, { subtree: true, attributeFilter: ['open', 'data-busy'] });
    stepActivity.observe(flight, { attributeFilter: ['open'] });

    steps.forEach((step, index) => {
        step.addEventListener('click', () => showStep(index));
        step.addEventListener('keydown', event => {
            const target = { ArrowDown: index + 1, ArrowRight: index + 1, ArrowUp: index - 1,
                ArrowLeft: index - 1, Home: 0, End: steps.length - 1 }[event.key];
            if (target === undefined) return;
            event.preventDefault();
            steps[target]?.focus({ preventScroll: true });
            showStep(target);
        });
    });
    stepBack.addEventListener('click', () => showStep(stepIndex - 1));
    stepNext.addEventListener('click', () => showStep(stepIndex + 1));

    paths.forEach(path => {
        const summary = path.querySelector('summary');
        const update = () => {
            const input = path.querySelector(':checked');
            const file = summary.querySelector('b');
            file.textContent = input.value;
            const slash = input.value.lastIndexOf('/');
            if (slash >= 0) file.firstChild.splitText(slash + 1).before(document.createElement('wbr'));
            const project = summary.querySelector('span');
            if (project) project.hidden = input.value !== 'CLAUDE.md';
            summary.setAttribute('aria-label', 'Choose file, ' + input.value + ', ' + input.nextElementSibling.textContent);
        };
        update();
        path.addEventListener('change', update);
        path.addEventListener('toggle', () => {
            if (path.open) path.closest('.file').classList.add('reading');
        });
        function close() {
            path.open = false;
            summary.focus({ preventScroll: true });
        }
        path.addEventListener('click', event => {
            if (event.target.matches('input') && (event.detail || event.target !== document.activeElement)) close();
        });
        path.addEventListener('keydown', event => {
            if (event.key === 'Escape' || (['Enter', ' '].includes(event.key) && event.target.matches('input'))) {
                event.preventDefault();
                close();
            }
        });
    });
    function closeOtherPaths(event) {
        paths.forEach(path => {
            if (path.open && !path.contains(event.target)) path.open = false;
        });
    }
    document.addEventListener('pointerdown', closeOtherPaths);
    document.addEventListener('focusin', event => {
        if (!event.target.matches('#setup')) closeOtherPaths(event);
    });

    const tools = all('.paper .tool');
    const named = new Map();
    tools.forEach(row => {
        const names = Array.from(row.querySelectorAll('.s'), token =>
            token.textContent.replace(/^"mcp__fetchaller__|"$|\*\*/g, ''));
        named.set(row, names);
    });

    function highlightTool(source) {
        const names = named.get(source) || [];
        if (names.length) source.closest('.file').classList.add('reading');
        const match = tools.find(row => row.parentElement !== source?.parentElement &&
            named.get(row).some(name => names.includes(name)));
        const group = match ? [...names, ...named.get(match)] : [];
        tools.forEach(row => row.classList.toggle('lit', named.get(row).some(name => group.includes(name))));
    }

    all('.paper').forEach(paper => {
        const rows = Array.from(paper.querySelectorAll('.tool'));
        rows.forEach((row, index) => {
            row.tabIndex = index ? -1 : 0;
            row.addEventListener('focus', () => {
                rows.forEach(item => item.tabIndex = item === row ? 0 : -1);
                highlightTool(row);
            });
            row.addEventListener('keydown', event => {
                const to = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: rows.length - 1 }[event.key];
                if (to === undefined) return;
                event.preventDefault();
                rows[to]?.focus();
            });
        });
        paper.addEventListener('focusout', () => highlightTool(null));
        paper.addEventListener('pointerover', event => {
            if (event.pointerType === 'mouse') highlightTool(event.target.closest('.tool'));
        });
        paper.addEventListener('pointerleave', event => {
            if (event.pointerType === 'mouse') highlightTool(document.activeElement);
        });
        paper.addEventListener('click', event => highlightTool(event.target.closest('.tool')));
    });

    new IntersectionObserver(entries => {
        setupVisible = entries.at(-1).isIntersecting;
        syncStepClock();
    }, { rootMargin: '-51px 0px -44px' }).observe(wizard);
});

const player = one('#sites');
const sample = one('.sample');
const shade = one('.shade');
if (compact.matches) shade.after(sample);
whenNear(player, () => {
    const tracks = all('.track');
    const seek = one('#seek');
    const shadeButton = shade.querySelector('button');
    const source = one('.recording a');
    const meters = one('.meters');
    const ticker = one('.ticker div');
    const levels = [6,10,8,11,16,14,13,17,20,19,15,13,8,7,8,11,10,8,10,12,16,16,13,9,7,5,4,5,6,10,11,8,6,4,5,4,3,2,3,5,6,5,4,3,2,2,1];
    const barSpeed = i => 690 + i * 179 % 660;
    const barDelay = i => i * 9;
    const trackLevel = (i, track) => levels[(i + track * 7) % levels.length];
    const bars = levels.map((level, i) => {
        const bar = document.createElement('i');
        bar.style.setProperty('--speed', barSpeed(i) + 'ms');
        bar.style.setProperty('--delay', barDelay(i) + 'ms');
        one('.spectrum div').append(bar);
        return bar;
    });
    ticker.dataset.repeat = ticker.textContent;

    let trackIndex = 0;
    let playback = 'play';
    let playerVisible = false;
    const playhead = one('.track-time i').animate(
        [{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }],
        { duration: 5000, fill: 'both' }
    );
    playhead.pause();
    playhead.onfinish = () => {
        if (playhead.playState === 'finished' && player.classList.contains('playing')) tune(trackIndex + 1);
    };

    const fold = new IntersectionObserver(entries => {
        const entry = entries.at(-1);
        shade.inert = entry.isIntersecting;
    }, { rootMargin: '-103px 0px ' + document.documentElement.scrollHeight + 'px' });

    function positionSample() {
        fold.disconnect();
        shade.inert = true;
        if (compact.matches) {
            shade.after(sample);
            fold.observe(one('.transport'));
        } else one('.counter').before(sample);
    }

    function selectTrack(index) {
        const track = tracks[index];
        tracks[trackIndex].setAttribute('aria-pressed', 'false');
        trackIndex = index;
        track.setAttribute('aria-pressed', 'true');
        const {url, html, md, smaller, excerpt} = track.dataset;
        const title = track.querySelector('strong').textContent;
        one('.counter output').textContent = track.querySelector('.number').textContent + '/' + tracks.length;
        seek.value = index + 1;
        seek.setAttribute('aria-valuetext', (index + 1) + ' of ' + tracks.length + ', ' + title);
        const ratio = index / (tracks.length - 1);
        seek.style.setProperty('--fill', 'calc(' + ratio * 100 + '% + ' + (16 - ratio * 32) + 'px)');
        one('.cue').textContent = title;
        source.textContent = url ? url.slice(8) : title;
        if (url) {
            source.href = url;
            const split = source.textContent.indexOf('/', source.textContent.indexOf('/') + 1);
            if (split !== -1) source.firstChild.splitText(split + 1).before(document.createElement('wbr'));
        } else source.removeAttribute('href');
        one('.recording strong').textContent = smaller ? smaller + ' smaller' : '';
        meters.hidden = !html;
        if (html) {
            all('.meters span').forEach((label, i) => {
                label.textContent = Number(i ? md : html).toLocaleString('en-US') + ' characters';
            });
            meters.style.setProperty('--portion', md / html);
        }
        one('.sample p').textContent = excerpt ? excerpt.replace(' / ', '\n') :
            track.querySelector('.description').textContent + '\n' + one('.formats span').textContent;
        one('.shade b').textContent = track.querySelector('.number').textContent;
        one('.shade strong').textContent = title;
        one('.shade small').textContent = one('.recording strong').textContent;
        one('.shade p').textContent = one('.sample p').textContent.split('\n')[0];
        bars.forEach((bar, i) => {
            bar.style.setProperty('--level', -5 * trackLevel(i, index) + '%');
        });
    }

    function setPlayback(mode = playback) {
        playback = mode;
        const playing = mode === 'play' && playerVisible && !document.hidden && !flight.open && !reduced.matches;
        const paused = mode === 'pause' || (mode === 'play' && !playing && !reduced.matches);
        player.classList.toggle('playing', playing);
        player.classList.toggle('paused', paused);
        one('#play').setAttribute('aria-pressed', playing);
        one('#pause').setAttribute('aria-pressed', mode === 'pause');
        one('#stop').setAttribute('aria-pressed', mode === 'stop');
        shadeButton.setAttribute('aria-label', mode === 'play' && !reduced.matches ? 'Pause' : 'Play');
        sample.setAttribute('aria-live', playing ? 'off' : 'polite');
        if (playing) playhead.play();
        else playhead.pause();
    }

    function tune(index) {
        playhead.currentTime = 0;
        setPlayback('play');
        selectTrack((index + tracks.length) % tracks.length);
        if (!reduced.matches) {
            player.classList.remove('tuning');
            void player.offsetWidth;
            player.classList.add('tuning');
        }
    }

    one('#previous').addEventListener('click', () => tune(trackIndex - 1));
    one('#next').addEventListener('click', () => tune(trackIndex + 1));
    one('#stop').addEventListener('click', () => {
        setPlayback('stop');
        player.classList.remove('tuning');
        playhead.currentTime = 0;
        selectTrack(0);
    });
    one('#pause').addEventListener('click', () => setPlayback('pause'));
    shadeButton.addEventListener('click', () => {
        if (reduced.matches) tune(trackIndex + 1);
        else setPlayback(playback === 'play' ? 'pause' : 'play');
    });
    one('#play').addEventListener('click', () => {
        if (reduced.matches) tune(trackIndex + 1);
        else setPlayback('play');
    });
    const deck = one('.deck');
    seek.addEventListener('pointerdown', () => {
        if (!compact.matches) deck.style.minHeight = deck.offsetHeight + 'px';
    });
    seek.addEventListener('input', () => {
        if (deck.style.minHeight) player.classList.add('scrubbing');
        tune(Number(seek.value) - 1);
    });
    seek.addEventListener('pointerup', () => {
        if (playback === 'play') playhead.currentTime = 0;
        else tune(Number(seek.value) - 1);
    });

    function releaseSlider() {
        if (!deck.style.minHeight) return;
        deck.style.removeProperty('min-height');
        player.classList.remove('scrubbing');
    }
    window.addEventListener('pointerup', releaseSlider);
    window.addEventListener('pointercancel', releaseSlider);
    window.addEventListener('blur', releaseSlider);
    compact.addEventListener('change', releaseSlider);
    tracks.forEach((track, index) => {
        track.addEventListener('click', () => tune(index));
        track.addEventListener('keydown', event => {
            const next = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: tracks.length - 1 }[event.key];
            if (!tracks[next]) return;
            event.preventDefault();
            tracks[next].focus();
            tune(next);
        });
    });
    compact.addEventListener('change', positionSample);
    reduced.addEventListener('change', () => setPlayback());
    document.addEventListener('visibilitychange', () => setPlayback());
    new MutationObserver(() => setPlayback()).observe(flight, { attributeFilter: ['open'] });
    positionSample();
    selectTrack(0);
    new IntersectionObserver(entries => {
        playerVisible = entries.at(-1).isIntersecting;
        setPlayback();
    }, { rootMargin: '-51px 0px -44px' }).observe(player);
});

whenNear(one('#faq'), () => {
    const topics = all('.topic');
    const answers = all('.winhelp-page');
    const search = one('.help-toolbar input');
    const count = one('.help-status span:last-child');
    const previous = one('#back');
    const next = one('#forward');
    let current = one('.topic[aria-current]');
    let results = [];
    let resultIndex = -1;

    function pageFor(topic) {
        return answers.find(page => page.dataset.topic === topic.dataset.topic);
    }

    function visibleTopics() {
        return topics.filter(topic => topic.closest('details').open);
    }

    function updateArrows() {
        const index = topics.indexOf(current);
        const visible = visibleTopics();
        previous.disabled = !visible.some(topic => topics.indexOf(topic) < index);
        next.disabled = !visible.some(topic => topics.indexOf(topic) > index);
    }

    function showTopic(topic, focusAnswer = false) {
        if (!topic) return;
        current.removeAttribute('aria-current');
        pageFor(current).hidden = true;
        current = topic;
        const group = topic.closest('details');
        group.open = true;
        topic.setAttribute('aria-current', 'page');
        const page = pageFor(topic);
        page.hidden = false;
        page.classList.add('changed');
        one('.help-status span').textContent = ['fetchaller.hlp', group.querySelector('summary').textContent,
            topic.textContent].join('   /   ');
        updateArrows();
        if (focusAnswer) page.querySelector('h3').focus({ preventScroll: true });
        if (compact.matches) {
            const answer = one('.answer');
            const distance = answer.getBoundingClientRect().top - topic.getBoundingClientRect().top;
            const target = distance < innerHeight * .2 && focusAnswer ? topic : answer;
            target.scrollIntoView({ block: 'start' });
        } else if (one('#faq').getBoundingClientRect().top < 51) one('#faq').scrollIntoView({ block: 'start' });
    }

    topics.forEach(topic => {
        topic.addEventListener('click', () => showTopic(topic, compact.matches));
        topic.addEventListener('keydown', event => {
            const visible = visibleTopics();
            const index = visible.indexOf(topic);
            const to = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: visible.length - 1 }[event.key];
            if (!visible[to]) return;
            event.preventDefault();
            visible[to].focus();
        });
    });
    all('.tree details').forEach(group => group.addEventListener('toggle', updateArrows));
    previous.addEventListener('click', () => showTopic(visibleTopics().findLast(topic => topics.indexOf(topic) < topics.indexOf(current))));
    next.addEventListener('click', () => showTopic(visibleTopics().find(topic => topics.indexOf(topic) > topics.indexOf(current))));
    all('.winhelp-link').forEach(button => button.addEventListener('click', () => {
        showTopic(topics.find(topic => topic.dataset.topic === button.dataset.topic), true);
    }));
    one('#contents').addEventListener('click', () => {
        current.closest('details').open = true;
        current.focus({ preventScroll: true });
        const tree = one('.tree');
        if (tree.offsetHeight + 232 < innerHeight) one('#faq').scrollIntoView({ block: 'start' });
        else current.scrollIntoView({ block: 'center' });
    });

    function markMatches(container, query) {
        const text = container.textContent.toLowerCase();
        const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
        const ranges = [];
        let offset = 0;
        let index = text.indexOf(query);
        while (index >= 0 && walker.nextNode()) {
            const node = walker.currentNode;
            const end = offset + node.length;
            while (index >= 0 && index < end) {
                const range = document.createRange();
                range.setStart(node, Math.max(index - offset, 0));
                range.setEnd(node, Math.min(index + query.length, end) - offset);
                ranges.push(range);
                if (index + query.length > end) break;
                index = text.indexOf(query, index + query.length);
            }
            offset = end;
        }
        ranges.reverse().forEach(range => range.surroundContents(document.createElement('mark')));
        return ranges.length;
    }

    function findTopics() {
        const query = search.value.trim().toLowerCase();
        all('#faq mark').forEach(mark => {
            const parent = mark.parentNode;
            mark.replaceWith(mark.textContent);
            parent.normalize();
        });
        results = [];
        resultIndex = -1;
        const mentions = [];
        topics.forEach(topic => {
            const page = pageFor(topic);
            const titleMatch = query && markMatches(topic, query);
            const pageMatch = query && markMatches(page, query);
            const matches = Boolean(titleMatch || pageMatch);
            topic.classList.toggle('matches', matches);
            if (matches) {
                topic.closest('details').open = true;
                (titleMatch ? results : mentions).push(topic);
            }
        });
        results.push(...mentions);
        const n = query ? results.length : topics.length;
        count.textContent = n + (n === 1 ? ' topic' : ' topics');
        search.setAttribute('aria-invalid', n === 0);
        if (results.length && current !== results[0]) showTopic(results[0]);
    }

    search.addEventListener('input', findTopics);
    search.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            search.value = '';
            findTopics();
        }
    });
    search.form.addEventListener('submit', event => {
        event.preventDefault();
        if (!results.length) return search.focus();
        resultIndex = (resultIndex + 1) % results.length;
        showTopic(results[resultIndex]);
        const mark = pageFor(current).querySelector('mark');
        if (mark && mark.getBoundingClientRect().top > innerHeight - 80) mark.scrollIntoView({ block: 'center' });
    });

    all('.diagram button').forEach(button => {
        const sentence = document.getElementById(button.dataset.point);
        function light(on) {
            if (on) button.parentElement.classList.remove('connected');
            button.classList.toggle('lit', on);
            sentence.classList.toggle('lit', on);
        }
        button.addEventListener('pointerenter', () => light(true));
        button.addEventListener('pointerleave', () => light(button.matches(':focus-visible')));
        button.addEventListener('focus', () => light(true));
        button.addEventListener('blur', () => light(false));
        button.addEventListener('click', () => {
            button.focus({ preventScroll: true });
            light(true);
        });
    });
});

all('.panel a').forEach(key => {
    key.addEventListener('click', () => {
        key.classList.add('pushed');
        setTimeout(() => key.classList.remove('pushed'), 170);
    });
});

const tabs = all('.taskbar-item');
const windows = tabs.map(tab => one(tab.hash));
let activeTab = 0;
let starts = [];
let bottom = 0;

function updateTaskbar() {
    const index = scrollY >= bottom - 2 ? windows.length - 1 : starts.findLastIndex(start => scrollY >= start);
    if (index < 0 || activeTab === index) return;
    tabs[activeTab].removeAttribute('aria-current');
    tabs[index].setAttribute('aria-current', 'location');
    activeTab = index;
}

function measureDesktop() {
    const middle = innerHeight / 2;
    starts = windows.map(section => section.getBoundingClientRect().top + scrollY - middle);
    bottom = document.documentElement.scrollHeight - innerHeight;
    updateTaskbar();
}

const resize = new ResizeObserver(measureDesktop);
[document.body, ...windows].forEach(element => resize.observe(element));
window.addEventListener('resize', measureDesktop);
window.addEventListener('scroll', updateTaskbar, { passive: true });

const openerObserver = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
        if (!isIntersecting) continue;
        openerObserver.unobserve(target);
        if (reduced.matches || scrollY === 0 || (target !== document.activeElement && target.contains(document.activeElement))) continue;
        const tab = tabs[windows.indexOf(target)].getBoundingClientRect();
        const rect = target.getBoundingClientRect();
        const origin = 'translate(' + (tab.left - rect.left) + 'px,' + (tab.top - rect.top) + 'px) scale(' +
            tab.width / rect.width + ',' + tab.height / rect.height + ')';
        for (let i = 0; i < 3; i++) {
            const outline = document.createElement('div');
            outline.className = 'opening-frame';
            Object.assign(outline.style, {
                left: rect.left + 'px', top: rect.top + scrollY + 'px',
                width: rect.width + 'px', height: rect.height + 'px'
            });
            outline.style.setProperty('--origin', origin);
            outline.style.setProperty('--lag', i * 70 + 'ms');
            outline.onanimationend = () => outline.remove();
            document.body.append(outline);
        }
    }
}, { rootMargin: '0px 0px -44px' });
windows.slice(1).forEach(section => openerObserver.observe(section));

const stage = new IntersectionObserver(entries => {
    for (const { target, isIntersecting, intersectionRatio } of entries) {
        target.classList.toggle('asleep', !isIntersecting);
        if (intersectionRatio >= .6 && target.matches('.diagram,.panel')) target.classList.add('connected');
    }
}, { rootMargin: '-51px 0px -44px', threshold: [0,.6] });
all('.hero-screen,.copy-btn,.monitor-chin,.wizard,.deck,.transport,.sample,.playlist,.answer,.diagram,.panel')
    .forEach(element => stage.observe(element));
document.addEventListener('visibilitychange', () => {
    document.documentElement.classList.toggle('sleeping', document.hidden);
});
reduced.addEventListener('change', () => {
    all('.opening-frame,.transfer').forEach(element => element.remove());
});
