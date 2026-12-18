import { marked } from 'marked';
import DOMPurify from 'dompurify';

const EXT_ICON_SVG =
  '<svg class="md-ext-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';

marked.setOptions({
  gfm: true,
  breaks: true,
});

const renderer = new marked.Renderer();
const origTable = renderer.table.bind(renderer);
renderer.table = (token) => {
  return `<div class="md-table-wrap">${origTable(token)}</div>`;
};
renderer.link = ({ href, title, tokens }) => {
  const safeHref = String(href || '').trim();
  const label = renderer.parser.parseInline(tokens);
  const titleAttr = title ? ` title="${title.replace(/"/g, '&quot;')}"` : '';
  if (/^https?:\/\//i.test(safeHref)) {
    return `<a class="md-ext-link" href="${safeHref}" target="_blank" rel="noopener noreferrer"${titleAttr}><span>${label}</span>${EXT_ICON_SVG}</a>`;
  }
  if (safeHref.startsWith('/api/chat/download/')) {
    return `<a href="${safeHref}" target="_blank" rel="noopener noreferrer"${titleAttr}>${label}</a>`;
  }
  return `<a href="${safeHref}"${titleAttr}>${label}</a>`;
};

export function renderSafeMarkdown(raw: string): string {
  if (!raw) return '';
  const html = marked.parse(raw, { renderer }) as string;
  return DOMPurify.sanitize(html, {
    ADD_ATTR: ['target', 'rel', 'class', 'aria-hidden'],
    ADD_TAGS: ['svg', 'path', 'polyline', 'line'],
  });
}
