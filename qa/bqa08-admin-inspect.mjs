import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import { createRequire } from 'node:module';
import { chromium } from 'playwright';
import { bqa08RouteLabel, classifyBqa08Request } from './bqa08-readonly-guard.mjs';
import { bqa08ExitCode } from './bqa08-outcome.mjs';
import { installBqa08Transport } from './bqa08-transport.mjs';
import { createBqa08Session } from './bqa08-session.mjs';
import { writeBqa08BlockedReport } from './bqa08-block-report.mjs';
import { waitForBqa08FinalDocument } from './bqa08-final-document.mjs';
import { BQA08_CHROMIUM_ARGS } from './bqa08-browser-network.mjs';

const require = createRequire(import.meta.url);
// Live use remains disabled until redirect interception and socket controls have
// been integration-tested. Do not remove this gate as an acceptance shortcut.
throw new Error('BQA-08 live execution disabled pending network hardening.');
const ORIGIN = 'https://qa.bakata.store';
const MODULES = [
  ['bakata-market', 'market'],
  ['bakata-catalog-review', 'catalogReview'],
  ['bakata-alert-dashboard', 'alerts'],
  ['bakata-commercial-center', 'commercial'],
  ['bakata-operational-center', 'operations'],
  ['bakata-marketing-center', 'marketing'],
  ['bakata-marketing-portfolio', 'marketingPortfolio'],
];

function argument(name) {
  const prefix = `--${name}=`;
  return process.argv.find(value => value.startsWith(prefix))?.slice(prefix.length) ?? null;
}

const profileDir = argument('profile-dir');
assert(profileDir && isAbsolute(profileDir), 'A protected local profile directory is required.');
const reportDir = argument('report-dir');
assert(reportDir && isAbsolute(reportDir), 'A protected local report directory is required.');
const basicPassword = process.env.BAKATA_QA_HTTP_PASSWORD;
assert.equal(process.env.BAKATA_QA_HTTP_USER, 'qa-review', 'QA HTTP Basic Auth user is missing.');
assert(basicPassword && basicPassword.length >= 16, 'QA HTTP Basic Auth password is missing.');
const session = createBqa08Session({ origin: ORIGIN, classifyBase: classifyBqa08Request });
const interrupted = new AbortController();
let safetyStopped = false;
let safetyReason = 'unexpected-traffic';
let expectedClose = false;

async function closeContext(context) {
  expectedClose = true;
  await context.close();
}

const counters = {
  allowedRequests: 0,
  blockedExternal: 0,
  blockedWrites: 0,
  blockedUnsafeGet: 0,
  blockedReasons: {},
  blockedEvents: [],
  httpErrors: [],
  failedRequests: [],
  browserErrors: 0,
  consoleErrors: 0,
};

function boundedIncrement(object, key) {
  object[key] = (object[key] ?? 0) + 1;
}

function recordBlocked(request, decision) {
  if (decision.reason === 'external-origin') counters.blockedExternal++;
  else if (decision.reason === 'write-method-blocked') counters.blockedWrites++;
  else counters.blockedUnsafeGet++;
  boundedIncrement(counters.blockedReasons, decision.reason);
  if (counters.blockedEvents.length < 100) {
    counters.blockedEvents.push({
      method: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].includes(request.method())
        ? request.method() : '[other]',
      route: decision.route,
      reason: decision.reason,
    });
  }
}

function attachPageTelemetry(context) {
  const attachedPages = new WeakSet();
  const attach = page => {
    if (attachedPages.has(page)) return;
    attachedPages.add(page);
    page.on('pageerror', () => { counters.browserErrors++; });
    page.on('console', message => {
      if (message.type() === 'error') counters.consoleErrors++;
    });
    page.on('response', response => {
      const url = response.url();
      if (new URL(url).origin === ORIGIN && response.status() >= 400) {
        if (counters.httpErrors.length < 100) {
          counters.httpErrors.push({ route: bqa08RouteLabel(url), status: response.status() });
        }
      }
    });
    page.on('requestfailed', request => {
      const decision = classifyBqa08Request({
        method: request.method(),
        rawUrl: request.url(),
        phase: session.phase,
      });
      if (!decision.allowed) return;
      if (new URL(request.url()).origin === ORIGIN && counters.failedRequests.length < 100) {
        counters.failedRequests.push({
          route: bqa08RouteLabel(request.url()),
          method: ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())
            ? request.method() : '[other]',
        });
      }
    });
  };
  for (const page of context.pages()) attach(page);
  context.on('page', attach);
}

