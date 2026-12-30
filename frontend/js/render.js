/** HTML for every view. All functions return strings; every value from outside goes through esc(). */

import { diffSection, splitParagraphs } from './diff.js';

export const LIST_TITLE = 'Bundesvorschriften';

const MAX_CHANGED_SHOWN = 8;
const MAX_MISSING_SHOWN = 10;

const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

/** Escape a value for use in HTML text and in quoted attribute values. */
export function esc(value) {
  return value === null || value === undefined
    ? ''
    : String(value).replace(/[&<>"']/g, (char) => ENTITIES[char]);
}

// 'min2' groups from five digits on: 1339, but 23 483.
const numberFormat = new Intl.NumberFormat('de-AT', { useGrouping: 'min2' });
const formatNumber = (n) => numberFormat.format(n ?? 0);
const countOf = (n, one, many) => `${formatNumber(n)} ${n === 1 ? one : many}`;
const versionCount = (n) => countOf(n, 'Fassung', 'Fassungen');
const sectionCount = (n) => countOf(n, 'Paragraf', 'Paragrafen');

/** '2026-05-15' -> '15.05.2026' */
export const formatDate = (iso) => iso.split('-').reverse().join('.');

export const lawUrl = (abbrev) => `/law/${encodeURIComponent(abbrev)}`;

const externalLink = (url, label) => `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(label)}</a>`;

/* Building blocks */

const heading = (text, extra = '') => `<h1 tabindex="-1">${esc(text)}${extra}</h1>`;

export const loading = () => `
  <div class="loading" role="status" aria-live="polite">
    <div class="spinner"></div>
    <p>Wird geladen …</p>
  </div>`;

export const loadingPage = (title) => heading(title) + loading();

/** `retry` names what the button reloads: 'page' or 'result'. */
export const loadError = (retry) => `
  <div class="error" role="alert">
    <p>Die Daten konnten nicht geladen werden.</p>
    <button type="button" class="button" data-retry="${esc(retry)}">Erneut versuchen</button>
  </div>`;

export const errorMessage = (message) => `<div class="error" role="alert"><p>${esc(message)}</p></div>`;

export const loadErrorPage = (title) => heading(title) + loadError('page');

export const lawMissingPage = (abbrev, message, detail) => `
  ${heading(abbrev)}
  <div class="error" role="alert">
    <p>${esc(message)}</p>
    ${detail ? `<p class="error-detail">${esc(detail)}</p>` : ''}
  </div>
  <p class="page-back"><a href="/" class="back-link">Alle Vorschriften</a></p>`;

export const notFoundPage = () => `
  <div class="error" role="alert">${heading('Seite nicht gefunden.')}</div>
  <p class="page-back"><a href="/" class="back-link">Zur Startseite</a></p>`;

const syntheticMark = (law) => (law.synthetic
  ? '<span class="synthetic-mark" title="Kein offizielles Kurzwort, plausibel ergänzt">*</span>'
  : '');

/* Header */

export function headerStats(meta) {
  const { laws, versions, sections } = meta.counts;
  const item = (name, value, label) => `
    <span class="hs-item" data-stat="${name}">
      <span class="hs-value">${esc(value)}</span> <span class="hs-label">${label}</span>
    </span>`;
  return [
    item('laws', formatNumber(laws), 'Vorschriften'),
    item('versions', formatNumber(versions), 'Fassungen'),
    item('sections', formatNumber(sections), 'Paragrafen'),
    `<span class="hs-item" data-stat="snapshot">
      <span class="hs-label">Datenstand</span> <span class="hs-value">${esc(formatDate(meta.snapshot_date))}</span>
    </span>`,
  ].join('<span class="hs-sep" aria-hidden="true">·</span>');
}

/* List */

// Directory keys of instruments without an official abbreviation are title slugs.
export const displayAbbrev = (abbrev) => (abbrev.includes('_') ? abbrev.replaceAll('_', ' ') : abbrev);

const SORT_LABELS = { name: 'Name', versions: 'Fassungen', sections: 'Paragrafen' };

export function listPage(sort) {
  const buttons = Object.entries(SORT_LABELS).map(([key, label]) => `
    <button type="button" class="sort-opt" data-sort="${key}" aria-pressed="${key === sort}">${label}</button>`);
  return `
    <div class="list-head">
      ${heading(LIST_TITLE)}
      <p class="hit-count" id="hit-count" role="status" aria-live="polite"></p>
      <div class="sort-bar" role="group" aria-labelledby="sort-label">
        <span class="sort-label" id="sort-label">Sortieren nach:</span>
        ${buttons.join('<span class="sort-sep" aria-hidden="true">|</span>')}
      </div>
    </div>
    <div id="law-list"></div>`;
}

export const hitCount = (hits, total, query) => (query
  ? `${formatNumber(hits)} von ${countOf(total, 'Vorschrift', 'Vorschriften')}`
  : countOf(total, 'Vorschrift', 'Vorschriften'));

export function pagination(pages, current, total) {
  if (pages <= 1) return '';
  return `<nav class="pagination" aria-label="Seiten der Liste">
    <button type="button" data-page="prev" ${current <= 1 ? 'disabled' : ''}>Zurück</button>
    <span id="page-info">Seite ${current} von ${pages}</span>
    <button type="button" data-page="next" ${current >= pages ? 'disabled' : ''}>Weiter</button>
  </nav>`;
}

export function lawList(laws, query) {
  if (!laws.length) {
    return `<p class="notice">${query
      ? `Keine Vorschrift gefunden für „${esc(query)}“.`
      : 'Der Datenbestand enthält keine Vorschriften.'}</p>`;
  }
  return `<ul class="law-grid">${laws.map(lawCard).join('')}</ul>`;
}

const lawCard = (law) => `
  <li>
    <a class="law-card" href="${esc(lawUrl(law.abbrev))}">
      <span class="abbrev">${esc(displayAbbrev(law.abbrev))}${syntheticMark(law)}</span>
      ${law.name ? `<span class="law-name" title="${esc(law.name)}">${esc(law.name)}</span>` : ''}
      <span class="meta">
        <span class="card-versions">${versionCount(law.versions)}</span>
        <span class="card-sections">${sectionCount(law.sections)}</span>
        ${law.completeness === 'incomplete'
          ? '<span class="card-incomplete" title="Versionsgeschichte unvollständig">unvollständig</span>'
          : ''}
      </span>
    </a>
  </li>`;

/* Detail */

const isUndetermined = (version) => version.status === 'undetermined';

const dateLabel = (version) => (isUndetermined(version) ? 'Inkrafttreten offen' : version.fassung_vom);

const versionTitle = (version) => (isUndetermined(version)
  ? 'Fassung, Inkrafttreten offen'
  : `Fassung vom ${version.fassung_vom}`);

function badge(version, snapshot) {
  switch (version.status) {
    case 'latest_at_snapshot':
      return `<span class="badge" title="Jüngste Fassung im Datenbestand">Stand ${esc(formatDate(snapshot))}</span>
        <span class="sr-only">(Jüngste Fassung im Datenbestand)</span>`;
    case 'future':
      return '<span class="badge">künftig</span>';
    default:
      return '';
  }
}

export function detailPage(law, snapshot) {
  const versions = law.versions_list ?? [];
  return `
    <div class="detail-page">
      <div class="detail-sidebar">
        <a href="/" class="back-link">Alle Vorschriften</a>
        <div class="detail-header">
          ${heading(displayAbbrev(law.abbrev), syntheticMark(law))}
          ${law.name ? `<p class="full-name">${esc(law.name)}</p>` : ''}
          ${law.synthetic ? '<p class="synthetic-note">* Kein offizielles Kurzwort, plausibel ergänzt</p>' : ''}
        </div>
        ${versions.length ? timeline(versions, snapshot) : ''}
      </div>
      <div class="detail-main">
        ${completenessNote(law)}
        ${versions.length
          ? `${versionRange(law, versions)}${versionSelects(versions)}<div id="result" tabindex="-1"></div>`
          : '<p class="notice">Für diese Vorschrift sind keine Fassungen gespeichert.</p>'}
      </div>
    </div>`;
}

const timeline = (versions, snapshot) => `
  <h2 class="sidebar-header" id="timeline-title">${versionCount(versions.length)}</h2>
  <p class="sidebar-hint">Klick zeigt den Text einer Fassung. Vergleich: Umschalt+Klick oder Von/Bis.</p>
  <div class="timeline-scroll">
    <ol class="change-graph" aria-labelledby="timeline-title">
      ${versions.map((version) => `<li>${versionButton(version, snapshot)}</li>`).join('')}
    </ol>
  </div>`;

function versionButton(version, snapshot) {
  const labels = (version.changed_sections ?? []).slice(0, MAX_CHANGED_SHOWN);
  const more = (version.changed_count ?? 0) - labels.length;
  const changed = labels.length ? `
    <span class="changed-sections">
      <span class="sr-only">Geändert:</span>
      ${labels.map((label) => `<span class="cs-tag">${esc(label)}</span>`).join(' ')}
      ${more > 0 ? `<span class="cs-more">+${formatNumber(more)} mehr</span>` : ''}
    </span>` : '';
  return `
    <button type="button" class="change-node" data-date="${esc(version.fassung_vom)}" aria-pressed="false">
      <span class="fassung-date">${esc(dateLabel(version))} ${badge(version, snapshot)}</span>
      ${version.aenderung ? `<span class="bgbl">${esc(version.aenderung)}</span>` : ''}
      ${changed}
      <span class="sections-count">${sectionCount(version.sections)}</span>
    </button>`;
}

const EVIDENCE = {
  ris_listing: ' laut Abgleich mit dem RIS',
  second_harvest: ' laut einem zweiten Datenabzug',
};

function completenessNote(law) {
  if (law.completeness === 'complete') {
    return '<p class="completeness-note">Fassungsdaten mit dem RIS abgeglichen</p>';
  }
  if (law.completeness !== 'incomplete') {
    return '<p class="completeness-note">Fassungsdaten nicht mit dem RIS abgeglichen</p>';
  }
  const missing = law.missing_versions ?? [];
  const more = missing.length - MAX_MISSING_SHOWN;
  return `
    <div class="incomplete-note" role="note">
      <p><strong>Versionsgeschichte unvollständig: ${versionCount(missing.length)}
        ${missing.length === 1 ? 'fehlt' : 'fehlen'}</strong>${EVIDENCE[law.completeness_evidence] ?? ''}.</p>
      <p>Nicht enthalten: ${missing.slice(0, MAX_MISSING_SHOWN).map(esc).join(', ')}${more > 0
        ? ` und ${formatNumber(more)} weitere` : ''}</p>
    </div>`;
}

function versionRange(law, versions) {
  const oldest = dateLabel(versions.at(-1));
  const newest = law.newest_fassung_vom ?? dateLabel(versions[0]);
  return `
    <p class="version-count">
      Älteste: <strong>${esc(oldest)}</strong> · Neueste: <strong>${esc(newest)}</strong> · ${versionCount(versions.length)}
    </p>`;
}

const OPTION_SUFFIX = { latest_at_snapshot: ' (Stand)', future: ' (künftig)' };

function versionSelects(versions) {
  const options = versions.map((version) => {
    const label = dateLabel(version) + (OPTION_SUFFIX[version.status] ?? '');
    return `<option value="${esc(version.fassung_vom)}">${esc(label)}</option>`;
  }).join('');
  const select = (id, label) => `
    <span class="control">
      <label for="${id}">${label}</label>
      <select id="${id}"><option value="">—</option>${options}</select>
    </span>`;
  return `
    <div class="diff-controls" role="group" aria-label="Fassungen vergleichen">
      ${select('diff-from', 'Von')}
      ${select('diff-to', 'Bis')}
    </div>`;
}

export const nothingSelected = () => '<p class="notice">Eine Fassung oder zwei Fassungen zum Vergleich auswählen.</p>';

const risUrl = (gsn, date) => 'https://www.ris.bka.gv.at/GeltendeFassung.wxe'
  + `?Abfrage=Bundesnormen&Gesetzesnummer=${encodeURIComponent(gsn)}&FassungVom=${encodeURIComponent(date)}`;

export function fassung(law, version, sections) {
  const options = sections.map((section, i) => `<option value="section-${i}">${esc(section.heading)}</option>`);
  return `
    <div class="fassung-header">
      <h2>${esc(displayAbbrev(law.abbrev))}: ${esc(versionTitle(version))}</h2>
      ${law.gsn && !isUndetermined(version)
        ? externalLink(risUrl(law.gsn, version.fassung_vom), 'Diese Fassung im RIS') : ''}
      <span class="jump">
        <label for="jump-select">Springe zu</label>
        <select id="jump-select"><option value="">—</option>${options.join('')}</select>
        <span class="section-count">${sectionCount(sections.length)}</span>
      </span>
    </div>
    ${sections.map(sectionText).join('') || '<p class="notice">Für diese Fassung ist kein Text gespeichert.</p>'}`;
}

const sectionText = (section, i) => `
  <section class="law-section" id="section-${i}">
    <h3>${esc(section.heading)}</h3>
    ${section.blocks?.length
      ? section.blocks.map(sectionBlock).join('')
      : splitParagraphs(section.body).map((text) => `<p class="absatz">${esc(text)}</p>`).join('')}
  </section>`;

function sectionBlock(block) {
  if (block.type === 'table') return tableBlock(block);
  if (block.type === 'list') {
    return (block.items || []).map((item) => {
      const symbol = item.symbol ? `${item.symbol} ` : '';
      return `<p class="absatz">${esc(symbol + (item.text || ''))}</p>`;
    }).join('');
  }
  return `<p class="absatz">${esc(block.text || '')}</p>`;
}

function tableBlock(block) {
  const rows = block.rows || [];
  // A first row with a colspan is a grouped header, and the row below it belongs to the header too.
  const headCount = rows[0]?.some((cell) => (cell.colspan || 1) > 1) ? 2 : 1;
  const cell = (c, tag) => {
    // Numbers must not break across lines; the wrapper scrolls instead.
    const cls = /^[\d.,\s-]+$/.test(c.text) ? ' class="num"' : '';
    return `<${tag}${cls} colspan="${c.colspan || 1}" rowspan="${c.rowspan || 1}">${esc(c.text)}</${tag}>`;
  };
  const header = rows.slice(0, headCount)
    .map((row) => `<tr>${row.map((c) => cell(c, 'th')).join('')}</tr>`).join('');
  const body = rows.slice(headCount)
    .map((row) => `<tr>${row.map((c) => cell(c, 'td')).join('')}</tr>`).join('');
  return `<div class="table-wrap"><table class="law-table"><thead>${header}</thead><tbody>${body}</tbody></table></div>`;
}

/* Diff */

const CHANGE_LABELS = { added: 'hinzugefügt', removed: 'entfernt', modified: 'geändert' };
const LINE_PREFIX = { same: ' ', removed: '-', added: '+' };
const WORD_TAG = { removed: 'del', added: 'ins' };

export function diff(law, from, to, changedSections) {
  const sections = changedSections.map((section) => ({
    ...section,
    lines: diffSection(section.old_body, section.new_body),
  }));
  const countLines = (type) => sections.reduce(
    (sum, { lines }) => sum + lines.filter((line) => line.type === type).length, 0);

  const header = `
    <div class="fassung-header">
      <h2>${esc(displayAbbrev(law.abbrev))}: Vergleich ${esc(dateLabel(from))} → ${esc(dateLabel(to))}</h2>
    </div>`;
  if (!sections.length) {
    return `${header}<p class="notice">Keine Unterschiede zwischen diesen Fassungen.</p>`;
  }
  return `
    ${header}
    <p class="diff-stats">${sectionCount(sections.length)} geändert,
      ${countOf(countLines('added'), 'Absatz', 'Absätze')} hinzugefügt,
      ${formatNumber(countLines('removed'))} entfernt</p>
    ${sections.map(diffSectionBlock).join('')}`;
}

const diffSectionBlock = ({ heading: title, change, lines }) => `
  <section class="diff-section">
    <h3>@@ ${esc(title)} @@ <span class="change-label">${CHANGE_LABELS[change] ?? ''}</span></h3>
    ${lines.map(diffLine).join('')}
  </section>`;

function diffLine({ type, parts }) {
  const tag = WORD_TAG[type];
  const text = parts.map((part) => (part.changed ? `<${tag}>${esc(part.text)}</${tag}>` : esc(part.text))).join('');
  return `<div class="diff-line diff-line-${type}">${LINE_PREFIX[type]} ${text}</div>`;
}

/* Impressum */

const EXCLUSION_REASONS = {
  no_repository: 'keine lesbaren Daten',
  no_versions: 'keine lesbaren Daten',
  unreadable_version: 'keine lesbaren Daten',
  truncated: 'jüngste Fassungen fehlen',
};

/** The part of the Impressum that depends on /api/meta. */
export function dataStatus(meta) {
  const { counts, excluded = [] } = meta;
  const { complete, incomplete, unchecked } = counts.completeness;
  const excludedItems = excluded.map((law) => `
    <li><strong>${esc(law.abbrev)}</strong>${law.name ? ` ${esc(law.name)}` : ''}:
      ${EXCLUSION_REASONS[law.reason] ?? 'nicht verfügbar'}</li>`);
  return `
    <p>Datenstand: <strong>${esc(formatDate(meta.snapshot_date))}</strong>.
      Spätere Änderungen sind nicht enthalten. Ob eine Vorschrift am Stichtag noch in Kraft war,
      geht aus den Daten nicht hervor.</p>
    <p>Enthalten: ${countOf(counts.laws, 'Vorschrift', 'Vorschriften')} mit ${versionCount(counts.versions)}.</p>
    <p>Abgleich der Fassungsdaten:</p>
    <ul>
      <li>mit dem RIS abgeglichen: ${formatNumber(complete)}</li>
      <li>Versionsgeschichte unvollständig: ${formatNumber(incomplete)}</li>
      <li>nicht mit dem RIS abgeglichen: ${formatNumber(unchecked)}</li>
    </ul>
    <p>Nicht in den Datenbestand aufgenommen: ${countOf(counts.excluded, 'Vorschrift', 'Vorschriften')}.</p>
    ${excluded.length ? `
      <details>
        <summary>Liste der nicht aufgenommenen Vorschriften</summary>
        <ul>${excludedItems.join('')}</ul>
      </details>` : ''}`;
}

export const impressumPage = () => `
  <div class="impressum">
    ${heading('Impressum')}

    <section>
      <h2>Datenquelle und Lizenz</h2>
      <p>
        Die Texte stammen aus der Anwendung „Bundesrecht konsolidiert“ des
        ${externalLink('https://www.ris.bka.gv.at/', 'RIS (Rechtsinformationssystem des Bundes)')},
        herausgegeben vom Bundeskanzleramt der Republik Österreich. Sie wurden über die
        ${externalLink('https://data.bka.gv.at/ris/api/v2.6/Bundesrecht', 'RIS-OGD-Schnittstelle')}
        abgerufen und werden unter
        ${externalLink('https://creativecommons.org/licenses/by/4.0/deed.de',
          'Creative Commons Namensnennung 4.0 International (CC BY 4.0)')}
        verwendet.
      </p>
      <p class="attribution">Datenquelle: RIS – Rechtsinformationssystem des Bundes, Bundeskanzleramt, CC BY 4.0</p>
      <p>
        Die Texte wurden maschinell aus den RIS-Dokumenten ausgelesen, in Paragrafen zerlegt und je Fassung
        gespeichert. Dabei entstehen Fehler.
      </p>
      <p>
        Die hier gezeigten Fassungen sind nicht authentisch. Rechtlich verbindlich ist ausschließlich der
        Wortlaut in den authentischen Anwendungen des RIS, etwa „Bundesgesetzblatt authentisch“. Keine Gewähr
        für Richtigkeit, Aktualität und Vollständigkeit; aus den Informationen können keine Rechtsansprüche
        abgeleitet werden.
      </p>
    </section>

    <section>
      <h2>Bekannte Einschränkungen</h2>
      <ul>
        <li>Tabellen innerhalb von Bestimmungen fehlen.</li>
        <li>Gelten mehrere gleich bezeichnete Bestimmungen nebeneinander (etwa Übergangsartikel mehrerer
          Novellen), ist nur eine davon enthalten.</li>
        <li>Abschnitts- und Paragrafenüberschriften sind teilweise zu einer Zeile zusammengezogen.</li>
        <li>Eine Fassung entsteht nur an Tagen, an denen eine Bestimmung in Kraft tritt. Tritt eine Bestimmung
          bloß außer Kraft, zeigt sich das erst in der nächsten Fassung.</li>
        <li>Die Zeile unter dem Datum einer Fassung ist das RIS-Feld „Kundmachungsorgan“ einer an diesem Tag
          in Kraft getretenen Bestimmung, nicht notwendig die Novelle, die alle Änderungen bewirkt hat.</li>
        <li>Nur für einen Teil der Vorschriften ist geprüft, ob alle im RIS dokumentierten Fassungen
          enthalten sind (siehe Datenstand).</li>
      </ul>
    </section>

    <section>
      <h2>Datenstand</h2>
      <div id="data-status">${loading()}</div>
    </section>

    <section>
      <h2>Weshalb das Ganze?</h2>
      <p>
        In der Software Entwicklung wird, aus gutem Grund, immer klar dokumentiert welcher Entwickler weshalb eine
        gewisse Änderung durchgeführt hat. Diese Dokumentation passiert in Form einer sogenannten "Commit Message" - man sieht
        zu jeder Zeile Code die gesamte Änderungshistorie, d. h. wieso und durch wen Änderungen durchgeführt wurden.
      </p>
      <p>
        Beim Besuch einer juristischen Vorlesung kam mir der Gedanke, dass dieses Konzept
        auch für unsere Rechtstexte sympathisch wäre. Deshalb habe ich Git for Law Austria gebaut, jede Fassung eines Gesetzes
        ist hier wie ein Commit dargestellt.
      </p>
      <p>
        Die Autoren des Commits wären in dieser Analogie die entsprechenden Verwaltungslegisten / Abgeordnete (Abänderungsanträge) / etc.,
        die "Commit Messages" wären z. B. die Erwägungsgründe. Das sind alles jedoch Daten, die in einer strukturierten bzw. leicht maschinenlesbaren Form (noch) nicht vorliegen.
      </p>
      <p>
        Es handelt sich hierbei also um ein persönliches Experiment an der Schnittstelle
        zwischen Recht und Technik.
      </p>
      <p>Quellcode: <a href="https://github.com/jirn073-76/git-for-law" target="_blank" rel="noopener">https://github.com/jirn073-76/git-for-law</a> (AGPL-3.0)</p>
    </section>

    <section>
      <h2>Offenlegung gemäß §&nbsp;25 Mediengesetz</h2>
      <p>
        <strong>Verantwortlicher:</strong><br>
        Ing. Dionis Ramadani, BSc MSc LL.M.<br>
        <a href="mailto:d.ramadani@ieee.org">d.ramadani@ieee.org</a>
      </p>
    </section>

    <p class="page-back"><a href="/" class="back-link">Alle Vorschriften</a></p>
  </div>`;
