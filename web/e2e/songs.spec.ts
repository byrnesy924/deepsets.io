import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

test.beforeEach(async ({ page }) => {
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));
});

const songsHeading = (page: Page) => page.getByRole('heading', { name: 'Songs on this link' });

test('opens a link’s songs from the details panel and closes back to it', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await page.getByRole('button', { name: '2 songs: Played Joy Orbison' }).press('Enter');
  await expect(songsHeading(page)).toBeFocused();
  await expect(page.getByRole('region', { name: 'Plays' })).toContainText('Sample track 2');
  await expect(page).toHaveURL(/edge=played/);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(songsHeading(page)).toBeHidden();
  await expect(page.getByRole('heading', { name: 'Ben UFO' })).toBeVisible();
});

test('path steps list their songs, and a song opens its link', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await page.getByRole('combobox', { name: /Find a path/ }).fill('skream');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await page.getByRole('button', { name: '1 song: Joy Orbison and Skream' }).click();
  await page.getByRole('button', { name: /Sample track 1/ }).click();
  await expect(songsHeading(page)).toBeVisible();
});

test('shows an error with Retry', async ({ page }) => {
  await page.goto('/?plays=fail&edge=remixed:Joy+Orbison-%3ESkream');
  await expect(page.getByRole('alert')).toContainText('502');
  await page.getByRole('button', { name: 'Retry' }).click();
  await expect(page.getByRole('region', { name: 'Plays' })).toContainText('Sample track 1');
});

test('a link on the canvas is clickable with a selection, not on the overview', async ({
  page,
}) => {
  // Midpoint of Joy Orbison -> Skream in page coordinates (dev-only window.__sigma).
  const midpoint = async () => {
    await page.waitForFunction(() => '__sigma' in window);
    await page.waitForTimeout(1500); // let the camera settle
    return page.evaluate(() => {
      const { __sigma: sigma } = window as unknown as {
        __sigma: {
          graphToViewport(p: { x: number; y: number }): { x: number; y: number };
          getContainer(): HTMLElement;
        };
      };
      const p = sigma.graphToViewport({ x: 0, y: 0 });
      const box = sigma.getContainer().getBoundingClientRect();
      return { x: box.left + p.x, y: box.top + p.y };
    });
  };

  await page.goto('/');
  const overview = await midpoint();
  await page.mouse.move(overview.x, overview.y);
  await page.mouse.click(overview.x, overview.y);
  await expect(songsHeading(page)).toBeHidden();

  await page.goto('/?node=Joy+Orbison');
  const selected = await midpoint();
  await page.mouse.move(selected.x, selected.y, { steps: 5 });
  await page.mouse.click(selected.x, selected.y);
  await expect(songsHeading(page)).toBeVisible();
});
