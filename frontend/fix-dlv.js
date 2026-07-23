/**
 * fix-dlv.js — ejecutado durante el Docker build.
 * Busca TODAS las instalaciones de "dlv" en node_modules
 * y recrea sus archivos si están truncados/vacíos.
 */
const fs   = require('fs');
const path = require('path');
const { execSync } = require('child_process');

// ── Encontrar todas las copias de dlv/package.json ─────────────────
let dlvPaths = [];
try {
  const out = execSync(
    'find node_modules -name "package.json" -path "*/dlv/package.json" 2>/dev/null'
  ).toString().trim();
  dlvPaths = out.split('\n').filter(Boolean);
} catch (_) {
  dlvPaths = ['node_modules/dlv/package.json'];
}

if (dlvPaths.length === 0) {
  dlvPaths = ['node_modules/dlv/package.json'];
}

// ── Contenido canónico de dlv 1.1.3 ───────────────────────────────
const PKG = JSON.stringify({
  name: 'dlv',
  version: '1.1.3',
  description: 'Safely get a dot-notated path within a nested object',
  main: 'src/index.js',
  module: 'src/index.mjs',
  exports: {
    '.': {
      import: './src/index.mjs',
      require: './src/index.js',
    },
  },
}, null, 2);

const CJS = [
  'module.exports = function dlv(t, e, r) {',
  "  e = e.split ? e.split('.') : e;",
  '  for (var i = 0; i < e.length; i++) {',
  '    if (!t) return r;',
  '    t = t[e[i]];',
  '  }',
  '  return t === undefined ? r : t;',
  '};',
].join('\n');

const ESM = [
  'export default function dlv(t, e, r) {',
  "  e = e.split ? e.split('.') : e;",
  '  for (var i = 0; i < e.length; i++) {',
  '    if (!t) return r;',
  '    t = t[e[i]];',
  '  }',
  '  return t === undefined ? r : t;',
  '}',
].join('\n');

// ── Parchear cada instalación ──────────────────────────────────────
let patched = 0;
for (const pkgPath of dlvPaths) {
  try {
    // ¿Está ya bien?
    const raw = fs.readFileSync(pkgPath, 'utf8').trim();
    JSON.parse(raw); // lanzará si está vacío o truncado
    console.log('dlv OK (no necesita patch):', pkgPath);
  } catch (_) {
    // Está corrupto → recrear todo el módulo
    const dir    = path.dirname(pkgPath);
    const srcDir = path.join(dir, 'src');
    if (!fs.existsSync(srcDir)) fs.mkdirSync(srcDir, { recursive: true });
    fs.writeFileSync(pkgPath,                   PKG);
    fs.writeFileSync(path.join(srcDir, 'index.js'),  CJS);
    fs.writeFileSync(path.join(srcDir, 'index.mjs'), ESM);
    console.log('dlv PATCHED:', pkgPath);
    patched++;
  }
}

console.log(`fix-dlv.js: ${patched} archivo(s) parchado(s) de ${dlvPaths.length} instalacion(es).`);
