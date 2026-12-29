import { expect, type Page, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

// A phone: narrow, touch-first (so `(pointer: coarse)` matches). Panels are bottom sheets.
test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

test.beforeEach(async ({ page }) => {
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));
});

const search = (page: Page) => page.getByRole('combobox', { name: 'Search artists' });
const songsHeading = (page: Page) => page.getByRole('heading', { name: 'Songs on this link' });

test('closing an artist goes back to the map, not the search box', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await expect(page.getByRole('heading', { name: 'Ben UFO' })).toBeVisible();

  await page.getByRole('button', { name: 'Close details' }).tap();

  await expect(page.getByRole('complementary')).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  // Focusing the search box would raise the keyboard and open the artist list over the map.
  await expect(search(page)).not.toBeFocused();
  await expect(page.getByRole('listbox', { name: 'Artists' })).toBeHidden();
});

test('closing a link’s songs goes straight back to the map', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await page.getByRole('button', { name: '2 songs: Played Joy Orbison' }).tap();
  await expect(songsHeading(page)).toBeVisible();

  await page.getByRole('button', { name: 'Close songs' }).tap();

  // Not back to the artist's sheet (desktop does that): the sheet shows one panel at a time.
  await expect(page.getByRole('complementary')).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  await expect(search(page)).not.toBeFocused();
  await expect(page.getByRole('listbox', { name: 'Artists' })).toBeHidden();
});

test('a selected artist sits between the top buttons and the sheet', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await expect(page.getByRole('heading', { name: 'Ben UFO' })).toBeVisible();
  await page.waitForFunction(() => '__sigma' in window); // dev-only handle

  // The tools step aside for the sheet (there is little map left) and return with the map.
  const islands = page.getByRole('button', { name: 'Islands' });
  await expect(islands).toBeHidden();

  const ask = await page.getByRole('button', { name: 'Ask the Selector' }).boundingBox();
  const sheet = await page.getByRole('complementary').boundingBox();
  if (ask === null || sheet === null) throw new Error('Ask button or sheet not on screen');
  const nodeY = await page.evaluate(() => {
    const { __sigma: sigma } = window as unknown as {
      __sigma: {
        getGraph(): { getNodeAttributes(id: string): { x: number; y: number } };
        graphToViewport(p: { x: number; y: number }): { x: number; y: number };
        getContainer(): HTMLElement;
      };
    };
    const p = sigma.graphToViewport(sigma.getGraph().getNodeAttributes('Ben UFO'));
    return sigma.getContainer().getBoundingClientRect().top + p.y;
  });
  expect(nodeY).toBeGreaterThan(ask.y + ask.height);
  expect(nodeY).toBeLessThan(sheet.y);

  await page.getByRole('button', { name: 'Close details' }).tap();
  await expect(islands).toBeVisible();
});

test('touch targets are at least 44px', async ({ page }) => {
  await page.goto('/?node=Ben+UFO');
  await expect(page.getByRole('heading', { name: 'Ben UFO' })).toBeVisible();
  const targets = [
    page.getByRole('button', { name: 'Zoom in' }),
    page.getByRole('button', { name: 'Close details' }),
  ];
  for (const target of targets) {
    const box = await target.boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(44);
    expect(box?.height).toBeGreaterThanOrEqual(44);
  }
});
