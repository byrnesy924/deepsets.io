import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { PALETTES, type ThemeName } from '../src/graph/style';
import { samplePayload } from '../src/testing/sampleGraph';

// Stub the graph file with the small fixture so tests don't depend on the real export.
async function stubGraph(page: Page, status = 200) {
  await page.route('**/data/graph.v1.json', (route) =>
    status === 200
      ? route.fulfill({ json: samplePayload() })
      : route.fulfill({ status, body: 'boom' }),
  );
}

const search = (page: Page) => page.getByRole('combobox', { name: 'Search artists' });
const panelHeading = (page: Page) =>
  page.getByRole('complementary').getByRole('heading', { level: 2 });

test.beforeEach(async ({ page }) => {
  await stubGraph(page);
});

test('keyboard only: search, select, follow a neighbour, close', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByText('4 artists · 4 connections')).toBeVisible();
  // The header counts appear before the lazy graph chunk; wait for the search box itself.
  await expect(search(page)).toBeVisible();

  // Header first (Source link, coffee link, theme toggle), then the search box.
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Source' })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: /Buy me a coffee/ })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', { name: /^Switch to (light|dark) theme$/ })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(search(page)).toBeFocused();
  await page.keyboard.type('joy');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');

  await expect(panelHeading(page)).toHaveText('Joy Orbison');
  await expect(panelHeading(page)).toBeFocused();
  await expect(page).toHaveURL(/\?node=Joy\+Orbison$/);
  await expect(page.getByText('Selected Joy Orbison, 2 connected artists.')).toBeAttached();

  // Neighbour lists are grouped by relation; follow one with the keyboard.
  const remixed = page.getByRole('region', { name: /^Remixed \(/ });
  await remixed.getByRole('button', { name: 'Skream', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(panelHeading(page)).toHaveText('Skream');

  await page.keyboard.press('Escape');
  await expect(page.getByRole('complementary')).toHaveCount(0);
  await expect(search(page)).toBeFocused();
  await expect(page).toHaveURL(/\/$/);
});

test('deep link opens the details panel; unknown ids are dropped', async ({ page }) => {
  await page.goto('/?node=Bj%C3%B6rk');
  await expect(panelHeading(page)).toHaveText('Björk');
  await expect(page.getByText('Back to back with')).toBeVisible();

  await page.goto('/?node=Nobody');
  await expect(page.getByText('4 artists · 4 connections')).toBeVisible();
  await expect(page.getByRole('complementary')).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
});

test('search ignores accents and says when nothing matches', async ({ page }) => {
  await page.goto('/');
  await search(page).fill('bjork');
  await expect(page.getByRole('option')).toHaveText(['Björk']);
  await search(page).fill('zzz');
  await expect(page.getByText('No artists match “zzz”')).toBeVisible();
});

test('no axe violations, with and without the panel', async ({ page }) => {
  await page.goto('/');
  await expect(search(page)).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  await page.goto('/?node=Ben%20UFO');
  await expect(panelHeading(page)).toHaveText('Ben UFO');
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

/** The DOM tokens in effect, to compare with the canvas palette. */
async function domTokens(page: Page) {
  return page.evaluate(() => {
    const style = getComputedStyle(document.documentElement);
    const token = (name: string) => style.getPropertyValue(`--color-${name}`).trim();
    return { bg: token('bg'), fg: token('fg'), muted: token('muted'), surface: token('surface') };
  });
}

const expectedTokens = (theme: ThemeName) => ({
  bg: PALETTES[theme].background,
  fg: PALETTES[theme].label,
  muted: PALETTES[theme].muted,
  surface: PALETTES[theme].hoverSurface,
});

test('theme is dark by default (even on a light system), toggles to light, persists, and matches the canvas palette', async ({
  page,
}) => {
  // A light system preference must not change the default.
  await page.emulateMedia({ colorScheme: 'light' });
  await page.goto('/');
  await expect(search(page)).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  expect(await domTokens(page)).toEqual(expectedTokens('dark'));

  await page.getByRole('button', { name: 'Switch to light theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  expect(await domTokens(page)).toEqual(expectedTokens('light'));

  await page.reload();
  await expect(page.getByRole('button', { name: 'Switch to dark theme' })).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('light theme has no axe violations, with the panel and legend open', async ({ page }) => {
  await page.goto('/?node=Ben%20UFO');
  await page.getByRole('button', { name: 'Switch to light theme' }).click();
  await expect(panelHeading(page)).toHaveText('Ben UFO');
  await page.getByText('Legend').click();
  await expect(page.getByText('Other communities')).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('zoom buttons and shortcuts move the camera; fit resets it', async ({ page }) => {
  await page.goto('/');
  await expect(search(page)).toBeVisible();
  await page.emulateMedia({ reducedMotion: 'reduce' }); // instant camera moves
  const ratio = () =>
    page.evaluate(
      () =>
        (window as unknown as { __sigma: { getCamera(): { ratio: number } } }).__sigma.getCamera()
          .ratio,
    );
  const start = await ratio();
  await page.getByRole('button', { name: 'Zoom in' }).click();
  await expect.poll(ratio).toBeLessThan(start);
  await page.keyboard.press('-');
  await page.keyboard.press('-');
  await expect.poll(ratio).toBeGreaterThan(start);
  await page.getByRole('button', { name: 'Show the whole map' }).click();
  await expect.poll(ratio).toBeCloseTo(start, 5);
});

test('the selection is centred beside the details panel, not under it', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto('/?node=Skream');
  await expect(panelHeading(page)).toHaveText('Skream');
  const panel = await page.getByRole('complementary').boundingBox();
  const node = await page.evaluate(() => {
    type Renderer = {
      getGraph(): { getNodeAttributes(id: string): { x: number; y: number } };
      graphToViewport(p: { x: number; y: number }): { x: number; y: number };
    };
    const sigma = (window as unknown as { __sigma: Renderer }).__sigma;
    return sigma.graphToViewport(sigma.getGraph().getNodeAttributes('Skream'));
  });
  if (panel === null) throw new Error('details panel has no box');
  // Centre of the free area: half of (panel.left - 12px gap), within a few pixels.
  expect(Math.abs(node.x - (panel.x - 12) / 2)).toBeLessThan(8);
});

test('island list: pick an island, then Escape shows every island again', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Islands' }).click();
  const list = page.getByRole('list', { name: /^Islands/ });
  await expect(list.getByRole('button')).toHaveCount(2);
  await list.getByRole('button', { name: /^Skream · Björk/ }).click();
  await expect(list.getByRole('button', { name: /^Skream · Björk/ })).toHaveAttribute(
    'aria-pressed',
    'true',
  );
  await expect(page.getByText('Showing the island of Skream · Björk, 2 artists.')).toBeAttached();
  await page.keyboard.press('Escape');
  await expect(list.getByRole('button', { name: /^Skream · Björk/ })).toHaveAttribute(
    'aria-pressed',
    'false',
  );
});

test('filters: link types and repeats narrow the artists shown; Reset restores', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Filters' }).click();
  await expect(page.getByText('Showing every artist')).toBeVisible();
  await page.getByRole('checkbox', { name: /^Played/ }).uncheck();
  await page.getByRole('checkbox', { name: /^Remixed/ }).uncheck();
  await page.getByRole('checkbox', { name: /^Collaborated/ }).uncheck();
  await expect(page.getByText('Showing 2 of 4 artists')).toBeVisible();
  await page.getByRole('button', { name: 'Reset' }).click();
  await page.getByRole('slider', { name: 'Linked at least' }).fill('2');
  await expect(page.getByText('Showing 2 of 4 artists')).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('path between two artists, then follow a step', async ({ page }) => {
  await page.goto('/?node=Ben%20UFO');
  await expect(panelHeading(page)).toHaveText('Ben UFO');
  const picker = page.getByRole('combobox', { name: 'Find a path from Ben UFO to another artist' });
  await picker.fill('bjork');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');

  const pathRegion = page.getByRole('region', { name: 'Path' });
  await expect(pathRegion.getByRole('heading')).toHaveText('Path to Björk (3 links)');
  await expect(pathRegion.locator('ol').getByRole('listitem')).toHaveText([
    'Ben UFO',
    'played Joy Orbison',
    'remixed Skream',
    'played back to back with Björk',
  ]);
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

  // Following a step selects that artist and starts without a path.
  await pathRegion.getByRole('button', { name: 'Skream', exact: true }).click();
  await expect(panelHeading(page)).toHaveText('Skream');
  await expect(page.getByRole('region', { name: 'Path' })).toHaveCount(0);
});

test('a failed graph request shows the error with Retry', async ({ page }) => {
  await page.unrouteAll();
  await stubGraph(page, 500);
  await page.goto('/');
  await expect(page.getByRole('alert')).toContainText('HTTP 500');
  await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible();
});
