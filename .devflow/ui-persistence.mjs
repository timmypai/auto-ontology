// Browser-only driver. It never receives a Docker socket or production credentials.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { chromium } from '/tmp/pw/node_modules/playwright/index.mjs';

const mode = process.argv[2];
assert.ok(['given', 'import', 'read'].includes(mode));
const origin = process.env.DEVFLOW_BASE_URL;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const identifier = 'AO-P1-SYNTH-001';
const description = 'Synthetic persistence sample, no personal or production data.';
const browser = await chromium.launch({ headless: true });
try {
  // Every invocation uses a new context with no storageState/cookies from the previous run.
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await context.route('**/*', route => {
    if (new URL(route.request().url()).origin === origin) return route.continue();
    return route.abort();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(60000);
  await page.goto(`${origin}/login?next=/settings/import-export`);
  await page.getByLabel('Email', { exact: true }).fill(process.env.AUTO_ONTOLOGY_ADMIN_EMAIL);
  await page.getByLabel('Password', { exact: true }).fill(process.env.AUTO_ONTOLOGY_ADMIN_PASSWORD);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.waitForURL(`${origin}/settings/import-export`);
  await page.getByRole('heading', { name: 'Import Model', exact: true }).waitFor();
  if (mode === 'given') {
    const response = await context.request.get(`${origin}/api/terms?query=${identifier}`);
    assert.equal(response.status(), 200);
    const body = await response.json();
    assert.equal(body.total, 0, 'synthetic term must not exist before the initial import');
    console.log('PASS fresh browser login; synthetic term absent');
  } else {
    if (mode === 'import') {
      await page.getByRole('button', { name: 'Upload a Auto Ontology or Apache Ossie model YAML file', exact: true }).locator('input[type=file]').setInputFiles('/fixture/model.yaml');
      for (const label of ['Replace Existing Data', 'Regenerate Embeddings']) {
        const toggle = page.getByRole('switch', { name: label });
        if (await toggle.getAttribute('aria-checked') === 'true') await toggle.click();
        assert.equal(await toggle.getAttribute('aria-checked'), 'false');
      }
      await page.getByRole('button', { name: 'Import', exact: true }).click();
      const responsePromise = page.waitForResponse(response => new URL(response.url()).pathname === '/api/model/import');
      await page.getByRole('dialog').getByRole('button', { name: 'Import', exact: true }).click();
      const response = await responsePromise;
      const query = new URL(response.url()).searchParams;
      assert.equal(query.get('embed'), 'false');
      assert.equal(query.get('replace'), 'false');
      assert.equal(response.status(), 200);
      const imported = await response.json();
      assert.equal(imported.success, true);
      assert.equal(imported.summary.terms, 1);
      for (const entity of ['databases', 'schemas', 'tables', 'terms']) {
        assert.equal(imported.summary.created[entity] + imported.summary.skipped[entity], 1);
      }
      console.log('Import summary:', JSON.stringify(imported.summary));
      await page.getByText('Import Summary', { exact: true }).waitFor();
    }
    await page.goto(`${origin}/terms`);
    const card = page.getByRole('button').filter({ has: page.getByRole('heading', { name: identifier, exact: true }) });
    try {
      await card.waitFor();
    } catch (error) {
      // Only the authenticated synthetic terms page is captured, never the login form.
      assert.equal(new URL(page.url()).pathname, '/terms');
      await page.screenshot({ path: `/evidence/${mode}-failure.png`, fullPage: true });
      console.log('Synthetic terms page:', await page.locator('body').innerText());
      const response = await context.request.get(`${origin}/api/terms`);
      const body = await response.json();
      console.log('Synthetic terms response:', response.status(), JSON.stringify(body));
      throw error;
    }
    assert.equal(await card.count(), 1);
    await card.getByText(description, { exact: true }).waitFor();
    await card.click();
    await page.waitForURL(url => url.pathname === '/terms' && Boolean(url.searchParams.get('focus')));
    const liveId = new URL(page.url()).searchParams.get('focus');
    assert.ok(liveId);
    await page.getByText(description, { exact: true }).first().waitFor();
    await page.screenshot({ path: `/evidence/${mode}.png`, fullPage: true });
    await fs.writeFile(`/evidence/${mode}.json`, JSON.stringify({ identifier, description, live_id: liveId, fresh_context: true }));
    console.log(`PASS ${mode}: UI identifier=${identifier}, live_id=${liveId}, content=${description}`);
  }
  await context.close();
} finally {
  await browser.close();
}
