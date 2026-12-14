// Rivus — Design System Catalog plugin
// Generates a visual design system reference page showing:
//   • Color tokens (background, ink, semantic, accent palettes)
//   • Typography scale
//   • Spacing & radius tokens
//   • Component states (StatusPill, Chip, Tag, Button-like variants)
//   • Light / Dark mode split for all color tokens
//
// HOW TO RUN:
//   1. Open the Rivus design file: https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ
//   2. Navigate to (or create) the page where you want the catalog
//   3. Plugins → Development → Rivus — Design System Catalog
//
// Re-running is idempotent — clears the previous catalog first.

(async () => {
  figma.skipInvisibleInstanceChildren = true;

  await Promise.all([
    figma.loadFontAsync({ family: 'Inter', style: 'Bold' }),
    figma.loadFontAsync({ family: 'Inter', style: 'Semi Bold' }),
    figma.loadFontAsync({ family: 'Inter', style: 'Medium' }),
    figma.loadFontAsync({ family: 'Inter', style: 'Regular' }),
  ]);

  const page = figma.currentPage;
  const TAG = 'rivus_dsc';

  // Clear previous catalog (idempotent)
  for (const n of page.children.filter(
    c => c.getSharedPluginData(TAG, 'catalog') === '1'
  )) n.remove();

  // ── Helpers ─────────────────────────────────────────────────────────────
  function hex(h) {
    const v = h.replace('#', '');
    const [r, g, b] = [0, 2, 4].map(i => parseInt(v.slice(i, i + 2), 16) / 255);
    return { r, g, b };
  }

  function tag(node) {
    node.setSharedPluginData(TAG, 'catalog', '1');
    return node;
  }

  function label(text, x, y, { size = 12, style = 'Regular', color = { r: 0.9, g: 0.93, b: 0.97 }, opacity = 1 } = {}) {
    const t = figma.createText();
    t.fontName = { family: 'Inter', style };
    t.characters = text;
    t.fontSize = size;
    t.fills = [{ type: 'SOLID', color, opacity }];
    t.x = x; t.y = y;
    tag(t);
    page.appendChild(t);
    return t;
  }

  function swatch(x, y, w, h, fill, stroke = null) {
    const r = figma.createRectangle();
    r.x = x; r.y = y;
    r.resize(w, h);
    r.fills = [{ type: 'SOLID', color: fill }];
    r.cornerRadius = 6;
    if (stroke) {
      r.strokes = [{ type: 'SOLID', color: stroke }];
      r.strokeWeight = 1;
    }
    tag(r);
    page.appendChild(r);
    return r;
  }

  function sectionHeader(title, x, y, width = 800) {
    const bg = figma.createRectangle();
    bg.resize(width, 44);
    bg.x = x; bg.y = y;
    bg.fills = [{ type: 'SOLID', color: { r: 0.04, g: 0.07, b: 0.11 } }];
    bg.cornerRadius = 8;
    tag(bg);
    page.appendChild(bg);

    const t = figma.createText();
    t.fontName = { family: 'Inter', style: 'Bold' };
    t.characters = title;
    t.fontSize = 18;
    t.fills = [{ type: 'SOLID', color: { r: 0.91, g: 0.94, b: 0.97 } }];
    t.x = x + 16; t.y = y + 11;
    tag(t);
    page.appendChild(t);

    return y + 44 + 24;
  }

  // ── Dark color palette ──────────────────────────────────────────────────
  const DARK = {
    bg:     hex('#0a0e13'),
    bg1:    hex('#0f141b'),
    bg2:    hex('#161c25'),
    bg3:    hex('#1d2531'),
    bgHi:   hex('#232c3a'),
    line:   hex('#1d2531'),
    line2:  hex('#2a3445'),
    line3:  hex('#3a4659'),
    ink:    hex('#e9eef6'),
    ink2:   hex('#b6c1d1'),
    ink3:   hex('#7c8a9e'),
    ink4:   hex('#4e5b6e'),
    up:     hex('#3dcc85'),
    down:   hex('#de6b50'),
    warn:   hex('#d6ab38'),
    info:   hex('#50adee'),
    violet: hex('#a07de6'),
    accent: hex('#00b8d9'),
  };

  const LIGHT = {
    bg:     hex('#f4efe4'),
    bg1:    hex('#ede7d8'),
    bg2:    hex('#e6dfcd'),
    bg3:    hex('#ddd4bf'),
    bgHi:   hex('#d2c8b1'),
    line:   hex('#d8cfb9'),
    line2:  hex('#c2b699'),
    line3:  hex('#a59672'),
    ink:    hex('#1a1d24'),
    ink2:   hex('#3a4150'),
    ink3:   hex('#6c7588'),
    ink4:   hex('#989fb0'),
    up:     hex('#008845'),
    down:   hex('#c04835'),
    warn:   hex('#9e7020'),
    info:   hex('#1a6bbb'),
    violet: hex('#6040b8'),
    accent: hex('#0090b0'),
  };

  const ACCENT_MODES = [
    { name: 'Aqua',   color: hex('#00b8d9') },
    { name: 'Teal',   color: hex('#35c4b8') },
    { name: 'Lime',   color: hex('#88d420') },
    { name: 'Amber',  color: hex('#d0a030') },
    { name: 'Violet', color: hex('#9060e0') },
  ];

  // ── Layout constants ────────────────────────────────────────────────────
  const ORIGIN_X = 0, ORIGIN_Y = 0;
  const COL_W = 900;
  const SWATCH_W = 120, SWATCH_H = 72;
  const GAP = 12;

  let curY = ORIGIN_Y;
  const roots = [];

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Title banner
  // ══════════════════════════════════════════════════════════════════════════
  const banner = figma.createRectangle();
  banner.resize(COL_W, 80);
  banner.x = ORIGIN_X; banner.y = curY;
  banner.fills = [{ type: 'SOLID', color: hex('#0a0e13') }];
  banner.cornerRadius = 12;
  tag(banner);
  page.appendChild(banner);
  roots.push(banner);

  const titleText = figma.createText();
  titleText.fontName = { family: 'Inter', style: 'Bold' };
  titleText.characters = 'Rivus — Design System';
  titleText.fontSize = 28;
  titleText.fills = [{ type: 'SOLID', color: { r: 0.91, g: 0.94, b: 0.97 } }];
  titleText.x = ORIGIN_X + 24; titleText.y = curY + 22;
  tag(titleText);
  page.appendChild(titleText);
  roots.push(titleText);

  const subtitleText = figma.createText();
  subtitleText.fontName = { family: 'Inter', style: 'Regular' };
  subtitleText.characters = 'Color tokens • Typography • Spacing • Component states';
  subtitleText.fontSize = 13;
  subtitleText.fills = [{ type: 'SOLID', color: { r: 0.47, g: 0.56, b: 0.68 }, opacity: 1 }];
  subtitleText.x = ORIGIN_X + 24; subtitleText.y = curY + 56;
  tag(subtitleText);
  page.appendChild(subtitleText);
  roots.push(subtitleText);

  curY += 80 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Color Palette — Background
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Background Colors', ORIGIN_X, curY, COL_W);

  const bgTokens = [
    { key: 'bg',   label: 'bg',    dark: DARK.bg,   light: LIGHT.bg },
    { key: 'bg1',  label: 'bg-1',  dark: DARK.bg1,  light: LIGHT.bg1 },
    { key: 'bg2',  label: 'bg-2',  dark: DARK.bg2,  light: LIGHT.bg2 },
    { key: 'bg3',  label: 'bg-3',  dark: DARK.bg3,  light: LIGHT.bg3 },
    { key: 'bgHi', label: 'bg-hi', dark: DARK.bgHi, light: LIGHT.bgHi },
  ];

  label('DARK', ORIGIN_X, curY, { style: 'Semi Bold', size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  label('LIGHT', ORIGIN_X + bgTokens.length * (SWATCH_W + GAP) + 40, curY, { style: 'Semi Bold', size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  curY += 16;

  bgTokens.forEach(({ label: lbl, dark, light }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, SWATCH_H, dark, DARK.line3);
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  const lightOffsetX = bgTokens.length * (SWATCH_W + GAP) + 40;
  bgTokens.forEach(({ label: lbl, light }, i) => {
    const x = ORIGIN_X + lightOffsetX + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, SWATCH_H, light, LIGHT.line3);
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  curY += SWATCH_H + 24 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Ink (text) colors
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Ink (Text) Colors', ORIGIN_X, curY, COL_W);

  const inkTokens = [
    { label: 'ink',   dark: DARK.ink,   light: LIGHT.ink },
    { label: 'ink-2', dark: DARK.ink2,  light: LIGHT.ink2 },
    { label: 'ink-3', dark: DARK.ink3,  light: LIGHT.ink3 },
    { label: 'ink-4', dark: DARK.ink4,  light: LIGHT.ink4 },
  ];

  label('DARK', ORIGIN_X, curY, { style: 'Semi Bold', size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  label('LIGHT', ORIGIN_X + inkTokens.length * (SWATCH_W + GAP) + 40, curY, { style: 'Semi Bold', size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  curY += 16;

  inkTokens.forEach(({ label: lbl, dark }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    // Show ink on dark bg
    const bg = swatch(x, curY, SWATCH_W, SWATCH_H, DARK.bg2, DARK.line3);
    const sample = figma.createText();
    sample.fontName = { family: 'Inter', style: 'Regular' };
    sample.characters = 'Aa';
    sample.fontSize = 22;
    sample.fills = [{ type: 'SOLID', color: dark }];
    sample.x = x + 16; sample.y = curY + 18;
    tag(sample);
    page.appendChild(sample);
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  inkTokens.forEach(({ label: lbl, light }, i) => {
    const x = ORIGIN_X + lightOffsetX + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, SWATCH_H, LIGHT.bg2, LIGHT.line3);
    const sample = figma.createText();
    sample.fontName = { family: 'Inter', style: 'Regular' };
    sample.characters = 'Aa';
    sample.fontSize = 22;
    sample.fills = [{ type: 'SOLID', color: light }];
    sample.x = x + 16; sample.y = curY + 18;
    tag(sample);
    page.appendChild(sample);
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  curY += SWATCH_H + 24 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Semantic colors
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Semantic Colors', ORIGIN_X, curY, COL_W);

  const semTokens = [
    { label: 'up (green)',  dark: DARK.up,     light: LIGHT.up,     text: '+2.4%' },
    { label: 'down (red)',  dark: DARK.down,   light: LIGHT.down,   text: '-1.8%' },
    { label: 'warn',        dark: DARK.warn,   light: LIGHT.warn,   text: '!warn' },
    { label: 'info',        dark: DARK.info,   light: LIGHT.info,   text: 'info' },
    { label: 'violet',      dark: DARK.violet, light: LIGHT.violet, text: 'pred' },
  ];

  semTokens.forEach(({ label: lbl, dark, text }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, SWATCH_H, dark);
    label(text, x + 8, curY + 18, { style: 'Semi Bold', size: 16, color: { r: 1, g: 1, b: 1 } });
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  semTokens.forEach(({ label: lbl, light, text }, i) => {
    const x = ORIGIN_X + lightOffsetX + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, SWATCH_H, light);
    label(text, x + 8, curY + 18, { style: 'Semi Bold', size: 16, color: { r: 1, g: 1, b: 1 } });
    label(lbl, x + 8, curY + SWATCH_H + 4, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  curY += SWATCH_H + 24 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Accent modes
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Accent Palette (5 modes)', ORIGIN_X, curY, COL_W);

  ACCENT_MODES.forEach(({ name, color }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    const sw = swatch(x, curY, SWATCH_W, SWATCH_H + 8, color);
    label(name, x + 8, curY + SWATCH_H + 14, { style: 'Semi Bold', size: 12, color: { r: 0.71, g: 0.76, b: 0.85 } });
  });

  // Soft variants
  ACCENT_MODES.forEach(({ name, color }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    const softRect = figma.createRectangle();
    softRect.resize(SWATCH_W, 32);
    softRect.x = x; softRect.y = curY + SWATCH_H + 36;
    softRect.fills = [{ type: 'SOLID', color, opacity: 0.16 }];
    softRect.strokes = [{ type: 'SOLID', color, opacity: 0.4 }];
    softRect.strokeWeight = 1;
    softRect.cornerRadius = 6;
    tag(softRect);
    page.appendChild(softRect);
    label('soft', x + 8, curY + SWATCH_H + 40, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  curY += SWATCH_H + 36 + 32 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Border / Line colors
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Border / Line Colors', ORIGIN_X, curY, COL_W);

  const lineTokens = [
    { label: 'line',   dark: DARK.line,  light: LIGHT.line },
    { label: 'line-2', dark: DARK.line2, light: LIGHT.line2 },
    { label: 'line-3', dark: DARK.line3, light: LIGHT.line3 },
  ];

  lineTokens.forEach(({ label: lbl, dark }, i) => {
    const x = ORIGIN_X + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, 40, DARK.bg2);
    const stroke = figma.createRectangle();
    stroke.resize(SWATCH_W, 40);
    stroke.x = x; stroke.y = curY;
    stroke.fills = [];
    stroke.strokes = [{ type: 'SOLID', color: dark }];
    stroke.strokeWeight = 2;
    stroke.cornerRadius = 6;
    tag(stroke);
    page.appendChild(stroke);
    label(lbl, x + 8, curY + 44, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  lineTokens.forEach(({ label: lbl, light }, i) => {
    const x = ORIGIN_X + lightOffsetX + i * (SWATCH_W + GAP);
    swatch(x, curY, SWATCH_W, 40, LIGHT.bg2);
    const stroke = figma.createRectangle();
    stroke.resize(SWATCH_W, 40);
    stroke.x = x; stroke.y = curY;
    stroke.fills = [];
    stroke.strokes = [{ type: 'SOLID', color: light }];
    stroke.strokeWeight = 2;
    stroke.cornerRadius = 6;
    tag(stroke);
    page.appendChild(stroke);
    label(lbl, x + 8, curY + 44, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
  });

  curY += 40 + 32 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Typography Scale
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Typography Scale', ORIGIN_X, curY, COL_W);

  const typeScale = [
    { size: 28, style: 'Bold',      label: '28 / Bold — Page Title',      text: 'Dashboard' },
    { size: 22, style: 'Semi Bold', label: '22 / Semi Bold — Section Head', text: 'Alpha Pool' },
    { size: 18, style: 'Semi Bold', label: '18 / Semi Bold — Card Title',  text: 'Strategy Name' },
    { size: 15, style: 'Medium',    label: '15 / Medium — Subheading',     text: 'Recent Signals' },
    { size: 13, style: 'Regular',   label: '13 / Regular — Body',          text: 'Loading bar data from 168 symbols...' },
    { size: 12, style: 'Regular',   label: '12 / Regular — Secondary',     text: 'Cross-sectional momentum strategy' },
    { size: 11, style: 'Regular',   label: '11 / Regular — Caption',       text: 'Updated 3 minutes ago' },
    { size: 10, style: 'Regular',   label: '10 / Regular — Kicker',        text: 'SHARPE RATIO' },
  ];

  typeScale.forEach(({ size, style, label: lbl, text }) => {
    const t = figma.createText();
    t.fontName = { family: 'Inter', style };
    t.characters = text;
    t.fontSize = size;
    t.fills = [{ type: 'SOLID', color: DARK.ink }];
    t.x = ORIGIN_X; t.y = curY;
    tag(t);
    page.appendChild(t);

    label(lbl, ORIGIN_X + 400, curY + (size - 12) / 2, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });

    curY += size + 14;
  });

  curY += 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Spacing & Radius Tokens
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Spacing & Radius', ORIGIN_X, curY, COL_W);

  const spacingTokens = [
    { name: '--r-xs', value: 3,   type: 'radius' },
    { name: '--r-sm', value: 6,   type: 'radius' },
    { name: '--r-md', value: 10,  type: 'radius' },
    { name: '--r-lg', value: 14,  type: 'radius' },
    { name: '--r-pill', value: 999, type: 'radius' },
  ];

  const gapTokens = [
    { name: '--row-h',     value: 38 },
    { name: '--pad-card',  value: 18 },
    { name: '--gap-stack', value: 14 },
  ];

  label('Corner Radius', ORIGIN_X, curY, { style: 'Semi Bold', size: 12, color: { r: 0.71, g: 0.76, b: 0.85 } });
  curY += 20;

  spacingTokens.forEach(({ name, value }, i) => {
    const x = ORIGIN_X + i * 140;
    const size = Math.min(value, 60);
    const rect = figma.createRectangle();
    rect.resize(80, 48);
    rect.x = x; rect.y = curY;
    rect.fills = [{ type: 'SOLID', color: DARK.accent, opacity: 0.15 }];
    rect.strokes = [{ type: 'SOLID', color: DARK.accent, opacity: 0.5 }];
    rect.strokeWeight = 1;
    rect.cornerRadius = Math.min(value, 24);
    tag(rect);
    page.appendChild(rect);

    label(name, x, curY + 52, { size: 10, color: { r: 0.47, g: 0.56, b: 0.68 } });
    label(`${value}px`, x, curY + 64, { size: 11, style: 'Semi Bold', color: { r: 0.71, g: 0.76, b: 0.85 } });
  });

  curY += 48 + 50;

  label('Layout Spacing', ORIGIN_X, curY, { style: 'Semi Bold', size: 12, color: { r: 0.71, g: 0.76, b: 0.85 } });
  curY += 20;

  gapTokens.forEach(({ name, value }, i) => {
    const x = ORIGIN_X + i * 160;
    const bar = figma.createRectangle();
    bar.resize(value * 2, 20);
    bar.x = x; bar.y = curY;
    bar.fills = [{ type: 'SOLID', color: DARK.accent, opacity: 0.3 }];
    bar.cornerRadius = 3;
    tag(bar);
    page.appendChild(bar);
    label(`${name}  ${value}px`, x, curY + 24, { size: 11, color: { r: 0.71, g: 0.76, b: 0.85 } });
  });

  curY += 20 + 40 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Status Pills
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('StatusPill States', ORIGIN_X, curY, COL_W);

  const statusPills = [
    { status: 'running',   color: DARK.accent,  label: 'running',   bg: null },
    { status: 'completed', color: DARK.up,       label: 'completed', bg: null },
    { status: 'error',     color: DARK.down,     label: 'error',     bg: null },
    { status: 'warning',   color: DARK.warn,     label: 'warning',   bg: null },
    { status: 'pending',   color: DARK.ink3,     label: 'pending',   bg: null },
    { status: 'stopped',   color: DARK.ink4,     label: 'stopped',   bg: null },
    { status: 'training',  color: DARK.violet,   label: 'training',  bg: null },
    { status: 'live',      color: DARK.up,       label: '● live',    bg: null },
  ];

  statusPills.forEach(({ status, color, label: lbl }, i) => {
    const x = ORIGIN_X + i * 104;
    const pill = figma.createRectangle();
    pill.resize(88, 26);
    pill.x = x; pill.y = curY;
    pill.fills = [{ type: 'SOLID', color, opacity: 0.15 }];
    pill.strokes = [{ type: 'SOLID', color, opacity: 0.5 }];
    pill.strokeWeight = 1;
    pill.cornerRadius = 999;
    tag(pill);
    page.appendChild(pill);

    const pillText = figma.createText();
    pillText.fontName = { family: 'Inter', style: 'Medium' };
    pillText.characters = lbl;
    pillText.fontSize = 11;
    pillText.fills = [{ type: 'SOLID', color }];
    pillText.x = x + 10; pillText.y = curY + 7;
    tag(pillText);
    page.appendChild(pillText);
  });

  curY += 26 + 40 + 16;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Card Patterns
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Card & Panel Patterns', ORIGIN_X, curY, COL_W);

  const cardW = 260, cardH = 140;
  const cards = [
    {
      title: 'Metric Card',
      value: '+18.4%',
      sub: 'IS Sharpe: 1.42',
      valueColor: DARK.up,
      accentColor: DARK.up,
    },
    {
      title: 'Alert Card',
      value: '-3.2%',
      sub: 'Max drawdown exceeded',
      valueColor: DARK.down,
      accentColor: DARK.down,
    },
    {
      title: 'Strategy Card',
      value: 'btc_beta_timing_cs',
      sub: 'Sharpe 1.09 · live',
      valueColor: DARK.ink,
      accentColor: DARK.accent,
    },
  ];

  cards.forEach((card, i) => {
    const x = ORIGIN_X + i * (cardW + 20);

    // Card bg
    const cardBg = figma.createRectangle();
    cardBg.resize(cardW, cardH);
    cardBg.x = x; cardBg.y = curY;
    cardBg.fills = [{ type: 'SOLID', color: DARK.bg2 }];
    cardBg.strokes = [{ type: 'SOLID', color: DARK.line2 }];
    cardBg.strokeWeight = 1;
    cardBg.cornerRadius = 10;
    tag(cardBg);
    page.appendChild(cardBg);

    // Accent stripe
    const stripe = figma.createRectangle();
    stripe.resize(3, cardH - 16);
    stripe.x = x + 8; stripe.y = curY + 8;
    stripe.fills = [{ type: 'SOLID', color: card.accentColor, opacity: 0.8 }];
    stripe.cornerRadius = 2;
    tag(stripe);
    page.appendChild(stripe);

    // Title
    const cardTitle = figma.createText();
    cardTitle.fontName = { family: 'Inter', style: 'Regular' };
    cardTitle.characters = card.title;
    cardTitle.fontSize = 11;
    cardTitle.fills = [{ type: 'SOLID', color: DARK.ink3 }];
    cardTitle.x = x + 20; cardTitle.y = curY + 16;
    tag(cardTitle);
    page.appendChild(cardTitle);

    // Value
    const cardValue = figma.createText();
    cardValue.fontName = { family: 'Inter', style: 'Semi Bold' };
    cardValue.characters = card.value;
    cardValue.fontSize = 22;
    cardValue.fills = [{ type: 'SOLID', color: card.valueColor }];
    cardValue.x = x + 20; cardValue.y = curY + 36;
    tag(cardValue);
    page.appendChild(cardValue);

    // Sub
    const cardSub = figma.createText();
    cardSub.fontName = { family: 'Inter', style: 'Regular' };
    cardSub.characters = card.sub;
    cardSub.fontSize = 12;
    cardSub.fills = [{ type: 'SOLID', color: DARK.ink3 }];
    cardSub.x = x + 20; cardSub.y = curY + 68;
    tag(cardSub);
    page.appendChild(cardSub);
  });

  curY += cardH + 40 + 16;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Navigation / Sidebar pattern
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Navigation Pattern', ORIGIN_X, curY, COL_W);

  const navItems = [
    { icon: '▣', label: 'Dashboard',   active: true },
    { icon: '◈', label: 'Chat',        active: false },
    { icon: '◉', label: 'Alpha Pool',  active: false },
    { icon: '⬡', label: 'ML Training', active: false },
    { icon: '⬢', label: 'Strategies',  active: false },
    { icon: '◎', label: 'Live',        active: false },
  ];

  const navBg = figma.createRectangle();
  navBg.resize(180, navItems.length * 44 + 16);
  navBg.x = ORIGIN_X; navBg.y = curY;
  navBg.fills = [{ type: 'SOLID', color: DARK.bg1 }];
  navBg.strokes = [{ type: 'SOLID', color: DARK.line2 }];
  navBg.strokeWeight = 1;
  navBg.cornerRadius = 10;
  tag(navBg);
  page.appendChild(navBg);

  navItems.forEach(({ icon, label: lbl, active }, i) => {
    const iy = curY + 8 + i * 44;

    if (active) {
      const highlight = figma.createRectangle();
      highlight.resize(164, 36);
      highlight.x = ORIGIN_X + 8; highlight.y = iy + 4;
      highlight.fills = [{ type: 'SOLID', color: DARK.accent, opacity: 0.12 }];
      highlight.strokes = [{ type: 'SOLID', color: DARK.accent, opacity: 0.3 }];
      highlight.strokeWeight = 1;
      highlight.cornerRadius = 6;
      tag(highlight);
      page.appendChild(highlight);
    }

    const iconT = figma.createText();
    iconT.fontName = { family: 'Inter', style: 'Regular' };
    iconT.characters = icon;
    iconT.fontSize = 14;
    iconT.fills = [{ type: 'SOLID', color: active ? DARK.accent : DARK.ink3 }];
    iconT.x = ORIGIN_X + 18; iconT.y = iy + 11;
    tag(iconT);
    page.appendChild(iconT);

    const navLabel = figma.createText();
    navLabel.fontName = { family: 'Inter', style: active ? 'Semi Bold' : 'Regular' };
    navLabel.characters = lbl;
    navLabel.fontSize = 13;
    navLabel.fills = [{ type: 'SOLID', color: active ? DARK.ink : DARK.ink3 }];
    navLabel.x = ORIGIN_X + 40; navLabel.y = iy + 12;
    tag(navLabel);
    page.appendChild(navLabel);
  });

  curY += navItems.length * 44 + 16 + 50;

  // ══════════════════════════════════════════════════════════════════════════
  // Section: Shadow styles
  // ══════════════════════════════════════════════════════════════════════════
  curY = sectionHeader('Shadow / Elevation', ORIGIN_X, curY, COL_W);

  const shadows = [
    { name: 'shadow-md', offsetY: 4,  blur: 16, opacity: 0.4 },
    { name: 'shadow-lg', offsetY: 12, blur: 32, opacity: 0.5 },
  ];

  shadows.forEach(({ name, offsetY, blur, opacity }, i) => {
    const x = ORIGIN_X + i * 200;
    const shadowCard = figma.createRectangle();
    shadowCard.resize(140, 80);
    shadowCard.x = x + 20; shadowCard.y = curY + 10;
    shadowCard.fills = [{ type: 'SOLID', color: DARK.bg2 }];
    shadowCard.cornerRadius = 8;
    shadowCard.effects = [{
      type: 'DROP_SHADOW',
      color: { r: 0, g: 0, b: 0, a: opacity },
      offset: { x: 0, y: offsetY },
      radius: blur,
      spread: 0,
      visible: true,
      blendMode: 'NORMAL',
    }];
    tag(shadowCard);
    page.appendChild(shadowCard);

    label(name, x + 20, curY + 100, { size: 11, color: { r: 0.47, g: 0.56, b: 0.68 } });
    label(`0 ${offsetY}px ${blur}px rgba(0,0,0,${opacity})`, x + 20, curY + 114, { size: 10, color: { r: 0.35, g: 0.42, b: 0.52 } });
  });

  curY += 80 + 60 + 40;

  // ══════════════════════════════════════════════════════════════════════════
  // Scroll into view
  // ══════════════════════════════════════════════════════════════════════════
  const allNodes = page.children.filter(
    c => c.getSharedPluginData(TAG, 'catalog') === '1'
  );
  figma.viewport.scrollAndZoomIntoView(allNodes);

  figma.closePlugin(
    `Done! Design system catalog generated on "${page.name}" — ${allNodes.length} elements.`
  );
})();
