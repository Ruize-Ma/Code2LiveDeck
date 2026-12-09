import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../public');
const manifestPath = path.join(root, 'data/showcases.json');
const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
const sha256 = value => createHash('sha256').update(value).digest('hex');
const runtimeVersion = sha256(await readFile(path.join(root, 'preview-runtime.js'))).slice(0, 12);
const localFile = relative => {
  const file = path.resolve(root, relative);
  assert(file.startsWith(root + path.sep), `Preview escapes public: ${relative}`);
  return file;
};

// Full interactive decks remain byte-for-byte intact. Small homepage previews
// use system font fallbacks so an external font CSS request cannot hold up the
// parser, subsequent scene scripts, or the native window.load initialization.
for (const item of manifest.items) {
  const original = await readFile(localFile(item.url), 'utf8');
  let html = original.replace(/<link\b[^>]*>/gi, tag =>
    /https?:\/\/fonts\.(?:googleapis|gstatic)\.com\b/i.test(tag) ? '' : tag);
  // Below-slide images must not delay the first scene's load handlers. Visible
  // images still load normally; their original paths and dimensions are kept.
  html = html.replace(/<img\b[^>]*>/gi, tag => {
    const cleaned = tag.replace(/\s(?:loading|decoding)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, '');
    return cleaned.replace(/<img\b/i, '<img loading="lazy" decoding="async"');
  });
  const directory = path.posix.dirname(item.url);
  const runtime = path.posix.relative(directory, 'preview-runtime.js');
  assert(/<head\b[^>]*>/i.test(html), `${item.id}: missing head`);
  html = html.replace(/<head\b[^>]*>/i, head => `${head}\n<script src="${runtime}?v=${runtimeVersion}"></script>`);
  assert(!/<link\b[^>]*fonts\.(?:googleapis|gstatic)\.com/i.test(html), `${item.id}: blocking preview font`);
  item.previewUrl = path.posix.join(directory, 'preview.html');
  item.previewSha256 = sha256(html);
  await writeFile(localFile(item.previewUrl), html);
  assert.equal(await readFile(localFile(item.url), 'utf8'), original, `${item.id}: full deck modified`);
}
await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
console.log(`Generated ${manifest.items.length} local-font previews; full interactive decks preserved.`);
