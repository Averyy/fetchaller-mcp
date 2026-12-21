export async function painter(canvas, path, painted, threaded = true) {
    if (threaded && canvas.transferControlToOffscreen && window.Worker) {
        let worker;
        try {
            worker = new Worker(new URL(path, import.meta.url), { type: 'module' });
            const ready = await new Promise(resolve => {
                worker.onmessage = event => resolve(event.data === 'ready');
                worker.onerror = () => resolve(false);
            });
            if (ready) {
                worker.onerror = null;
                worker.onmessage = painted;
                const surface = canvas.transferControlToOffscreen();
                worker.postMessage(surface, [surface]);
                return event => worker.postMessage(event);
            }
        } catch {}
        worker?.terminate();
    }
    const { createPainter } = await import(path);
    return createPainter(canvas, painted);
}
