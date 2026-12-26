import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

// A graph with an artist sets file (contract part 5, "Artist sets"), both stubbed.
const SETS = {
  schemaVersion: 1,
  sets: [
    {
      id: '1001tracklists:new',
      date: '2021-05-01',
      title: 'Ben UFO @ Boiler Room London 2021-05-01',
      url: 'https://www.1001tracklists.com/tracklist/new/ben-ufo.html',
      event: 'London',
      duration: 3486,
      youtube: 'https://www.youtube.com/watch?v=AAAAAAAAAAA',
    },
    {
      id: '1001tracklists:old',
      date: '2019-03-02',
      title: 'Skream @ Boiler Room Berlin 2019-03-02',
      url: 'https://www.1001tracklists.com/tracklist/old/skream.html',
    },
  ],
  played: { 'Ben UFO': [0], Skream: [1] },
  appearsIn: { 'Ben UFO': [1] },
};

async function stub(page: Page, sets: () => Promise<void> | void = () => {}) {
  await page.route('**/data/graph.v1.json', (route) =>
    route.fulfill({ json: { ...samplePayload(), setsHash: '0123456789abcdef' } }),
  );
  await page.route('**/data/graph.v1.sets.json', async (route) => {
    await sets();
    await route.fulfill({ json: SETS });
  });
}

const panel = (page: Page) => page.getByRole('complementary');

test("an artist's sets come first: played, then appears in, with their links", async ({ page }) => {
  await stub(page);
  await page.goto('/?node=Ben%20UFO');

  const played = panel(page).getByRole('region', { name: /Sets they have played \(1\)/ });
  const appears = panel(page).getByRole('region', { name: /Sets they appear in \(1\)/ });
  await expect(played).toBeVisible();
  await expect(played).toContainText('2021-05-01');
  await expect(played).toContainText('London · 58 min');
  await expect(played.getByRole('link', { name: /^Watch .* on YouTube$/ })).toHaveAttribute(
    'href',
    'https://www.youtube.com/watch?v=AAAAAAAAAAA',
  );
  await expect(played.getByRole('link', { name: /^Tracklist for/ })).toHaveAttribute(
    'href',
    'https://www.1001tracklists.com/tracklist/new/ben-ufo.html',
  );
  // No recording: only the tracklist link.
  await expect(appears.getByRole('link')).toHaveCount(1);

  // Above the artist's connections.
  const regions = panel(page).getByRole('region');
  await expect(regions.first()).toHaveAccessibleName(/Sets they have played/);
  await expect(regions.nth(1)).toHaveAccessibleName(/Sets they appear in/);

  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('an artist with no sets says so; the file is downloaded once', async ({ page }) => {
  let downloads = 0;
  await stub(page, () => {
    downloads += 1;
  });
  await page.goto('/?node=Bj%C3%B6rk');
  await expect(panel(page).getByText('None in the data.')).toHaveCount(2);

  await panel(page).getByRole('button', { name: 'Skream', exact: true }).click();
  await expect(panel(page).getByRole('heading', { level: 2 })).toHaveText('Skream');
  await expect(
    panel(page).getByRole('region', { name: /Sets they have played \(1\)/ }),
  ).toBeVisible();
  expect(downloads).toBe(1); // shared by every artist opened on the page
});

test('a failed download offers Retry', async ({ page }) => {
  let fail = true;
  await page.route('**/data/graph.v1.json', (route) =>
    route.fulfill({ json: { ...samplePayload(), setsHash: '0123456789abcdef' } }),
  );
  await page.route('**/data/graph.v1.sets.json', (route) =>
    fail ? route.fulfill({ status: 500, body: 'boom' }) : route.fulfill({ json: SETS }),
  );
  await page.goto('/?node=Ben%20UFO');
  await expect(panel(page).getByRole('alert')).toContainText("Couldn't load sets.");

  fail = false;
  await panel(page).getByRole('button', { name: 'Retry' }).click();
  await expect(
    panel(page).getByRole('region', { name: /Sets they have played \(1\)/ }),
  ).toBeVisible();
});

test('a graph without a sets file shows no sets section', async ({ page }) => {
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));
  await page.goto('/?node=Ben%20UFO');
  await expect(panel(page).getByRole('heading', { level: 2 })).toHaveText('Ben UFO');
  await expect(panel(page).getByText(/Sets they have played/)).toHaveCount(0);
});
