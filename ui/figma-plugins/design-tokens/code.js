// Rivus — Design Tokens plugin
// Creates Rivus/Color (Dark+Light), Rivus/Accent (5 modes), and
// Rivus/Spacing variable collections from index.css custom properties.
//
// HOW TO RUN:
//   1. Open the Rivus design file: https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ
//   2. Plugins → Development → Import plugin from manifest…
//   3. Select this file's manifest.json
//   4. Plugins → Development → Rivus — Design Tokens

(async () => {
  function hex(h) {
    const v = h.replace('#', '');
    const n = [0, 2, 4].map(i => parseInt(v.slice(i, i + 2), 16) / 255);
    return { r: n[0], g: n[1], b: n[2] };
  }

  // Remove existing collections to allow re-running cleanly
  const existing = await figma.variables.getLocalVariableCollectionsAsync();
  for (const c of existing) {
    if (['Rivus/Color', 'Rivus/Accent', 'Rivus/Spacing'].includes(c.name)) {
      c.remove();
    }
  }

  // ── Collections ────────────────────────────────────────────────────────────
  const colorColl = figma.variables.createVariableCollection('Rivus/Color');
  colorColl.renameMode(colorColl.modes[0].modeId, 'Dark');
  const lightModeId = colorColl.addMode('Light');
  const darkModeId  = colorColl.modes[0].modeId;

  const accentColl = figma.variables.createVariableCollection('Rivus/Accent');
  accentColl.renameMode(accentColl.modes[0].modeId, 'Aqua');
  const tealModeId   = accentColl.addMode('Teal');
  const limeModeId   = accentColl.addMode('Lime');
  const amberModeId  = accentColl.addMode('Amber');
  const violetModeId = accentColl.addMode('Violet');
  const aquaModeId   = accentColl.modes[0].modeId;

  const spacingColl = figma.variables.createVariableCollection('Rivus/Spacing');
  spacingColl.renameMode(spacingColl.modes[0].modeId, 'Default');
  const spacingModeId = spacingColl.modes[0].modeId;

  // ── Helpers ────────────────────────────────────────────────────────────────
  function colorVar(name, dark, light, scopes) {
    const v = figma.variables.createVariable(name, colorColl, 'COLOR');
    v.scopes = scopes;
    v.setValueForMode(darkModeId,  dark);
    v.setValueForMode(lightModeId, light);
  }
  function floatVar(name, value, scopes) {
    const v = figma.variables.createVariable(name, spacingColl, 'FLOAT');
    v.scopes = scopes;
    v.setValueForMode(spacingModeId, value);
  }
  function accentVar(name, aqua, teal, lime, amber, violet, scopes) {
    const v = figma.variables.createVariable(name, accentColl, 'COLOR');
    v.scopes = scopes;
    v.setValueForMode(aquaModeId,   aqua);
    v.setValueForMode(tealModeId,   teal);
    v.setValueForMode(limeModeId,   lime);
    v.setValueForMode(amberModeId,  amber);
    v.setValueForMode(violetModeId, violet);
  }

  const FILL   = ['FRAME_FILL', 'SHAPE_FILL'];
  const TEXT   = ['TEXT_FILL'];
  const STROKE = ['STROKE_COLOR'];
  const SEM    = ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR'];
  const RADIUS = ['CORNER_RADIUS'];

  // ── Color tokens ───────────────────────────────────────────────────────────
  colorVar('color/bg/base',  hex('#0a0e13'), hex('#f4efe4'), FILL);
  colorVar('color/bg/1',     hex('#0f141b'), hex('#ede7d8'), FILL);
  colorVar('color/bg/2',     hex('#161c25'), hex('#e6dfcd'), FILL);
  colorVar('color/bg/3',     hex('#1d2531'), hex('#ddd4bf'), FILL);
  colorVar('color/bg/hi',    hex('#232c3a'), hex('#d2c8b1'), FILL);

  colorVar('color/line/default', hex('#1d2531'), hex('#d8cfb9'), STROKE);
  colorVar('color/line/2',       hex('#2a3445'), hex('#c2b699'), STROKE);
  colorVar('color/line/3',       hex('#3a4659'), hex('#a59672'), STROKE);

  colorVar('color/ink/base', hex('#e9eef6'), hex('#1a1d24'), TEXT);
  colorVar('color/ink/2',    hex('#b6c1d1'), hex('#3a4150'), TEXT);
  colorVar('color/ink/3',    hex('#7c8a9e'), hex('#6c7588'), TEXT);
  colorVar('color/ink/4',    hex('#4e5b6e'), hex('#989fb0'), TEXT);

  colorVar('color/semantic/up',     hex('#3dcc85'), hex('#008845'), SEM);
  colorVar('color/semantic/down',   hex('#de6b50'), hex('#c04835'), SEM);
  colorVar('color/semantic/warn',   hex('#d6ab38'), hex('#9e7020'), SEM);
  colorVar('color/semantic/info',   hex('#50adee'), hex('#1a6bbb'), SEM);
  colorVar('color/semantic/violet', hex('#a07de6'), hex('#6040b8'), SEM);
  colorVar('color/on-accent',       hex('#061013'), hex('#061013'), TEXT);

  // ── Accent tokens ──────────────────────────────────────────────────────────
  accentVar('accent/default',
    hex('#00b8d9'), hex('#35c4b8'), hex('#88d420'), hex('#d0a030'), hex('#9060e0'),
    ['ALL_FILLS', 'TEXT_FILL', 'STROKE_COLOR']);
  accentVar('accent/soft',
    { r: 0,     g: 0.722, b: 0.851, a: 0.16 },
    { r: 0.208, g: 0.769, b: 0.722, a: 0.16 },
    { r: 0.533, g: 0.831, b: 0.125, a: 0.16 },
    { r: 0.816, g: 0.627, b: 0.188, a: 0.16 },
    { r: 0.565, g: 0.376, b: 0.878, a: 0.16 },
    ['ALL_FILLS']);

  // ── Spacing tokens ─────────────────────────────────────────────────────────
  floatVar('radius/xs',   3,   RADIUS);
  floatVar('radius/sm',   6,   RADIUS);
  floatVar('radius/md',   10,  RADIUS);
  floatVar('radius/lg',   14,  RADIUS);
  floatVar('radius/pill', 999, RADIUS);

  floatVar('spacing/row-height', 38, ['HEIGHT']);
  floatVar('spacing/pad-card',   18, ['GAP', 'HORIZONTAL_PADDING', 'VERTICAL_PADDING']);
  floatVar('spacing/gap-stack',  14, ['GAP']);

  floatVar('typography/fs-body',   13, ['FONT_SIZE']);
  floatVar('typography/fs-kicker', 10, ['FONT_SIZE']);

  figma.closePlugin('Done! Created Rivus/Color (Dark+Light), Rivus/Accent (5 modes), Rivus/Spacing.');
})();
