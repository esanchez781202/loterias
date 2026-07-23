/**
 * api.ts — Helpers de fetch con token Bearer opcional.
 *
 * Para evitar dependencia circular (api → auth → api),
 * el token se inyecta desde fuera mediante setTokenProvider().
 * app.ts lo inicializa tras arrancar Keycloak.
 */

let _tokenProvider: (() => string | undefined) | null = null;

/** Registra la función que devuelve el token activo (llamar desde app.ts). */
export function setTokenProvider(fn: () => string | undefined): void {
  _tokenProvider = fn;
}

function authHdr(): Record<string, string> {
  const tok = _tokenProvider?.();
  return tok ? { Authorization: `Bearer ${tok}` } : {};
}

export async function api(path: string): Promise<any> {
  const ctrl = new AbortController();
  const tid  = setTimeout(() => ctrl.abort(), 10_000);
  try {
    const r = await fetch(path, { signal: ctrl.signal, headers: authHdr() });
    clearTimeout(tid);
    if (r.status === 401) throw Object.assign(new Error(`HTTP 401 en ${path}`), { status: 401 });
    if (!r.ok) throw new Error(`HTTP ${r.status} en ${path}`);
    return r.json();
  } catch (e: any) {
    clearTimeout(tid);
    if (e.name === 'AbortError')
      throw new Error(`Timeout — el servidor no responde (${path})`);
    throw e;
  }
}

export async function apiPost(path: string, body: unknown): Promise<any> {
  const hdrs: Record<string, string> = {
    'Content-Type': 'application/json',
    ...authHdr(),
  };
  const r = await fetch(path, {
    method:  'POST',
    headers: hdrs,
    body:    JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}
