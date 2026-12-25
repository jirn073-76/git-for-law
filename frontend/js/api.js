/**
 * Failure of an API request.
 *
 * `code` is the code sent by the server (see docs/API.md) or one of
 * `network` (no response), `invalid_response` (not JSON) and `http_error`
 * (error status without an error object). `status` is 0 without a response.
 */
export class ApiError extends Error {
  constructor({ status = 0, code, message = '', reason = '', detail = '' }) {
    super(message || code);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.reason = reason;
    this.detail = detail;
  }
}

/** URLs whose last response was unusable. The server lets browsers cache errors, so a retry must bypass the cache. */
const failedUrls = new Set();

async function request(url) {
  let response;
  let text;
  try {
    response = await fetch(url, { cache: failedUrls.has(url) ? 'reload' : 'default' });
    text = await response.text();
  } catch (cause) {
    throw new ApiError({ code: 'network', message: String(cause) });
  }

  const { status } = response;
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new ApiError({ status, code: 'invalid_response' });
  }
  if (!response.ok) {
    throw new ApiError({ code: 'http_error', ...data?.error, status });
  }
  return data;
}

async function get(path, params) {
  const url = `/api${path}${params ? `?${new URLSearchParams(params)}` : ''}`;
  try {
    const data = await request(url);
    failedUrls.delete(url);
    return data;
  } catch (err) {
    failedUrls.add(url);
    throw err;
  }
}

const lawPath = (abbrev) => `/laws/${encodeURIComponent(abbrev)}`;

export const api = {
  getMeta: () => get('/meta'),
  listLaws: () => get('/laws'),
  getLaw: (abbrev) => get(lawPath(abbrev)),
  getSections: (abbrev, date) => get(`${lawPath(abbrev)}/sections`, { date }),
  getDiff: (abbrev, from, to) => get(`${lawPath(abbrev)}/diff`, { from, to }),
};
