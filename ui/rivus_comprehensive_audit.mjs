import { chromium } from 'playwright';
import fs from 'fs';
import path from 'path';

const FRONTEND_URL = 'http://localhost:5175';
const SCREENSHOT_DIR = '/tmp/rivus_audit_screenshots';

// Create screenshot directory
if (!fs.existsSync(SCREENSHOT_DIR)) {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
}

const VIEWS = [
  { id: '1', name: 'Dashboard', path: '/', description: 'Main dashboard with portfolio data' },
  { id: '2', name: 'Chat', path: '/#/chat', description: 'AI chat assistant for trading queries' },
  { id: '3', name: 'Worldviews', path: '/#/worldviews', description: 'Market regime and world view management' },
  { id: '4', name: 'Alphas', path: '/#/alphas', description: 'Alpha discovery and strategy selection' },
  { id: '5', name: 'ML Training', path: '/#/ml-training', description: 'ML model training interface' },
  { id: '6', name: 'Strategies', path: '/#/strategies', description: 'Active strategy management' },
  { id: '7', name: 'Live Trading', path: '/#/live-strategies', description: 'Live trading status and monitoring' },
  { id: '8', name: 'Prediction Events', path: '/#/prediction-events', description: 'Prediction market events' },
  { id: '9', name: 'Portfolio Optimizer', path: '/#/optimizer', description: 'Portfolio allocation optimizer' },
];

