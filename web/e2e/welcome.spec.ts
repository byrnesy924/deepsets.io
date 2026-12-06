import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

// A first-time visitor: no stored "welcomed" flag.
test.use({ storageState: { cookies: [], origins: [] } });

test.beforeEach(async ({ page }) => {
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));
});

test('first visit shows the introduction once, and the button starts the map', async ({ page }) => {
  await page.goto('/');
  const dialog = page.getByRole('dialog', { name: 'Welcome to deepsets.io!' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('The Selector');
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  await dialog.getByRole('button', { name: 'Explore the graph' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('canvas').first()).toBeVisible();

  await page.reload();
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('a shared ?node= link skips the introduction', async ({ page }) => {
  await page.goto('/?node=Ben%20UFO');
  await expect(page.getByRole('dialog')).toHaveCount(0);
});
