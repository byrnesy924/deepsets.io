/** The selected artist lives in `?node=<id>` and an open link in `?edge=<type>:<a>-><b>`, so a
 * view can be shared or bookmarked. */
function read(search: string, param: string): string | null {
  const value = new URLSearchParams(search).get(param);
  return value === null || value === '' ? null : value;
}

export const readNodeParam = (search: string) => read(search, 'node');
export const readEdgeParam = (search: string) => read(search, 'edge');

/** Path + query + hash for `history.replaceState`, with each parameter set or removed. */
function withParams(href: string, params: Record<string, string | null>): string {
  const url = new URL(href);
  for (const [name, value] of Object.entries(params)) {
    if (value === null) url.searchParams.delete(name);
    else url.searchParams.set(name, value);
  }
  return `${url.pathname}${url.search}${url.hash}`;
}

export const withNodeParam = (href: string, node: string | null) => withParams(href, { node });
export const withViewParams = (href: string, node: string | null, edge: string | null) =>
  withParams(href, { node, edge });
