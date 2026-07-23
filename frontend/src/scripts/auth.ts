/**
 * auth.ts — Integración con Keycloak (OIDC / PKCE)
 * URL pública: http://localhost:8180  (accesible desde el navegador)
 * Realm:       loterias
 * Client:      loterias-app  (público, sin secreto)
 */
import Keycloak from 'keycloak-js';

const KEYCLOAK_URL   = 'http://localhost:8180';
const KEYCLOAK_REALM = 'loterias';
const KEYCLOAK_CLIENT = 'loterias-app';

const _kc = new Keycloak({
  url:      KEYCLOAK_URL,
  realm:    KEYCLOAK_REALM,
  clientId: KEYCLOAK_CLIENT,
});

let _authenticated = false;
let _onAuthChange: (() => void) | null = null;

/** Inicializa Keycloak con silent SSO check. */
export async function initAuth(): Promise<boolean> {
  try {
    _authenticated = await _kc.init({
      onLoad:                      'check-sso',
      silentCheckSsoRedirectUri:   window.location.origin + '/silent-check-sso.html',
      pkceMethod:                  'S256',
      checkLoginIframe:            false,
    });

    if (_authenticated) {
      // Renovar token 30 segundos antes de que expire
      _kc.onTokenExpired = () => {
        _kc.updateToken(30).catch(() => {
          _authenticated = false;
          _onAuthChange?.();
        });
      };
    }
  } catch {
    _authenticated = false;
  }
  return _authenticated;
}

/** Registra un callback que se ejecuta cuando cambia el estado de auth. */
export function onAuthChange(fn: () => void) {
  _onAuthChange = fn;
}

export const isAuthenticated = (): boolean => _authenticated;
export const getToken        = (): string | undefined => _kc.token;
export const getUsername     = (): string | undefined =>
  (_kc.tokenParsed?.preferred_username ?? _kc.tokenParsed?.name) as string | undefined;

export function login(): void {
  _kc.login({ redirectUri: window.location.href });
}

export function logout(): void {
  _kc.logout({ redirectUri: window.location.origin });
}
