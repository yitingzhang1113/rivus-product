/**
 * Rivus Design Tokens → Figma Variables
 *
 * Paste this as the body of a `use_figma` call (or run directly in Figma's
 * developer console) to create all Rivus CSS custom property tokens as Figma
 * variables with Dark / Light modes and 5 Accent modes.
 *
 * Target file: https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus
 */

function hex(h) {
  const v = h.replace('#', '');
  const n = v.length === 3
    ? v.split('').map(c => parseInt(c + c, 16) / 255)
    : [0, 2, 4].map(i => parseInt(v.slice(i, i + 2), 16) / 255);
  return { r: n[0], g: n[1], b: n[2] };
}

// ── Collections ──────────────────────────────────────────────────────────────

// 1. Color tokens — modes: Dark, Light
const colorColl = figma.variables.createVariableCollection('Rivus/Color');
colorColl.renameMode(colorColl.modes[0].modeId, 'Dark');
const lightModeId = colorColl.addMode('Light');
const darkModeId  = colorColl.modes[0].modeId;

// 2. Accent tokens — modes: Aqua, Teal, Lime, Amber, Violet
const accentColl = figma.variables.createVariableCollection('Rivus/Accent');
accentColl.renameMode(accentColl.modes[0].modeId, 'Aqua');
const tealModeId   = accentColl.addMode('Teal');
const limeModeId   = accentColl.addMode('Lime');
const amberModeId  = accentColl.addMode('Amber');
const violetModeId = accentColl.addMode('Violet');
const aquaModeId   = accentColl.modes[0].modeId;

// 3. Spacing / sizing tokens — no modes (primitive)
const spacingColl = figma.variables.createVariableCollection('Rivus/Spacing');
spacingColl.renameMode(spacingColl.modes[0].modeId, 'Default');
const spacingModeId = spacingColl.modes[0].modeId;

// ── Helper ───────────────────────────────────────────────────────────────────

function colorVar(name, dark, light, scopes = ['ALL_FILLS', 'STROKE_COLOR']) {
  const v = figma.variables.createVariable(name, colorColl, 'COLOR');
  v.scopes = scopes;
  v.setValueForMode(darkModeId,  { type: 'SOLID', ...dark  });
  v.setValueForMode(lightModeId, { type: 'SOLID', ...light });
  return v;
}

function floatVar(name, value, scopes = ['ALL_SCOPES']) {
  const v = figma.variables.createVariable(name, spacingColl, 'FLOAT');
  v.scopes = scopes;
  v.setValueForMode(spacingModeId, value);
  return v;
}

function accentColorVar(name, aqua, teal, lime, amber, violet, scopes = ['ALL_FILLS']) {
  const v = figma.variables.createVariable(name, accentColl, 'COLOR');
  v.scopes = scopes;
  v.setValueForMode(aquaModeId,   aqua);
  v.setValueForMode(tealModeId,   teal);
  v.setValueForMode(limeModeId,   lime);
  v.setValueForMode(amberModeId,  amber);
  v.setValueForMode(violetModeId, violet);
  return v;
}

// ── Color tokens ─────────────────────────────────────────────────────────────
// Backgrounds
colorVar('color/bg/base',   hex('#0a0e13'), hex('#f4efe4'), ['FRAME_FILL', 'SHAPE_FILL']);
colorVar('color/bg/1',      hex('#0f141b'), hex('#ede7d8'), ['FRAME_FILL', 'SHAPE_FILL']);
colorVar('color/bg/2',      hex('#161c25'), hex('#e6dfcd'), ['FRAME_FILL', 'SHAPE_FILL']);
colorVar('color/bg/3',      hex('#1d2531'), hex('#ddd4bf'), ['FRAME_FILL', 'SHAPE_FILL']);
colorVar('color/bg/hi',     hex('#232c3a'), hex('#d2c8b1'), ['FRAME_FILL', 'SHAPE_FILL']);

// Lines / borders
colorVar('color/line/default', hex('#1d2531'), hex('#d8cfb9'), ['STROKE_COLOR']);
colorVar('color/line/2',       hex('#2a3445'), hex('#c2b699'), ['STROKE_COLOR']);
colorVar('color/line/3',       hex('#3a4659'), hex('#a59672'), ['STROKE_COLOR']);

// Ink / text
colorVar('color/ink/base',  hex('#e9eef6'), hex('#1a1d24'), ['TEXT_FILL']);
colorVar('color/ink/2',     hex('#b6c1d1'), hex('#3a4150'), ['TEXT_FILL']);
colorVar('color/ink/3',     hex('#7c8a9e'), hex('#6c7588'), ['TEXT_FILL']);
colorVar('color/ink/4',     hex('#4e5b6e'), hex('#989fb0'), ['TEXT_FILL']);

// Semantic — dark uses oklch approximations, light uses darker variants
colorVar('color/semantic/up',     hex('#3dcc85'), hex('#008845'), ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);
colorVar('color/semantic/down',   hex('#de6b50'), hex('#c04835'), ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);
colorVar('color/semantic/warn',   hex('#d6ab38'), hex('#9e7020'), ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);
colorVar('color/semantic/info',   hex('#50adee'), hex('#1a6bbb'), ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);
colorVar('color/semantic/violet', hex('#a07de6'), hex('#6040b8'), ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);

// On-accent (same both themes)
colorVar('color/on-accent', hex('#061013'), hex('#061013'), ['TEXT_FILL']);

// ── Accent tokens ─────────────────────────────────────────────────────────────
accentColorVar(
  'accent/default',
  hex('#00b8d9'), // aqua
  hex('#35c4b8'), // teal
  hex('#88d420'), // lime
  hex('#d0a030'), // amber
  hex('#9060e0'), // violet
);
accentColorVar(
  'accent/soft',
  { r: 0,    g: 0.722, b: 0.851, a: 0.16 },
  { r: 0.208,g: 0.769, b: 0.722, a: 0.16 },
  { r: 0.533,g: 0.831, b: 0.125, a: 0.16 },
  { r: 0.816,g: 0.627, b: 0.188, a: 0.16 },
  { r: 0.565,g: 0.376, b: 0.878, a: 0.16 },
);

// ── Spacing / sizing tokens ───────────────────────────────────────────────────
// Radii
floatVar('radius/xs',   3,   ['CORNER_RADIUS']);
floatVar('radius/sm',   6,   ['CORNER_RADIUS']);
floatVar('radius/md',   10,  ['CORNER_RADIUS']);
floatVar('radius/lg',   14,  ['CORNER_RADIUS']);
floatVar('radius/pill', 999, ['CORNER_RADIUS']);

// Layout
floatVar('spacing/row-height',  38, ['HEIGHT']);
floatVar('spacing/pad-card',    18, ['GAP', 'HORIZONTAL_PADDING', 'VERTICAL_PADDING']);
floatVar('spacing/gap-stack',   14, ['GAP']);

// Typography sizes
floatVar('typography/fs-body',   13, ['FONT_SIZE']);
floatVar('typography/fs-kicker', 10, ['FONT_SIZE']);

// Shadows (stored as float opacity multipliers — apply via effect styles)
floatVar('shadow/md-opacity', 0.4, []);
floatVar('shadow/lg-opacity', 0.5, []);

return {
  created: [
    'Rivus/Color (Dark + Light modes)',
    'Rivus/Accent (Aqua, Teal, Lime, Amber, Violet modes)',
    'Rivus/Spacing (primitive, no modes)',
  ]
};
