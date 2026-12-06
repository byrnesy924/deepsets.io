// Chat against the recorded mock streams (the dev server runs without VITE_CHAT_URL), so these
// exercise the real stream reader, state machine and rendering, never a model.
import AxeBuilder from '@axe-core/playwright';
import { expect, type Page, test } from '@playwright/test';
import { samplePayload } from '../src/testing/sampleGraph';

test.beforeEach(async ({ page }) => {
  await page.route('**/data/graph.v1.json', (route) => route.fulfill({ json: samplePayload() }));
});

const chatPanel = (page: Page) => page.getByRole('region', { name: /^Ask the Selector/ });
const input = (page: Page) => page.getByRole('textbox', { name: 'Ask the Selector a question' });
const log = (page: Page) => page.getByRole('log', { name: 'Conversation' });
const panelHeading = (page: Page) =>
  page.getByRole('complementary').getByRole('heading', { level: 2 });

async function openChat(page: Page, url = '/') {
  await page.goto(url);
  await page.getByRole('button', { name: 'Ask the Selector' }).click();
  await expect(input(page)).toBeFocused();
}

async function ask(page: Page, question: string) {
  await input(page).fill(question);
  await page.keyboard.press('Enter');
}

test('ask, read a streamed answer, and follow its links to the map', async ({ page }) => {
  await openChat(page);
  await ask(page, 'Who is Ben UFO linked to?');

  // Streams in: the answer, then rating and follow-ups once done.
  await expect(log(page).getByText('played', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Good answer' })).toBeVisible();
  await expect(page.getByRole('list', { name: 'Follow-up questions' })).toBeVisible();
  await expect(input(page)).toHaveValue('');

  // A node: link selects the artist; the chat stays open beside the details panel.
  await log(page).getByRole('button', { name: 'Joy Orbison, select on the map' }).click();
  await expect(panelHeading(page)).toHaveText('Joy Orbison');
  await expect(chatPanel(page)).toBeVisible();

  // A "Show on map" chip does the same for its first artist.
  await page.getByRole('button', { name: 'Show on map: Ben UFO and Joy Orbison' }).click();
  await expect(panelHeading(page)).toHaveText('Ben UFO');

  // Thumbs: pressed state, then thanks.
  await page.getByRole('button', { name: 'Good answer' }).click();
  await expect(page.getByRole('button', { name: 'Good answer' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );

  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('a path link draws the given path; an island link picks the island', async ({ page }) => {
  await openChat(page);
  // A follow-up from the starter list sends that text.
  await page.getByRole('button', { name: 'How is Ben UFO connected to Björk?' }).click();
  await log(page).getByRole('button', { name: 'Show the path, draw this path on the map' }).click();

  await expect(panelHeading(page)).toHaveText('Ben UFO');
  const pathRegion = page.getByRole('region', { name: 'Path' });
  await expect(pathRegion.getByRole('heading')).toHaveText('Path to Björk (3 links)');

  await ask(page, 'Tell me about that island');
  await log(page)
    .getByRole('button', { name: 'Skream island, show this island on the map' })
    .click();
  await expect(page.getByText('Showing the island of Skream · Björk, 2 artists.')).toBeAttached();
});

test('Stop keeps the partial answer; Escape closes the chat but keeps the selection', async ({
  page,
}) => {
  await openChat(page, '/?node=Skream');
  await ask(page, 'Give me a long answer');
  await expect(log(page).getByText(/Here is a long answer/)).toBeVisible();
  await page.getByRole('button', { name: 'Stop' }).click();
  await expect(log(page).getByText('Stopped', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Send' })).toBeVisible();

  await input(page).focus();
  await page.keyboard.press('Escape');
  await expect(chatPanel(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Ask the Selector' })).toBeFocused();
  await expect(panelHeading(page)).toHaveText('Skream');

  // The conversation survives closing the panel.
  await page.getByRole('button', { name: 'Ask the Selector' }).click();
  await expect(log(page).getByText(/Here is a long answer/)).toBeVisible();
});

test('an error mid-answer offers Retry; a rate limit counts down', async ({ page }) => {
  await openChat(page);
  await ask(page, 'This one will fail');
  await expect(log(page).getByText("The model didn't answer.")).toBeVisible();
  await expect(log(page).getByText('is linked to')).toBeVisible(); // partial answer stays
  await expect(log(page).getByRole('button', { name: 'Retry' })).toBeEnabled();

  await ask(page, 'Are you busy?');
  await expect(log(page).getByText(/Too many questions; try again in [1-5] s\./)).toBeVisible();
  await input(page).fill('Another question');
  await expect(page.getByRole('button', { name: 'Send' })).toBeDisabled();

  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test('debug mode lists the tool calls', async ({ page }) => {
  await openChat(page, '/?debug=1');
  await ask(page, 'Who is Ben UFO linked to?');
  await page.getByText('Tools (2)').click();
  await expect(log(page).getByText(/✓ get_neighbours 63 ms · 1 artist, 2 links/)).toBeVisible();
});
