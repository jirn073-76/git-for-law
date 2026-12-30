import { api, ApiError } from './api.js';
import * as render from './render.js';

const SITE_TITLE = 'Git for Law | Austria';
const SEARCH_DELAY_MS = 150;

const content = document.getElementById('content');
const search = document.getElementById('search');
const themeToggle = document.getElementById('theme-toggle');

/* Theme */

function initTheme() {
  let theme;
  try {
    theme = localStorage.getItem('theme');
  } catch {
    // Storage can be blocked; the theme then follows the system setting.
  }
  if (theme !== 'light' && theme !== 'dark') {
    theme = window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  }
  applyTheme(theme);
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  themeToggle.textContent = theme === 'light' ? '◐' : '◑';
  const label = theme === 'light' ? 'Zum dunklen Farbschema wechseln' : 'Zum hellen Farbschema wechseln';
  themeToggle.setAttribute('aria-label', label);
  themeToggle.title = label;
}

function toggleTheme() {
  const theme = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  applyTheme(theme);
  try {
    localStorage.setItem('theme', theme);
  } catch {
    // Not remembered, but applied for this page.
  }
}

/* Data that does not change while the page is open */

let metaRequest = null;
let laws = null;

/** Load /api/meta once and show the totals and the snapshot date in header and footer. */
function loadMeta() {
  metaRequest ??= api.getMeta().then((meta) => {
    document.getElementById('header-stats').innerHTML = render.headerStats(meta);
    document.getElementById('footer-snapshot').textContent = `· Datenstand ${render.formatDate(meta.snapshot_date)}`;
    return meta;
  }).catch((err) => {
    metaRequest = null;
    throw err;
  });
  return metaRequest;
}

/* Routing */

let shownUrl = null;
let viewToken = 0;
let searchTimer = 0;

const currentUrl = () => location.pathname + location.search;

function matchRoute() {
  if (location.pathname === '/') return { show: showList };
  if (location.pathname === '/impressum') return { show: showImpressum };
  const law = location.pathname.match(/^\/law\/([^/]+)\/?$/);
  if (law) {
    try {
      return { show: showDetail, abbrev: decodeURIComponent(law[1]) };
    } catch {
      // Malformed percent-encoding: no such page.
    }
  }
  return { show: showNotFound };
}

/**
 * Show the view for the current address. A view calls `present(html)` to replace
 * the page; the call returns false once the reader has moved on to another view.
 */
async function route({ focus = false } = {}) {
  clearTimeout(searchTimer);
  const token = ++viewToken;
  shownUrl = currentUrl();
  const { show, abbrev } = matchRoute();

  const present = (html, { final = true } = {}) => {
    if (token !== viewToken) return false;
    content.innerHTML = html;
    if (final && focus) focusHeading();
    return true;
  };
  await show(present, abbrev);
}

function navigate(url, options = { focus: true }) {
  if (url !== currentUrl()) history.pushState(null, '', url);
  window.scrollTo(0, 0);
  return route(options);
}

function focusHeading() {
  content.querySelector('h1')?.focus({ preventScroll: true });
}

/** Errors that are not a failed request are bugs: show the failure, but let them reach the console. */
function rethrowUnlessApiError(err) {
  if (!(err instanceof ApiError)) throw err;
}

/* Views */

async function showList(present) {
  document.title = SITE_TITLE;
  try {
    if (!laws) present(render.loadingPage(render.LIST_TITLE), { final: false });
    const [, list] = await Promise.all([loadMeta(), laws ?? api.listLaws()]);
    laws = list;
    if (present(render.listPage(sort))) updateList({ resetPage: true });
  } catch (err) {
    present(render.loadErrorPage(render.LIST_TITLE));
    rethrowUnlessApiError(err);
  }
}

async function showDetail(present, abbrev) {
  document.title = `${abbrev} | ${SITE_TITLE}`;
  present(render.loadingPage(abbrev), { final: false });
  try {
    const [meta, law] = await Promise.all([loadMeta(), api.getLaw(abbrev)]);
    if (!present(render.detailPage(law, meta.snapshot_date)) || !law.versions_list?.length) return;
    openLaw(law);
  } catch (err) {
    if (err.code === 'not_found') {
      present(render.lawMissingPage(abbrev, 'Diese Vorschrift ist im Datenbestand nicht enthalten.'));
    } else if (err.code === 'unavailable') {
      present(render.lawMissingPage(abbrev, 'Diese Vorschrift ist im Datenbestand nicht verfügbar.', err.detail));
    } else {
      present(render.loadErrorPage(abbrev));
    }
    rethrowUnlessApiError(err);
  }
}

async function showImpressum(present) {
  document.title = `Impressum | ${SITE_TITLE}`;
  present(render.impressumPage());
  // The legal notice stays readable when the data cannot be loaded.
  const status = document.getElementById('data-status');
  try {
    status.innerHTML = render.dataStatus(await loadMeta());
  } catch (err) {
    status.innerHTML = render.loadError('page');
    rethrowUnlessApiError(err);
  }
}

async function showNotFound(present) {
  document.title = `Seite nicht gefunden | ${SITE_TITLE}`;
  present(render.notFoundPage());
  try {
    await loadMeta();
  } catch (err) {
    rethrowUnlessApiError(err);
  }
}

/* List: search and sorting */

const collator = new Intl.Collator('de');
const byName = (a, b) => collator.compare(a.abbrev, b.abbrev);
const COMPARE = {
  name: byName,
  versions: (a, b) => b.versions - a.versions || byName(a, b),
  sections: (a, b) => b.sections - a.sections || byName(a, b),
};
let sort = 'name';
// Full-universe corpora have ~15,000 laws; rendering them all at once blocks the page for seconds.
const PAGE_SIZE = 300;
let pageIndex = 0;

