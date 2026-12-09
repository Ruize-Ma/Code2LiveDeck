import { defineConfig } from 'vite';
import { readFileSync } from 'node:fs';

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const httpsUrl = value => {
  try { const url = new URL(value); return url.protocol === 'https:' ? url.href : null; }
  catch { return null; }
};
const icons = {
  paper: '<path d="M7 3h7l4 4v14H7zM14 3v5h5M10 12h5M10 16h5"/>',
  code: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 20"/>',
  dataset: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  models: '<path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10M7 4l10 6v5"/>',
  benchmark: '<path d="M4 20h16M7 16V9m5 7V4m5 12v-5"/>',
};
const resources = [['paper', 'Paper'], ['code', 'Code'], ['dataset', 'Dataset'], ['models', 'Models'], ['benchmark', 'Benchmark']];

function fillSlot(html, id, contents) {
  const slot = new RegExp(`(<(div|p|pre)\\b[^>]*\\bid="${id}"[^>]*>)\\s*(<\\/\\2>)`);
  if (!slot.test(html)) throw new Error(`Missing project content slot: ${id}`);
  return html.replace(slot, (_, open, tag, close) => `${open}${contents}${close}`);
}

function projectContent() {
  return {
    name: 'project-content',
    transformIndexHtml: {
      order: 'post',
      handler(html, context) {
        const site = JSON.parse(readFileSync(new URL('./public/data/site.json', import.meta.url), 'utf8'));
        const paper = JSON.parse(readFileSync(new URL('./public/data/research.json', import.meta.url), 'utf8'));
        const research = {
          authors: paper.authors.map(({ name, affiliationIds, equalContribution, corresponding, projectLeader, url }) => ({ name, affiliationIds, equalContribution, corresponding, projectLeader, url })),
          affiliations: paper.affiliations,
          authorNotes: paper.authorNotes,
          abstract: paper.abstract,
        };
        const authors = research.authors.map(author => {
          const url = httpsUrl(author.url), tag = url ? 'a' : 'span';
          const attributes = url ? ` href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer"` : '';
          const mark = `${author.affiliationIds.join(',')}${author.equalContribution ? '*' : ''}${author.corresponding ? '†' : ''}${author.projectLeader ? '‡' : ''}`;
          return `<${tag} class="author"${attributes}>${escapeHtml(author.name)}<sup>${escapeHtml(mark)}</sup></${tag}>`;
        }).join('');
        const affiliations = research.affiliations.map(({ id, name }) => `<span><sup>${escapeHtml(id)}</sup> ${escapeHtml(name)}</span>`).join('');
        const links = resources.map(([key, name]) => {
          const url = httpsUrl(site.links?.[key]), tag = url ? 'a' : 'span';
          const attributes = url ? ` href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer"` : '';
          const icon = `<span aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">${icons[key]}</svg></span>`;
          return `<${tag} class="resource-pill${url ? ' available' : ''}"${attributes}>${icon}<span>${name}</span>${url ? '' : '<small>Coming soon</small>'}</${tag}>`;
        }).join('') + '<a class="resource-pill live" href="#showcase"><span>▶</span>Live showcases</a>';
        html = fillSlot(html, 'author-list', authors);
        html = fillSlot(html, 'affiliation-list', affiliations);
        html = fillSlot(html, 'author-notes', escapeHtml(research.authorNotes.en));
        html = fillSlot(html, 'hero-resources', links);
        html = fillSlot(html, 'abstract-text', escapeHtml(research.abstract.en));
        html = fillSlot(html, 'citation', escapeHtml(site.citation));
        if (site.citation) html = html.replace('id="citation-block" hidden', 'id="citation-block"');

        const data = JSON.stringify({ site, research }).replace(/</g, '\\u003c');
        const tags = [{ tag: 'script', attrs: { id: 'project-data', type: 'application/json' }, children: data, injectTo: 'head' }];
        const canonical = httpsUrl(site.canonicalUrl);
        if (canonical && site.deploymentStatus === 'published') tags.push({ tag: 'link', attrs: { rel: 'canonical', href: canonical }, injectTo: 'head' });
        const hero = context.bundle && Object.values(context.bundle).find(chunk => chunk.type === 'chunk' && Object.keys(chunk.modules).some(id => id.endsWith('/src/hero.js')));
        const heroUrl = hero ? `./${hero.fileName}` : context.server ? '/src/hero.js' : null;
        if (heroUrl) tags.push({ tag: 'link', attrs: { rel: 'modulepreload', href: heroUrl, crossorigin: '', fetchpriority: 'high' }, injectTo: 'head-prepend' });
        return { html, tags };
      },
    },
  };
}

export default defineConfig({ base: './', plugins: [projectContent()], build: { target: 'es2022' } });
