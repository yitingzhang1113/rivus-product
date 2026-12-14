// Rivus — All Views Flow plugin
// Draws a flow grid on the CURRENT PAGE. Each tile links directly to the
// real captured frame (ON_CLICK prototype connection) and flow arrows
// between tiles show the Rivus navigation structure.
//
// Navigate to the page you want the grid on before running.
// Re-running is idempotent — clears the previous grid first.
//
// HOW TO RUN:
//   1. Open the Rivus design file: https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ
//   2. Navigate to (or create) the page for the flow grid
//   3. Plugins → Development → Rivus — All Views Flow
//
// ADDING A NEW SCREEN:
//   After capturing a new screen with generate_figma_design, copy the resulting
//   frame's node ID (right-click frame → Copy/Paste → Copy link, extract id= param)
//   and add it to SCREENS below. Use null as the first element until the ID is known.

(async () => {
  figma.skipInvisibleInstanceChildren = true;

  await Promise.all([
    figma.loadFontAsync({ family: 'Inter', style: 'Semi Bold' }),
    figma.loadFontAsync({ family: 'Inter', style: 'Regular' }),
    figma.loadFontAsync({ family: 'Inter', style: 'Medium' }),
  ]);

  // [sourceNodeId | null, displayName, col, row, section, description]
  // null = not yet captured in Figma (shown as dashed placeholder)
  const SCREENS = [
    // ── Hub ─────────────────────────────────────────────────────────────────
    ['24:2', 'Dashboard',         0, 0, 'Hub',            'Portfolio overview, signals, market context'],
    ['23:2', 'Chat',              1, 0, 'Hub',            'AI copilot — alpha mining, strategy analysis'],
    // ── Market Context ───────────────────────────────────────────────────────
    ['29:2', 'Worldviews',        0, 1, 'Market Context', 'Macro regime, sector views, market state'],
    ['31:2', 'Prediction Events', 1, 1, 'Market Context', 'Binary event markets (Kalshi/Polymarket)'],
    // ── Research ─────────────────────────────────────────────────────────────
    [null,   'Research Hub',      0, 2, 'Research',       'Unified tab: Alpha Mining · ML Training · Tuning'],
    ['25:2', 'Alpha Pool',        1, 2, 'Research',       'Backtest catalog, signal library, IC scores'],
    ['33:2', 'ML Training',       2, 2, 'Research',       'Train/tune ML models, walk-forward diagnostics'],
    ['32:2', 'Backtests',         3, 2, 'Research',       'IS/OOS results, parameter sweep, P&L curves'],
    // ── Operations ───────────────────────────────────────────────────────────
    ['28:2', 'Optimizer',         0, 3, 'Operations',     'Capital allocation across strategies (HRP/MVO)'],
    ['26:2', 'Strategies',        1, 3, 'Operations',     'Live/paper configs, promotions, kill switches'],
    ['27:2', 'Live',              2, 3, 'Operations',     'Real-time P&L, open positions, recent trades'],
    ['30:2', 'Observe',           3, 3, 'Operations',     'System metrics, agent activity, execution logs'],
    // ── Auth ─────────────────────────────────────────────────────────────────
    [null,   'Login',             0, 4, 'Auth',           'Email + password sign-in, BYOK API key entry'],
    [null,   'Sign Up',           1, 4, 'Auth',           'New account registration'],
    [null,   'Forgot Password',   2, 4, 'Auth',           'Reset password via email link'],
  ];

  // Navigation flows: [from, to, label]
  const FLOWS = [
    ['Dashboard',         'Chat',             'AI copilot'],
    ['Dashboard',         'Alpha Pool',       'click alpha'],
    ['Dashboard',         'Strategies',       'click strategy'],
    ['Chat',              'Alpha Pool',       'mine alphas'],
    ['Chat',              'Research Hub',     'start research'],
    ['Worldviews',        'Dashboard',        'context'],
    ['Prediction Events', 'Dashboard',        'context'],
    ['Research Hub',      'Alpha Pool',       'alpha tab'],
    ['Research Hub',      'ML Training',      'ML tab'],
    ['Research Hub',      'Backtests',        'tuning tab'],
    ['Alpha Pool',        'ML Training',      'train model'],
    ['Alpha Pool',        'Backtests',        'run backtest'],
    ['ML Training',       'Backtests',        'view results'],
    ['Backtests',         'Strategies',       'promote'],
    ['Strategies',        'Optimizer',        'optimize'],
    ['Strategies',        'Live',             'go live'],
    ['Optimizer',         'Strategies',       'apply'],
    ['Live',              'Observe',          'monitor'],
    ['Login',             'Dashboard',        'authenticated'],
    ['Sign Up',           'Login',            'after signup'],
    ['Forgot Password',   'Login',            'back to login'],
  ];

  const SECTION_COLORS = {
    'Hub':            { r: 0.12, g: 0.22, b: 0.40 },
    'Market Context': { r: 0.02, g: 0.30, b: 0.22 },
    'Research':       { r: 0.47, g: 0.21, b: 0.05 },
    'Operations':     { r: 0.23, g: 0.05, b: 0.46 },
    'Auth':           { r: 0.25, g: 0.20, b: 0.10 },
  };

  const FW = 420, FH = 260;
  const GAP_X = 100, GAP_Y = 80, LABEL_H = 64;
  const STEP_X = FW + GAP_X, STEP_Y = FH + LABEL_H + GAP_Y;

  const page = figma.currentPage;

  // Clear previous grid (idempotent)
  for (const n of page.children.filter(
    c => c.getSharedPluginData('rivus_all_views', 'grid') === '1'
  )) n.remove();

  // Fetch source node IDs in parallel (null IDs return null)
  const srcNodes = await Promise.all(
    SCREENS.map(([id]) => id ? figma.getNodeByIdAsync(id) : Promise.resolve(null))
  );

  const cellByName = {};
  // Collect ALL reactions here — never read back from node.reactions
  // (Figma returns stored reactions in old `action:` format which then fails on re-set)
  const pendingReactions = {};

  // ── Build tiles ───────────────────────────────────────────────────────────
  for (let i = 0; i < SCREENS.length; i++) {
    const [srcId, name, col, row, section, desc] = SCREENS[i];
    const src = srcNodes[i];
    const x = col * STEP_X, y = row * STEP_Y;
    const color = SECTION_COLORS[section];
    const isCaptured = srcId !== null;

    // Section badge
    const badge = figma.createRectangle();
    badge.resize(FW, LABEL_H - 6);
    badge.x = x; badge.y = y;
    badge.fills = [{ type: 'SOLID', color }];
    badge.cornerRadius = 8;
    badge.setSharedPluginData('rivus_all_views', 'grid', '1');
    page.appendChild(badge);

    const lbl = figma.createText();
    lbl.fontName = { family: 'Inter', style: 'Semi Bold' };
    lbl.characters = name;
    lbl.fontSize = 20;
    lbl.fills = [{ type: 'SOLID', color: { r: 1, g: 1, b: 1 } }];
    lbl.x = x + 14; lbl.y = y + 8;
    lbl.setSharedPluginData('rivus_all_views', 'grid', '1');
    page.appendChild(lbl);

    const sectionTag = figma.createText();
    sectionTag.fontName = { family: 'Inter', style: 'Regular' };
    sectionTag.characters = section;
    sectionTag.fontSize = 11;
    sectionTag.fills = [{ type: 'SOLID', color: { r: 0.7, g: 0.7, b: 0.8 } }];
    sectionTag.x = x + 14; sectionTag.y = y + LABEL_H - 14;
    sectionTag.setSharedPluginData('rivus_all_views', 'grid', '1');
    page.appendChild(sectionTag);

    // Tile frame
    const cell = figma.createFrame();
    cell.name = name;
    cell.resize(FW, FH);
    cell.x = x; cell.y = y + LABEL_H;
    cell.fills = [{ type: 'SOLID', color, opacity: isCaptured ? 0.12 : 0.06 }];
    cell.strokes = [{ type: 'SOLID', color, opacity: isCaptured ? 0.5 : 0.3 }];
    cell.strokeWeight = isCaptured ? 2 : 1;
    cell.dashPattern = isCaptured ? [] : [8, 6];
    cell.cornerRadius = 6;
    cell.setSharedPluginData('rivus_all_views', 'grid', '1');

    // Screen description
    if (desc) {
      const descText = figma.createText();
      descText.fontName = { family: 'Inter', style: 'Regular' };
      descText.characters = desc;
      descText.fontSize = 13;
      descText.fills = [{ type: 'SOLID', color, opacity: 0.7 }];
      descText.x = 14; descText.y = 14;
      descText.resize(FW - 28, 36);
      descText.textAutoResize = 'HEIGHT';
      cell.appendChild(descText);
    }

    // CTA hint
    const hintText = isCaptured ? '▶  Open ' + name : '○  Not yet captured';
    const hint = figma.createText();
    hint.fontName = { family: 'Inter', style: isCaptured ? 'Regular' : 'Regular' };
    hint.characters = hintText;
    hint.fontSize = 15;
    hint.fills = [{ type: 'SOLID', color, opacity: isCaptured ? 0.8 : 0.4 }];
    hint.x = 14; hint.y = FH / 2;
    cell.appendChild(hint);

    if (!isCaptured) {
      const captureNote = figma.createText();
      captureNote.fontName = { family: 'Inter', style: 'Regular' };
      captureNote.characters = 'Run generate_figma_design to capture';
      captureNote.fontSize = 11;
      captureNote.fills = [{ type: 'SOLID', color, opacity: 0.35 }];
      captureNote.x = 14; captureNote.y = FH / 2 + 22;
      cell.appendChild(captureNote);
    }

    page.appendChild(cell);
    cellByName[name] = cell;

    // Queue the "open real frame" reaction — DO NOT set yet
    if (src) {
      pendingReactions[name] = [{
        trigger: { type: 'ON_CLICK' },
        actions: [{
          type: 'NODE',
          destinationId: src.id,
          navigation: 'NAVIGATE',
          transition: null,
          preserveScrollPosition: false,
        }],
      }];
    }
  }

  // ── Queue flow connections ────────────────────────────────────────────────
  for (const [from, to] of FLOWS) {
    const toCell = cellByName[to];
    if (!cellByName[from] || !toCell) continue;
    if (!pendingReactions[from]) pendingReactions[from] = [];
    pendingReactions[from].push({
      trigger: { type: 'ON_CLICK' },
      actions: [{
        type: 'NODE',
        destinationId: toCell.id,
        navigation: 'NAVIGATE',
        transition: null,
        preserveScrollPosition: false,
      }],
    });
  }

  // ── Set all reactions in one pass — never read back from nodes ────────────
  for (const [name, reactions] of Object.entries(pendingReactions)) {
    cellByName[name].reactions = reactions;
  }

  const captured = SCREENS.filter(([id]) => id !== null).length;
  const total    = SCREENS.length;
  figma.viewport.scrollAndZoomIntoView(Object.values(cellByName));
  figma.closePlugin(
    `Done! ${total} tiles (${captured} linked, ${total - captured} pending capture) + ${FLOWS.length} flow connections on "${page.name}".`
  );
})();