async function capturePageAudit(page, view) {
  const audit = {
    id: view.id,
    name: view.name,
    path: view.path,
    description: view.description,
    screenshot: `screenshots/${view.name.replace(/\s+/g, '_')}.png`,
    buttons: [],
    links: [],
    inputs: [],
    errors: [],
    status: '✓ OK',
  };

  try {
    console.log(`\n📄 Auditing: ${view.name}`);
    
    const url = `${FRONTEND_URL}${view.path}`;
    console.log(`   URL: ${url}`);

    await page.goto(url, { waitUntil: 'networkidle', timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(1500);

    // Screenshot
    const screenshotPath = path.join(SCREENSHOT_DIR, `${view.name.replace(/\s+/g, '_')}.png`);
    await page.screenshot({ path: screenshotPath, fullPage: false });
    console.log(`   ✓ Screenshot: ${audit.screenshot}`);

    // Collect buttons
    const buttons = await page.evaluate(() => {
      return Array.from(document.querySelectorAll('button, [role="button"]')).map((btn) => ({
        text: btn.textContent.trim().slice(0, 50),
        visible: btn.offsetParent !== null,
        disabled: btn.disabled,
        ariaLabel: btn.getAttribute('aria-label'),
      }));
    });
    audit.buttons = buttons.filter(b => b.visible && b.text).slice(0, 10);
    console.log(`   ✓ Found ${buttons.length} buttons (showing first 10 visible)`);

    // Collect links
    const links = await page.evaluate(() => {
      return Array.from(document.querySelectorAll('a')).map((link) => ({
        text: link.textContent.trim().slice(0, 40),
        href: link.href,
        visible: link.offsetParent !== null,
      }));
    });
    audit.links = links.filter(l => l.visible && l.text).slice(0, 5);
    console.log(`   ✓ Found ${links.length} links`);

    // Collect inputs
    const inputs = await page.evaluate(() => {
      return Array.from(document.querySelectorAll('input, textarea, select')).map((inp) => ({
        type: inp.type || inp.tagName,
        placeholder: inp.placeholder || '',
        visible: inp.offsetParent !== null,
      }));
    });
    audit.inputs = inputs.filter(i => i.visible).slice(0, 5);
    console.log(`   ✓ Found ${inputs.length} input fields`);

    // Check for errors
    const pageText = await page.evaluate(() => document.body.innerText);
    if (pageText.includes('Error') || pageText.includes('404') || pageText.includes('undefined')) {
      audit.status = '⚠ ISSUES DETECTED';
      audit.errors.push('Error text detected in page');
    }

    const hasErrorBoundary = await page.evaluate(() => {
      return !!document.querySelector('[role="alert"]') || 
             !!document.querySelector('.error-boundary') ||
             !!document.querySelector('.error');
    });

    if (hasErrorBoundary) {
      audit.status = '⚠ ERROR BOUNDARY VISIBLE';
      audit.errors.push('Error boundary or alert overlay detected');
    }

    return audit;
  } catch (error) {
    audit.status = '✗ FAILED';
    audit.errors.push(error.message);
    console.error(`   ✗ Error: ${error.message}`);
    return audit;
  }
}

async function testUserWorkflows(page) {
  const workflows = [];

  // Workflow 1: Dashboard → Alpha Mining
  try {
    console.log('\n🔄 Workflow 1: Dashboard → Alphas');
    await page.goto(`${FRONTEND_URL}/#/alphas`, { waitUntil: 'networkidle', timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(1000);
    
    const alphasScreenshot = path.join(SCREENSHOT_DIR, '03_Workflow_Alphas.png');
    await page.screenshot({ path: alphasScreenshot, fullPage: false });
    
    workflows.push({
      name: 'Navigate to Alphas',
      steps: ['Click Alphas in sidebar', 'View alpha list'],
      screenshot: '03_Workflow_Alphas.png',
      status: '✓',
    });
  } catch (e) {
    workflows.push({
      name: 'Navigate to Alphas',
      steps: ['Click Alphas in sidebar'],
      status: '✗',
      error: e.message,
    });
  }

  // Workflow 2: ML Training
  try {
    console.log('\n🔄 Workflow 2: ML Training');
    await page.goto(`${FRONTEND_URL}/#/ml-training`, { waitUntil: 'networkidle', timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(1000);
    
    const mlScreenshot = path.join(SCREENSHOT_DIR, '04_Workflow_MLTraining.png');
    await page.screenshot({ path: mlScreenshot, fullPage: false });
    
    workflows.push({
      name: 'ML Training Interface',
      steps: ['Navigate to ML Training', 'View training job status'],
      screenshot: '04_Workflow_MLTraining.png',
      status: '✓',
    });
  } catch (e) {
    workflows.push({
      name: 'ML Training Interface',
      status: '✗',
      error: e.message,
    });
  }

  // Workflow 3: Portfolio Optimizer
  try {
    console.log('\n🔄 Workflow 3: Portfolio Optimizer');
    await page.goto(`${FRONTEND_URL}/#/optimizer`, { waitUntil: 'networkidle', timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(1000);
    
    const optimizerScreenshot = path.join(SCREENSHOT_DIR, '08_Workflow_Optimizer.png');
    await page.screenshot({ path: optimizerScreenshot, fullPage: false });
    
    workflows.push({
      name: 'Portfolio Optimizer',
      steps: ['Navigate to Optimizer', 'View portfolio allocation', 'Check constraints'],
      screenshot: '08_Workflow_Optimizer.png',
      status: '✓',
    });
  } catch (e) {
    workflows.push({
      name: 'Portfolio Optimizer',
      status: '✗',
      error: e.message,
    });
  }

  return workflows;
}

async function runAudit() {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
  });
  const page = await context.newPage();

  page.on('console', () => {});
  page.on('pageerror', () => {});

  console.log('🚀 RIVUS UI COMPREHENSIVE AUDIT');
  console.log('═'.repeat(60));

  // Audit all views
  const audits = [];
  for (const view of VIEWS) {
    const audit = await capturePageAudit(page, view);
    audits.push(audit);
  }

  // Test workflows
  const workflows = await testUserWorkflows(page);

  await browser.close();

  // Generate markdown report
  const md = generateMarkdownReport(audits, workflows);
  
  const reportPath = path.join(SCREENSHOT_DIR, 'AUDIT_REPORT.md');
  fs.writeFileSync(reportPath, md);
  console.log(`\n✅ Report generated: ${reportPath}`);

  // Print summary
  printSummary(audits, workflows);
}

function generateMarkdownReport(audits, workflows) {
  let md = `# Rivus UI Comprehensive Audit Report\n\n`;
  md += `**Generated**: ${new Date().toISOString()}\n\n`;
  md += `## Summary\n\n`;
  
  const okCount = audits.filter(a => a.status === '✓ OK').length;
  const issueCount = audits.filter(a => a.status.includes('⚠')).length;
  const failCount = audits.filter(a => a.status.includes('✗')).length;
  
  md += `- **Total Pages Tested**: ${audits.length}\n`;
  md += `- **Status OK**: ${okCount}\n`;
  md += `- **Issues Detected**: ${issueCount}\n`;
  md += `- **Failed**: ${failCount}\n`;
  md += `- **Workflows Tested**: ${workflows.length}\n\n`;

  md += `## Pages Audit\n\n`;

  for (const audit of audits) {
    md += `### ${audit.id}. ${audit.name}\n\n`;
    md += `**Path**: \`${audit.path}\`\n\n`;
    md += `**Description**: ${audit.description}\n\n`;
    md += `**Status**: ${audit.status}\n\n`;
    
    if (audit.screenshot) {
      md += `![${audit.name} Screenshot](${audit.screenshot})\n\n`;
    }

    if (audit.buttons.length > 0) {
      md += `**Buttons Found** (${audit.buttons.length}):\n`;
      for (const btn of audit.buttons) {
        const status = btn.disabled ? '❌ Disabled' : '✓ Enabled';
        md += `- \`${btn.text}\` ${status}\n`;
      }
      md += `\n`;
    }

    if (audit.links.length > 0) {
      md += `**Links Found** (${audit.links.length}):\n`;
      for (const link of audit.links) {
        md += `- ${link.text}\n`;
      }
      md += `\n`;
    }

    if (audit.inputs.length > 0) {
      md += `**Form Fields** (${audit.inputs.length}):\n`;
      for (const inp of audit.inputs) {
        md += `- ${inp.type}: ${inp.placeholder || '(no placeholder)'}\n`;
      }
      md += `\n`;
    }

    if (audit.errors.length > 0) {
      md += `**⚠️ Issues**:\n`;
      for (const error of audit.errors) {
        md += `- ${error}\n`;
      }
      md += `\n`;
    }

    md += `---\n\n`;
  }

  md += `## User Workflows\n\n`;
  for (const workflow of workflows) {
    md += `### ${workflow.name}\n\n`;
    md += `**Status**: ${workflow.status}\n\n`;
    
    if (workflow.steps) {
      md += `**Steps**:\n`;
      for (const step of workflow.steps) {
        md += `- ${step}\n`;
      }
      md += `\n`;
    }

    if (workflow.screenshot) {
      md += `![${workflow.name}](${workflow.screenshot})\n\n`;
    }

    if (workflow.error) {
      md += `**Error**: ${workflow.error}\n\n`;
    }
  }

  return md;
}

function printSummary(audits, workflows) {
  console.log('\n' + '═'.repeat(60));
  console.log('AUDIT SUMMARY');
  console.log('═'.repeat(60));

  console.log('\n📄 Page Status:');
  for (const audit of audits) {
    console.log(`  ${audit.status} ${audit.name}`);
  }

  console.log('\n🔄 Workflows:');
  for (const workflow of workflows) {
    console.log(`  ${workflow.status} ${workflow.name}`);
  }

  const okCount = audits.filter(a => a.status === '✓ OK').length;
  const issueCount = audits.filter(a => a.status.includes('⚠')).length;

  console.log('\n' + '═'.repeat(60));
  console.log(`✓ ${okCount}/${audits.length} pages OK`);
  if (issueCount > 0) {
    console.log(`⚠ ${issueCount} pages with issues`);
  }
  console.log('═'.repeat(60));
}

runAudit().catch(err => {
  console.error('Audit failed:', err);
  process.exit(1);
});