function updateList({ resetPage = false } = {}) {
  const query = search.value.trim();
  const needle = query.toLowerCase();
  const hits = laws
    .filter((law) => `${law.abbrev.replaceAll('_', ' ')}\n${law.abbrev}\n${law.name}`.toLowerCase().includes(needle))
    .sort(COMPARE[sort]);
  const pages = Math.max(1, Math.ceil(hits.length / PAGE_SIZE));
  pageIndex = resetPage ? 0 : Math.min(Math.max(pageIndex, 0), pages - 1);
  document.getElementById('hit-count').textContent = render.hitCount(hits.length, laws.length, query);
  const slice = hits.slice(pageIndex * PAGE_SIZE, (pageIndex + 1) * PAGE_SIZE);
  document.getElementById('law-list').innerHTML =
    render.lawList(slice, query) + render.pagination(pages, pageIndex + 1, hits.length);
}

function goToPage(target) {
  pageIndex = target === 'prev' ? pageIndex - 1 : target === 'next' ? pageIndex + 1 : Number(target) - 1;
  updateList();
  document.getElementById('hit-count')?.scrollIntoView({ block: 'start' });
}

function onSearch() {
  if (location.pathname !== '/') {
    // Clearing the field on another page is no search.
    if (search.value.trim()) navigate('/', { focus: false });
  } else if (document.getElementById('law-list')) {
    updateList({ resetPage: true });
  }
}

function setSort(key) {
  sort = key;
  content.querySelectorAll('.sort-opt').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.sort === key));
  });
  updateList({ resetPage: true });
}

/* Detail: selected versions */

let currentLaw = null;
/** Version dates chosen in the two selects; one date shows its text, two different dates their diff. */
let selection = { from: '', to: '' };
/** The version a shift-click is compared with. */
let anchor = '';
let resultToken = 0;

const findVersion = (date) => currentLaw.versions_list.find((version) => version.fassung_vom === date);

function openLaw(law) {
  currentLaw = law;
  const params = new URLSearchParams(location.search);
  selection = { from: params.get('from') ?? '', to: params.get('to') ?? '' };
  if (!selection.from && !selection.to) {
    selection.to = law.shown_fassung_vom ?? law.versions_list[0].fassung_vom;
  }
  anchor = selection.to || selection.from;
  return showSelection();
}

function select(from, to) {
  selection = { from, to };
  const query = new URLSearchParams(Object.entries(selection).filter(([, date]) => date)).toString();
  history.replaceState(null, '', render.lawUrl(currentLaw.abbrev) + (query && `?${query}`));
  shownUrl = currentUrl();
  return showSelection();
}

function onVersionClick(date, compare) {
  if (compare && date !== anchor) {
    const [older, newer] = [anchor, date].sort();
    return select(older, newer);
  }
  anchor = date;
  return select('', date);
}

function onVersionSelect() {
  const from = document.getElementById('diff-from').value;
  const to = document.getElementById('diff-to').value;
  anchor = to || from;
  return select(from, to);
}

/** Load and show the text or the diff for the current selection. */
async function showSelection() {
  const token = ++resultToken;
  const law = currentLaw;
  const { from, to } = selection;
  const result = document.getElementById('result');

  document.getElementById('diff-from').value = from;
  document.getElementById('diff-to').value = to;
  content.querySelectorAll('.change-node').forEach((node) => {
    node.setAttribute('aria-pressed', String(node.dataset.date === from || node.dataset.date === to));
  });

  const date = to || from;
  if (!date) {
    result.innerHTML = render.nothingSelected();
    return;
  }
  result.innerHTML = render.loading();
  let html;
  let failure;
  try {
    if (from && to && from !== to) {
      const { changed_sections: changed } = await api.getDiff(law.abbrev, from, to);
      if (token === resultToken) html = render.diff(law, findVersion(from), findVersion(to), changed);
    } else {
      const sections = await api.getSections(law.abbrev, date);
      if (token === resultToken) html = render.fassung(law, findVersion(date), sections);
    }
  } catch (err) {
    failure = err;
    html = ['version_not_found', 'invalid_date'].includes(err.code)
      ? render.errorMessage(err.message)
      : render.loadError('result');
  }
  if (token === resultToken) result.innerHTML = html;
  if (failure) rethrowUnlessApiError(failure);
}

/* Events */

const isPlainClick = (event) => event.button === 0
  && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;

function onClick(event) {
  const link = event.target.closest('a[href^="/"]');
  if (link) {
    if (isPlainClick(event)) {
      event.preventDefault();
      navigate(link.getAttribute('href'));
    }
    return;
  }
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.date) {
    onVersionClick(button.dataset.date, event.shiftKey);
  } else if (button.dataset.sort) {
    setSort(button.dataset.sort);
  } else if (button.dataset.page) {
    goToPage(button.dataset.page);
  } else if (button.dataset.retry === 'page') {
    route({ focus: true });
  } else if (button.dataset.retry === 'result') {
    document.getElementById('result').focus({ preventScroll: true });
    showSelection();
  }
}

function onChange(event) {
  if (event.target.id === 'diff-from' || event.target.id === 'diff-to') {
    onVersionSelect();
  } else if (event.target.id === 'jump-select') {
    document.getElementById(event.target.value)?.scrollIntoView({ block: 'start' });
  }
}

initTheme();
themeToggle.addEventListener('click', toggleTheme);
search.addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(onSearch, SEARCH_DELAY_MS);
});
document.addEventListener('click', onClick);
content.addEventListener('change', onChange);
window.addEventListener('popstate', () => {
  // Following the skip link changes only the fragment.
  if (currentUrl() !== shownUrl) route({ focus: true });
});
route();
