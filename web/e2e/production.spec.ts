// Runs against `vite preview` (the production build) with the production security headers from
// security/headers.json, the same ones CloudFront sends. Catches a CSP that would break the live
// site (an inline script, a third-party request, eval in a dependency) before it ships.
import { expect, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

test('the production build works under the production CSP', async ({ page }) => {
  const violations: string[] = [];
  page.on('console', (message) => {
    if (/Content Security Policy|Refused to/i.test(message.text())) violations.push(message.text());
  });
  page.on('pageerror', (error) => violations.push(error.message));
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));

  const response = await page.goto('/?node=Ben%20UFO');
  expect(response?.headers()['content-security-policy']).toContain("script-src 'self'");

  // Lazy graph chunk, WebGL canvas, details panel and the lazily loaded chat mock all run.
  await expect(page.getByRole('complementary').getByRole('heading', { level: 2 })).toHaveText(
    'Ben UFO',
  );
  await expect(page.locator('canvas').first()).toBeVisible();
  await page.getByRole('button', { name: 'Ask the Selector' }).click();
  await page
    .getByRole('textbox', { name: 'Ask the Selector a question' })
    .fill('Who is Ben UFO linked to?');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Good answer' })).toBeVisible();

  expect(violations).toEqual([]);
});
