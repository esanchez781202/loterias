/**
 * fix-dlv.cjs — ejecutado durante el Docker build.
 *
 * Estrategia doble:
 * 1. Parchea TODAS las copias de dlv/package.json + src/index.{js,mjs}
 * 2. Parchea @astrojs/telemetry/dist/config.js para NO importar dlv
 *    (inline de la función), eliminando la dependencia externa por completo.
 */
const fs   = require('fs');
const path = require('path');
const { execSync } = require('child_process');

// ── Implementación canónica de dlv 1.1.3 ──────────────────────────
const DLV_PKG = JSON.stringify({
  name: 'dlv', version: '1.1.3',
  main: 'src/index.js', module: 'src/index.mjs',
  exports: { '.': { import: './src/index.mjs', require: './src/index.js' } }
}, null, 2);

const DLV_CJS = [
  'module.exports = function dlv(t, e, r) {',
  "  e = e.split ? e.split('.') : e;",
  '  for (var i = 0; i < e.length; i++) {',
  '    if (!t) return r;',
  '    t = t[e[i]];',
  '  }',
  '  return t === undefined ? r : t;',
  '};',
].join('\n');

const DLV_ESM = [
  'export default function dlv(t, e, r) {',
  "  e = e.split ? e.split('.') : e;",
  '  for (var i = 0; i < e.length; i++) {',
  '    if (!t) return r;',
  '    t = t[e[i]];',
  '  }',
  '  return t === undefined ? r : t;',
  '}',
].join('\n');

// Versión inline para sustituir el import en archivos ESM
const DLV_INLINE =
  "const dlv = (t, e, r) => { " +
  "e = typeof e === 'string' ? e.split('.') : e; " +
  "for (let i = 0; i < e.length; i++) { if (!t) return r; t = t[e[i]]; } " +
  "return t === undefined ? r : t; };";

// ── Paso 1: reparar todas las instalaciones de dlv ─────────────────
let dlvPaths = [];
try {
  dlvPaths = execSync(
    'find node_modules -name "package.json" -path "*/dlv/package.json" 2>/dev/null'
  ).toString().trim().split('\n').filter(Boolean);
} catch (_) {}
if (!dlvPaths.length) dlvPaths = ['node_modules/dlv/package.json'];

let patched = 0;
for (const pkgPath of dlvPaths) {
  const dir    = path.dirname(pkgPath);
  const srcDir = path.join(dir, 'src');

  let needsPatch = false;
  try { JSON.parse(fs.readFileSync(pkgPath, 'utf8').trim()); }
  catch (_) { needsPatch = true; }

  if (needsPatch) {
    if (!fs.existsSync(srcDir)) fs.mkdirSync(srcDir, { recursive: true });
    fs.writeFileSync(pkgPath,                        DLV_PKG);
    fs.writeFileSync(path.join(srcDir, 'index.js'),  DLV_CJS);
    fs.writeFileSync(path.join(srcDir, 'index.mjs'), DLV_ESM);
    console.log('[dlv] PATCHED:', pkgPath);
    patched++;
  } else {
    console.log('[dlv] OK (sin cambios):', pkgPath);
  }
}
console.log('[dlv] ' + patched + ' parchado(s) de ' + dlvPaths.length + ' instalacion(es).');

// ── Paso 2: eliminar import de dlv en @astrojs/telemetry ───────────
const TELEMETRY_DIR = 'node_modules/@astrojs/telemetry/dist';
let teleFiles = [];
try {
  teleFiles = execSync(
    'find ' + TELEMETRY_DIR + ' -name "*.js" -o -name "*.mjs" 2>/dev/null'
  ).toString().trim().split('\n').filter(Boolean);
} catch (_) {}

let telePatched = 0;
for (const f of teleFiles) {
  try {
    let content = fs.readFileSync(f, 'utf8');
    const original = content;

    // Sustituir: import dlv from 'dlv'; / import dlv from "dlv";
    content = content.replace(
      /import\s+dlv\s+from\s+['"]dlv['"];?\n?/g,
      DLV_INLINE + '\n'
    );
    // Sustituir: import { default as dlv } from 'dlv';
    content = content.replace(
      /import\s*\{\s*default\s+as\s+dlv\s*\}\s+from\s+['"]dlv['"];?\n?/g,
      DLV_INLINE + '\n'
    );

    if (content !== original) {
      fs.writeFileSync(f, content);
      console.log('[telemetry] dlv inlineado en:', f);
      telePatched++;
    }
  } catch (_) {}
}
console.log('[telemetry] ' + telePatched + ' archivo(s) parchado(s).');

console.log('fix-dlv.cjs completado.');