async function launchLocalContext() {
  const context = await chromium.launchPersistentContext(profileDir, {
    headless: false,
    viewport: { width: 1280, height: 900 },
    locale: 'es-CO',
    serviceWorkers: 'block',
    args: [...BQA08_CHROMIUM_ARGS],
    acceptDownloads: false,
    httpCredentials: {
      username: 'qa-review',
      password: basicPassword,
      origin: ORIGIN,
    },
  });
  context.on('close', () => {
    if (!expectedClose && !safetyStopped) {
      safetyStopped = true;
      safetyReason = 'browser-closed';
      interrupted.abort();
    }
  });
  context.setDefaultTimeout(12000);
  await installBqa08Transport(context, {
    classify: request => session.classify(request),
    onAllowed: () => { counters.allowedRequests++; },
    onBlocked: (request, decision) => {
      safetyStopped = true;
      safetyReason = 'unexpected-traffic';
      recordBlocked(request, decision);
      interrupted.abort();
      void closeContext(context).catch(() => {});
    },
    onStart: () => session.begin(),
    onEnd: () => session.end(),
  });
  attachPageTelemetry(context);
  return context;
}

function finalPageState(page) {
  const url = new URL(page.url());
  const route = bqa08RouteLabel(url.href);
  const loginRequired = url.pathname === '/wp-login.php';
  return {
    route,
    loginRequired,
    adminLocation: url.pathname.startsWith('/wp-admin/'),
  };
}

async function authenticate(page) {
    await page.goto(`${ORIGIN}/wp-admin/`, { waitUntil: 'domcontentloaded', timeout: 30000 });
    console.log('Complete WordPress QA sign-in in the visible browser window. Credentials stay in that UI.');
    console.log('After the dashboard loads, return here and press Enter to close the auth phase.');
    const { createInterface } = await import('node:readline/promises');
    const readline = createInterface({ input: process.stdin, output: process.stdout });
    try {
      await readline.question('', { signal: interrupted.signal });
    } finally {
      readline.close();
    }
    const state = finalPageState(page);
    const landmarks = await page.evaluate(() =>
      Boolean(document.querySelector('#wpadminbar') && document.querySelector('#adminmenu')));
    if (state.route !== 'dashboard' || !state.adminLocation || state.loginRequired || !landmarks) {
      console.error('BQA-08 authentication phase did not reach an admin page; inspection was not started.');
      return false;
    }
    session.transitionToInspect();
    console.log('Authentication complete; the same context is now irreversibly read-only.');
    return true;
}

async function auditPage(page, label) {
  await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
  const axeResult = await page.evaluate(async () => {
    const result = await window.axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'] },
    });
    return result.violations.map(violation => ({
      id: violation.id,
      impact: violation.impact ?? 'unknown',
      nodeCount: violation.nodes.length,
    }));
  });
  return { label, violations: axeResult };
}

