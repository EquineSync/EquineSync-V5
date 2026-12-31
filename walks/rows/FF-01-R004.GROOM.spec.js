// FF-01-R004 Search without leaks, staff leg (groom). Walk pack
// pack-staff.md, Part 2 (read-only). Screen: the header search box,
// data-testid global-search (frontend/src/components/AppShell.jsx). The horse
// searched for is read off /horses at run time, so no record name is written
// here. C1b (messages are not searched) is a known gap and C2 (stale answers
// dropped) has no screen; neither is walked.
'use strict';

const { walk, WalkFailure } = require('../lib/walk');

walk({ row: 'FF-01-R004', person: 'GROOM' }, async ({ page, step, expect }) => {
  const box = page.getByTestId('global-search');
  const results = page.getByTestId('global-search-results');
  const horseResult = page.getByTestId('global-search-result-horse');
  let query = '';

  await step('C1.1', 'The search box offers only what a groom may search: no owners or riders', async () => {
    await page.goto('/horses');
    const card = page.locator('[data-testid^="horse-card-"]').first();
    try {
      await expect(card).toBeVisible();
    } catch {
      if (await page.getByText('No horses yet').count()) {
        throw new WalkFailure('no horse is listed for this account, so the row has no horse to check', 'data', '/api/horses');
      }
      throw new WalkFailure('the horse list showed no horse and no empty state', 'check');
    }
    // The name line at the foot of the card (frontend/src/pages/Horses.jsx);
    // the card's first text is its photo initial or its status pill.
    const nameLine = card.locator('.bottom-3 .font-display').first();
    await expect(nameLine).toBeVisible();
    const name = (await nameLine.innerText()).trim();
    query = (name.split(/\s+/).find((word) => /^[A-Za-z]{3,}/.test(word)) || '').slice(0, 6);
    expect(query.length, 'a horse on /horses has a name to search for').toBeGreaterThanOrEqual(3);
    await page.goto('/today');
    await expect(box).toBeVisible();
    const placeholder = (await box.getAttribute('placeholder')) || '';
    expect(placeholder.startsWith('Search pages'), 'the box says it searches pages').toBe(true);
    expect(placeholder, 'a groom is not offered owners').not.toMatch(/owners/i);
    expect(placeholder, 'a groom is not offered riders').not.toMatch(/riders/i);
  });

  await step('C1.2', 'One letter opens nothing; a horse name lists a Horse row in this barn', async () => {
    await box.click();
    await box.fill(query.slice(0, 1));
    await page.waitForTimeout(600);
    await expect(horseResult).toHaveCount(0);
    await box.fill(query);
    await expect(results).toBeVisible();
    await expect(page.getByTestId('global-search-context')).toContainText('Searching in');
    await expect(horseResult.first()).toBeVisible();
    await expect(horseResult.first()).toContainText('Horse');
    await expect(page.getByTestId('global-search-result-owner')).toHaveCount(0);
    await expect(page.getByTestId('global-search-result-rider')).toHaveCount(0);
  });

  await step('C3', 'A search that matches nothing says so', async () => {
    await box.fill('zzzqx');
    await expect(page.getByTestId('global-search-empty')).toContainText('No matches for');
  });

  await step('C5', 'At most eight results, with no totals', async () => {
    await box.fill(query);
    await expect(horseResult.first()).toBeVisible();
    const shown = await results.locator('[role="listbox"] button').count();
    expect(shown).toBeLessThanOrEqual(8);
    await expect(results).not.toContainText(/\b\d+ (results|matches)\b/);
  });

  await step('C4', 'After opening a horse and going back, the query and its results are there again', async () => {
    await horseResult.first().click();
    await expect(page).toHaveURL(/\/horses\/[^/]+$/);
    await page.goBack();
    await expect(box).toHaveValue(query);
    await expect(horseResult.first()).toBeVisible();
  });
});
