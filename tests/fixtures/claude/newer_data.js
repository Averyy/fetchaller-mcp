// Tags first added by the canvas thread (2026-11-30). Loaded after data.js. Kept separate so writers don't overwrite each other.
// Its three pictures were removed on 2026-12-14; only the tags still in use remain.
Object.assign(window.TAGS, Object.fromEntries(Object.entries({
  "skies": ["Skies and horizons", "imagery"],
  "plants-greenery": ["Plants and greenery", "imagery"]
}).filter(([k]) => !window.TAGS[k])));
[
].forEach(im => { if (!window.IMAGES.some(x => x.id === im.id)) window.IMAGES.push(im); });
