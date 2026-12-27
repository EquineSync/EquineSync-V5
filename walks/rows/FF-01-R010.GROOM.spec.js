// FF-01-R010 Error and stale-route behaviour, as a groom. Walk pack
// pack-staff.md, Part 2 (read-only). Screens: the horse page /horses/:id
// (frontend/src/pages/HorseProfile.jsx), UnavailableState.jsx, Forbidden.jsx.
// The failed read is forced by taking the browser offline, which a hand walk
// does through DevTools. The empty list needs a horse with no records, which
// staging is not known to have, and C3 has no screen; neither is walked.
'use strict';

const { walk } = require('../lib/walk');

const OWN_HOME = /\/dashboard\/staff$/;

walk({ row: 'FF-01-R010', person: 'GROOM' }, async ({ page, step, expect }) => {
  await step('C1', 'A horse that cannot be read says so and offers Try again, which then loads it', async () => {
    await page.goto('/horses');
    const card = page.locator('[data-testid^="horse-card-"]').first();
    await expect(card).toBeVisible();
    await page.context().setOffline(true);
    try {
      await card.click();
      await expect(page.getByText('This horse could not be loaded.')).toBeVisible();
      await expect(page.getByTestId('horse-retry')).toBeVisible();
      await expect(page.getByTestId('horse-tab-strip')).toHaveCount(0);
    } finally {
      await page.context().setOffline(false);
    }
    await page.getByTestId('horse-retry').click();
    await expect(page.getByTestId('horse-tab-strip')).toBeVisible();
  });

  await step('C2', 'An unknown horse shows "This horse isn\'t available to you" and no horse details', async () => {
    await page.goto('/horses/not-a-real-horse');
    await expect(page.getByText("This horse isn't available to you")).toBeVisible();
    await expect(page.getByTestId('horse-tab-strip')).toHaveCount(0);
    await expect(page.getByTestId('unavailable-feature-home')).toHaveText('Go to Horses');
    await page.getByTestId('unavailable-feature-home').click();
    await expect(page).toHaveURL(/\/horses$/);
    await page.goBack();
    await page.getByTestId('unavailable-home').click();
    await expect(page).toHaveURL(OWN_HOME);
  });

  await step('C4.1', 'An unknown address lands on the groom\'s own home', async () => {
    await page.goto('/not-a-page');
    await expect(page).toHaveURL(OWN_HOME);
  });

  await step('C4.2', 'Another role\'s home address lands on the groom\'s own landing', async () => {
    await page.goto('/role-home/barn-owner');
    await expect(page).not.toHaveURL(/\/dashboard\/facility/);
    await expect(page).toHaveURL(OWN_HOME);
  });

  await step('C4.3', 'Another role\'s dashboard says it is not available for this role', async () => {
    await page.goto('/dashboard/facility');
    await expect(page.getByTestId('forbidden-page')).toContainText('This page is not available for your role.');
    await page.getByTestId('forbidden-home').click();
    await expect(page).toHaveURL(OWN_HOME);
  });
});
