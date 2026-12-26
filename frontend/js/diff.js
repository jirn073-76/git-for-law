/** Above this length on either side, two sequences are not aligned: the table grows with the product of both. */
const MAX_TOKENS = 1500;

/** Split a section into its numbered paragraphs "(1)", "(2a)". List items stay with their paragraph. */
export function splitParagraphs(text) {
  return (text ?? '')
    .split(/\n(?=\s*\(\d+[a-z]*\))/)
    .map((paragraph) => paragraph.trim())
    .filter(Boolean);
}

/**
 * Align two sequences along their longest common subsequence.
 * Returns hunks in order: `{ same: [...] }` or `{ removed: [...], added: [...] }`.
 */
function align(a, b) {
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }

  const rows = endA - start;
  const cols = endB - start;
  const width = cols + 1;
  // lengths[i * width + j]: length of the common subsequence of a[start + i..endA] and b[start + j..endB]
  const lengths = new Uint16Array((rows + 1) * width);
  for (let i = rows - 1; i >= 0; i--) {
    for (let j = cols - 1; j >= 0; j--) {
      lengths[i * width + j] = a[start + i] === b[start + j]
        ? lengths[(i + 1) * width + j + 1] + 1
        : Math.max(lengths[(i + 1) * width + j], lengths[i * width + j + 1]);
    }
  }

  const hunks = [];
  const keep = (item) => {
    if (!hunks.at(-1)?.same) hunks.push({ same: [] });
    hunks.at(-1).same.push(item);
  };
  const change = (side, item) => {
    if (!hunks.at(-1)?.removed) hunks.push({ removed: [], added: [] });
    hunks.at(-1)[side].push(item);
  };

  a.slice(0, start).forEach(keep);
  let i = 0;
  let j = 0;
  while (i < rows || j < cols) {
    if (i < rows && j < cols && a[start + i] === b[start + j]) {
      keep(a[start + i]);
      i++;
      j++;
    } else if (j >= cols || (i < rows && lengths[(i + 1) * width + j] >= lengths[i * width + j + 1])) {
      change('removed', a[start + i++]);
    } else {
      change('added', b[start + j++]);
    }
  }
  a.slice(endA).forEach(keep);
  return hunks;
}

const plainLine = (type, text) => ({ type, parts: [{ text, changed: false }] });

/** Old and new wording of one paragraph as two lines with the differing words marked. */
function diffWords(oldText, newText) {
  const oldTokens = oldText.split(/(\s+)/);
  const newTokens = newText.split(/(\s+)/);
  if (Math.max(oldTokens.length, newTokens.length) > MAX_TOKENS) {
    return [plainLine('removed', oldText), plainLine('added', newText)];
  }
  const hunks = align(oldTokens, newTokens);
  const line = (type) => ({
    type,
    parts: hunks
      .map((hunk) => ({ text: (hunk.same ?? hunk[type]).join(''), changed: !hunk.same }))
      .filter((part) => part.text),
  });
  return [line('removed'), line('added')];
}

/**
 * Compare two wordings of a section paragraph by paragraph.
 * Returns lines `{ type: 'same' | 'removed' | 'added', parts: [{ text, changed }] }`.
 * A missing wording is passed as null.
 */
export function diffSection(oldBody, newBody) {
  const oldParagraphs = splitParagraphs(oldBody);
  const newParagraphs = splitParagraphs(newBody);
  const hunks = Math.max(oldParagraphs.length, newParagraphs.length) > MAX_TOKENS
    ? [{ removed: oldParagraphs, added: newParagraphs }]
    : align(oldParagraphs, newParagraphs);

  return hunks.flatMap(({ same, removed, added }) => {
    if (same) return same.map((text) => plainLine('same', text));
    const pairs = Math.min(removed.length, added.length);
    return [
      ...removed.slice(0, pairs).flatMap((text, i) => diffWords(text, added[i])),
      ...removed.slice(pairs).map((text) => plainLine('removed', text)),
      ...added.slice(pairs).map((text) => plainLine('added', text)),
    ];
  });
}
