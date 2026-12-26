// Run from the repository root after a clean Zensical build (make docs-pages).
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import {
  existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, statSync, writeFileSync,
} from 'node:fs';
import { join, resolve, sep } from 'node:path';

const input = process.argv[2];
assert(input && statSync(input, { throwIfNoEntry: false })?.isDirectory(),
  'Set CHARTS to a directory of interactive HTML exports');
// Check before Zensical cleans site/. A link inside site/ can also point out.
assert(!lstatSync('site', { throwIfNoEntry: false })?.isSymbolicLink(),
  'Refusing to clean a symlinked site directory');
const charts = realpathSync.native(input);
const site = existsSync('site') ? realpathSync.native('site') : resolve('site');
for (const [path, root] of [[resolve(input), resolve('site')], [charts, site]]) {
  assert(path !== root && !path.startsWith(root + sep), 'CHARTS must be outside site/');
}
for (const entry of readdirSync(charts, { withFileTypes: true })) {
  if (entry.isSymbolicLink() && /\.html$/i.test(entry.name)) {
    throw new Error(`Use a regular HTML export in CHARTS, not a symlink: ${entry.name}`);
  }
}
if (process.argv[3] === '--check-paths') process.exit(0);
const gallery = readFileSync('site/gallery/index.html', 'utf8');
const stems = readdirSync('examples/interactive')
  .filter(name => name.endsWith('_interactive.py'))
  .map(name => name.slice(0, -'_interactive.py'.length));
assert.equal(stems.length, 25);
assert(!existsSync('site/plans') && !existsSync('site/live'), 'Use a clean public docs build');

const limit = 90_000_000;
const chunkSize = 24_000_000;

// Keep Arrow data intact and restore it synchronously before the inline loader runs.
// GitHub rejects single files above 100 MiB. Only base64 may enter these scripts.
function splitLayer(html, dir) {
  const layer = /(<script\b[^>]* id="(starplot-layer-\d+)"[^>]*>)([a-zA-Z0-9+/=]+)<\/script>/g;
  return html.replace(layer, (original, tag, id, data) => {
    if (data.length < chunkSize) return original;
    let replacement = tag + '</script>';
    for (let offset = 0; offset < data.length; offset += chunkSize) {
      const part = data.slice(offset, offset + chunkSize);
      const name = createHash('sha256').update(part).digest('hex').slice(0, 16) + '.js';
      const js = `document.getElementById("${id}").append("${part}");`;
      const integrity = createHash('sha384').update(js).digest('base64');
      writeFileSync(join(dir, name), js, { flag: 'wx' });
      replacement += `<script src="${name}" integrity="sha384-${integrity}"></script>`;
    }
    return replacement;
  });
}

for (const stem of stems) {
  assert.match(stem, /^[a-z_0-9]+$/);
  assert(gallery.includes(`../live/${stem}/`), stem);
  assert(gallery.includes(`/${stem}_interactive.py`), stem);
  const name = stem === 'constellation' ? 'gem' : stem;
  const image = ['gem', 'gradient'].includes(name) ? name + '.svg' : name + '-sm.png';
  assert(existsSync(join('site/images/examples', image)), image);
  assert(gallery.includes('../images/examples/' + image), image);
  const file = join(charts, name + '.html');
  const data = readFileSync(file);
  assert(data.includes('new StarplotScene.InlineSceneSource('), file);
  assert(!data.includes('/Users/') && !data.includes('/private/tmp/'), file);
  const dir = join('site/live', stem);
  mkdirSync(dir, { recursive: true });
  const output = data.length < limit ? data : splitLayer(data.toString(), dir);
  assert(Buffer.byteLength(output) < limit, `Oversized export: ${file}`);
  writeFileSync(join(dir, 'index.html'), output);
}
writeFileSync('site/.nojekyll', '');
console.log(`Packaged ${stems.length} interactive charts`);