async function inspectDashboard(page) {
  const response = await page.goto(`${ORIGIN}/wp-admin/`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await waitForBqa08FinalDocument(page);
  const state = finalPageState(page);
  if (state.loginRequired) {
    return {
      status: 'BLOCKED',
      httpStatus: null,
      redirect: 'login-required',
      landmarks: { adminBar: false, adminMenu: false, pageHeading: false, intelligenceMenuLink: false },
      permissions: { dashboardAccess: false, intelligenceMenuLink: false, capabilityDenied: false },
      axe: null,
    };
  }
  if (response?.status() === 403) {
    return {
      status: 'BLOCKED',
      httpStatus: 403,
      redirect: 'capability-denied',
      landmarks: { adminBar: false, adminMenu: false, pageHeading: false, intelligenceMenuLink: false },
      permissions: { dashboardAccess: false, intelligenceMenuLink: false, capabilityDenied: true },
      axe: null,
    };
  }
  const landmarks = await page.evaluate(() => ({
    adminBar: Boolean(document.querySelector('#wpadminbar')),
    adminMenu: Boolean(document.querySelector('#adminmenu')),
    pageHeading: Boolean(document.querySelector('#wpbody-content h1, #wpbody-content h2')),
    intelligenceMenuLink: [...document.querySelectorAll('#adminmenu a[href]')].some(anchor => {
      try {
        const target = new URL(anchor.href, location.origin);
        return target.pathname === '/wp-admin/admin.php'
          && target.searchParams.get('page') === 'bakata-intelligence';
      } catch { return false; }
    }),
  }));
  const axe = response?.status() === 200 ? await auditPage(page, 'dashboard') : null;
  const dashboardLandmarks = landmarks.adminBar && landmarks.adminMenu && landmarks.pageHeading;
  const permissionAuthorized = landmarks.adminMenu && landmarks.intelligenceMenuLink;
  const expectedRoute = state.route === 'dashboard';
  const axePass = !axe || axe.violations.length === 0;
  const status = response?.status() === 200 && expectedRoute && dashboardLandmarks && axePass
    ? (permissionAuthorized ? 'PASS' : 'BLOCKED')
    : 'FAIL';
  return {
    status,
    httpStatus: response?.status() ?? null,
    redirect: permissionAuthorized ? state.route : 'capability-limited',
    landmarks,
    permissions: {
      dashboardAccess: dashboardLandmarks,
      intelligenceMenuLink: landmarks.intelligenceMenuLink,
      capabilityDenied: !permissionAuthorized,
    },
    axe,
  };
}

async function inspectIntelligence(page) {
  const response = await page.goto(`${ORIGIN}/wp-admin/admin.php?page=bakata-intelligence`, {
    waitUntil: 'domcontentloaded',
    timeout: 30000,
  });
  await waitForBqa08FinalDocument(page);
  const state = finalPageState(page);
  if (state.loginRequired) {
    return {
      status: 'BLOCKED',
      httpStatus: null,
      redirect: 'login-required',
      landmarks: { adminBar: false, adminMenu: false, intelligenceRoot: false, heading: false },
      permissions: { intelligenceAccess: false, capabilityDenied: false },
      modules: Object.fromEntries(MODULES.map(([, key]) => [key, false])),
      axe: null,
    };
  }
  if (response?.status() === 403) {
    return {
      status: 'BLOCKED',
      httpStatus: 403,
      redirect: 'capability-denied',
      landmarks: { adminBar: false, adminMenu: false, intelligenceRoot: false, heading: false },
      permissions: { intelligenceAccess: false, capabilityDenied: true },
      modules: Object.fromEntries(MODULES.map(([, key]) => [key, false])),
      axe: null,
    };
  }
  const inspection = await page.evaluate(modules => {
    const intelligenceRoot = document.querySelector('.wrap.bk-intel');
    const headings = [...document.querySelectorAll('.wrap.bk-intel h1')];
    const moduleLinks = [...document.querySelectorAll('.wrap.bk-intel a.bk-module[href]')];
    const presentPages = new Set();
    for (const link of moduleLinks) {
      try {
        const target = new URL(link.href, location.origin);
        if (target.origin === location.origin && target.pathname === '/wp-admin/admin.php') {
          presentPages.add(target.searchParams.get('page'));
        }
      } catch { /* malformed/non-local links are not counted */ }
    }
    return {
      landmarks: {
        adminBar: Boolean(document.querySelector('#wpadminbar')),
        adminMenu: Boolean(document.querySelector('#adminmenu')),
        intelligenceRoot: Boolean(intelligenceRoot),
        heading: headings.some(heading => heading.textContent?.trim() === 'Bakatá Intelligence'),
      },
      modules: Object.fromEntries(modules.map(([slug, key]) => [key, presentPages.has(slug)])),
    };
  }, MODULES);
  const axe = response?.status() === 200 && inspection.landmarks.intelligenceRoot
    ? await auditPage(page, 'intelligence') : null;
  if(response?.status()===200&&!inspection.landmarks.intelligenceRoot) {
    return {
      status:'BLOCKED',
      httpStatus:200,
      redirect:'intelligence-screen-unavailable-or-capability-denied',
      landmarks:inspection.landmarks,
      permissions:{intelligenceAccess:false,capabilityDenied:true},
      modules:Object.fromEntries(MODULES.map(([,key])=>[key,false])),
      moduleCount:0,
      axe:null,
    };
  }
  const complete = Object.values(inspection.modules).every(Boolean);
  const landmarksPass = inspection.landmarks.adminBar
    && inspection.landmarks.adminMenu
    && inspection.landmarks.intelligenceRoot
    && inspection.landmarks.heading;
  const axePass = !axe || axe.violations.length === 0;
  return {
    status: response?.status() === 200 && landmarksPass && complete && axePass ? 'PASS' : 'FAIL',
    httpStatus: response?.status() ?? null,
    redirect: state.route,
    landmarks: inspection.landmarks,
    permissions: {
      intelligenceAccess: inspection.landmarks.adminMenu && inspection.landmarks.intelligenceRoot,
      capabilityDenied: false,
    },
    modules: inspection.modules,
    moduleCount: Object.values(inspection.modules).filter(Boolean).length,
    axe,
  };
}

async function inspect(context, page) {
  const started = Date.now();
  const cases = [];
  const axeAudits = [];
  try {
    page.setDefaultNavigationTimeout(30000);
    try {
      cases.push({ name: 'BQA-08 WordPress dashboard read-only', ...(await inspectDashboard(page)) });
    } catch {
      cases.push({
        name: 'BQA-08 WordPress dashboard read-only',
        status: 'FAIL',
        httpStatus: null,
        redirect: 'navigation-error',
        landmarks: { adminBar: false, adminMenu: false, pageHeading: false, intelligenceMenuLink: false },
        permissions: { dashboardAccess: false, intelligenceMenuLink: false, capabilityDenied: false },
        axe: null,
      });
    }
    if (safetyStopped) throw new Error('Inspection stopped');
    if (cases[0].axe) axeAudits.push(cases[0].axe);
    if (cases[0].status === 'BLOCKED') {
      cases.push({ name: 'BQA-08 Bakatá Intelligence read-only', status: 'BLOCKED', redirect: 'dashboard-blocked', axe: null });
    } else try {
      cases.push({ name: 'BQA-08 Bakatá Intelligence read-only', ...(await inspectIntelligence(page)) });
    } catch {
      cases.push({
        name: 'BQA-08 Bakatá Intelligence read-only',
        status: 'FAIL',
        httpStatus: null,
        redirect: 'navigation-error',
        landmarks: { adminBar: false, adminMenu: false, intelligenceRoot: false, heading: false },
        permissions: { intelligenceAccess: false, capabilityDenied: false },
        modules: Object.fromEntries(MODULES.map(([, key]) => [key, false])),
        moduleCount: 0,
        axe: null,
      });
    }
    if (safetyStopped) throw new Error('Inspection stopped');
    if (cases[1].axe) axeAudits.push(cases[1].axe);
    cases.push({
      name: 'BQA-08 read-only request policy',
      status: counters.blockedExternal + counters.blockedWrites + counters.blockedUnsafeGet === 0
        ? 'PASS' : 'BLOCKED',
      blockedExternal: counters.blockedExternal,
      blockedWrites: counters.blockedWrites,
      blockedUnsafeGet: counters.blockedUnsafeGet,
      note: 'All disallowed requests were aborted locally; any blocked dependency requires review, not a policy exception.',
    });
    cases.push({
      name: 'BQA-08 browser and HTTP error audit',
      status: counters.browserErrors + counters.consoleErrors
          + counters.httpErrors.length + counters.failedRequests.length === 0
        ? 'PASS' : 'FAIL',
      browserErrors: counters.browserErrors,
      consoleErrors: counters.consoleErrors,
      httpErrors: counters.httpErrors.length,
      failedRequests: counters.failedRequests.length,
    });
  } finally {
    await closeContext(context);
  }

  const report = {
    schema: 'bqa08-readonly-v1',
    target: 'QA only',
    phase: 'inspection',
    startedAt: new Date(started).toISOString(),
    finishedAt: new Date().toISOString(),
    durationMs: Date.now() - started,
    cases,
    axeAudits,
    requestSafety: {
      allowedSameOriginReadRequests: counters.allowedRequests,
      blockedExternal: counters.blockedExternal,
      blockedWrites: counters.blockedWrites,
      blockedUnsafeGet: counters.blockedUnsafeGet,
      blockedReasons: counters.blockedReasons,
      blockedEvents: counters.blockedEvents,
    },
    errors: {
      browserErrors: counters.browserErrors,
      consoleErrors: counters.consoleErrors,
      httpErrors: counters.httpErrors,
      failedRequests: counters.failedRequests,
    },
    summary: {
      total: cases.length,
      passed: cases.filter(item => item.status === 'PASS').length,
      failed: cases.filter(item => item.status === 'FAIL').length,
      blocked: cases.filter(item => item.status === 'BLOCKED').length,
      axeViolations: axeAudits.reduce((sum, item) => sum + item.violations.length, 0),
    },
  };
  await mkdir(reportDir, { recursive: true });
  await writeFile(join(reportDir, 'report.json'), JSON.stringify(report, null, 2), { mode: 0o600 });
  console.log(JSON.stringify({
    reportPath: join(reportDir, 'report.json'),
    summary: report.summary,
    blockedExternal: counters.blockedExternal,
    blockedWrites: counters.blockedWrites,
    blockedUnsafeGet: counters.blockedUnsafeGet,
  }));
  process.exitCode = bqa08ExitCode(report.summary);
}

try {
  const context = await launchLocalContext();
  try {
    const page = context.pages()[0] ?? await context.newPage();
    if (await authenticate(page)) await inspect(context, page);
    else process.exitCode = 2;
  } finally {
    await closeContext(context);
  }
} catch (error) {
  console.error(error?.name === 'TimeoutError'
    ? 'BQA-08 stopped after a navigation timeout; no request data was recorded.'
    : 'BQA-08 stopped safely; details were withheld from output.');
  process.exitCode = 1;
} finally {
  if (safetyStopped) {
    try {
      await writeBqa08BlockedReport(reportDir, safetyReason);
      console.error('BQA-08 BLOCKED: sanitized report retained locally.');
      process.exitCode = 2;
    } catch {
      console.error('BQA-08 BLOCKED: could not write sanitized report.');
      process.exitCode = 1;
    }
  }
}
