// Regenerate the service worker whenever the public Christmas hunt changes.
// No npm dependencies. Run from any working directory: node tools/update-offline-cache.mjs
import { readdir, readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { join, relative, sep } from 'node:path';
const root = fileURLToPath(new URL('../', import.meta.url));
const skipDirectories = new Set(['tools', 'tests', 'node_modules', '_site', 'coverage']);
const skipFiles = new Set(['sw.js', 'CNAME', 'package.json', 'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml']);
const hash = data => createHash('sha256').update(data).digest('hex');
async function walk(dir) {
  const out = [];
  for (const entry of await readdir(dir, {withFileTypes: true})) {
    if (entry.name.startsWith('.') || entry.name.startsWith('_')) continue;
    const file = join(dir, entry.name);
    if (entry.isDirectory() && !skipDirectories.has(entry.name)) out.push(...await walk(file));
    else if (entry.isFile() && !skipFiles.has(entry.name) && !/\.(md|map)$/i.test(entry.name)) out.push(file);
  }
  return out;
}
const files = (await walk(root)).sort();
const manifest = {};
for (const file of files) {
  const path = relative(root, file).split(sep).map(encodeURIComponent).join('/');
  manifest[path] = hash(await readFile(file));
}
for (const required of ['index.html', 'offline.js', 'game.js', 'hunts.js', 'echo.js', 'style.css', 'hunts.css']) {
  if (!manifest[required]) throw new Error('Missing required game file: ' + required);
}
const template = await readFile(join(root, 'tools/sw-template.js'), 'utf8');
const manifestJSON = JSON.stringify(manifest, null, 2);
const version = hash(template + '\n' + manifestJSON);
const output = template.replace('__RELEASE__', JSON.stringify(version)).replace('__ASSETS__', manifestJSON);
const destination = join(root, 'sw.js');
if (process.argv.includes('--check')) {
  let actual = '';
  try { actual = await readFile(destination, 'utf8'); } catch {}
  if (actual !== output) {
    console.error('Offline cache is stale. Run node tools/update-offline-cache.mjs and commit sw.js with the game files.');
    process.exitCode = 1;
  } else console.log('Offline cache is current: ' + Object.keys(manifest).length + ' assets, release ' + version.slice(0, 12));
} else {
  await writeFile(destination, output);
  console.log('Generated offline release ' + version.slice(0, 12) + ' (' + Object.keys(manifest).length + ' assets)');
}
