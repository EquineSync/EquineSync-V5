// FF-01-R003 Operating center source cards (barn manager). Walk pack
// pack-barn-manager.md, Part 2 (read-only). Screen: Home, /dashboard, which
// lands a barn manager on /dashboard/manager (frontend/src/pages/Dashboard.jsx,
// components/dashboard/TodayForYou.jsx, components/FacilityReadinessPanel.jsx).
// C5 has nothing on a screen to check, so it is not walked.
//
// Each card can also show a failed read ("Unavailable", or a "Checked" time
// with an alert), so every check here first waits for the card's answer and
// then refuses the failed form: a read that failed is never a pass. C2 reads
// the tasks assigned to this account, so it needs one open task assigned to
// the script account; with none it fails and says so.
'use strict';

const { walk, WalkFailure } = require('../lib/walk');

const STATES = /^(Configured|Awaiting review|Unavailable|Unknown)$/;
const DUE = /(Overdue · needs action|Due now|In progress|Upcoming|Open|For information)/;

walk({ row: 'FF-01-R003', person: 'BARN_MANAGER' }, async ({ page, step, expect }) => {
  const today = page.getByText('Today · Feed, Medications, Lessons, Stall Rest');
  const forYou = page.getByTestId('today-for-you');
  const readiness = page.getByTestId('facility-readiness-panel');

  await step('C1', 'Home shows Today, then what is assigned and messages, above Facility Readiness', async () => {
    await page.goto('/dashboard');
    await expect(page).toHaveURL(/\/dashboard\/manager$/);
    await expect(today).toBeVisible();
    await expect(forYou).toBeVisible();
    await expect(page.getByTestId('assigned-to-you-card')).toBeVisible();
    await expect(page.getByTestId('messages-for-you-count')).toHaveText(/Messages to you not yet acknowledged:\s*\d+\s*$/);
    await readiness.scrollIntoViewIfNeeded();
    await expect(readiness).toBeVisible();
    const y = async (locator) => (await locator.boundingBox()).y;
    expect(await y(today), 'Today is above the cards for you').toBeLessThan(await y(forYou));
    expect(await y(forYou), 'the cards for you are above Facility Readiness').toBeLessThan(await y(readiness));
  });

  await step('C2', 'Each task assigned to the manager carries a due-state pill', async () => {
    const card = page.getByTestId('assigned-to-you-card');
    await expect(page.getByTestId('assigned-as-of')).toContainText('Checked');
    await expect(card.getByRole('alert'), 'the assigned tasks were read').toHaveCount(0);
    const tasks = page.locator('[data-testid^="assigned-task-"]');
    const count = await tasks.count();
    if (count === 0) {
      throw new WalkFailure('no open task is assigned to this account, so there is no due-state pill to check', 'data');
    }
    for (let i = 0; i < count; i += 1) await expect(tasks.nth(i)).toContainText(DUE);
  });

  await step('C3', 'Billing, Documents and Permissions each say a state and where it came from, as of when', async () => {
    for (const area of ['billing', 'documents', 'permissions']) {
      const card = page.getByTestId(`readiness-${area}`);
      await expect(card).toBeVisible();
      await expect(card.getByText(STATES).first()).toBeVisible();
      await expect(page.getByTestId(`readiness-${area}-as-of`)).toContainText(/^From .+ as of/);
    }
    await expect(page.getByTestId('facility-readiness-panel-failed'), 'the readiness sources were read').toHaveCount(0);
    await expect(page.getByTestId('readiness-permissions').getByText('Unavailable', { exact: true }).first()).toBeVisible();
  });

  await step('C4', 'The setup pill says setup steps, never a ready claim', async () => {
    await expect(readiness.getByText(/^(Setup steps finished|Setup in progress)$/).first()).toBeVisible();
    await expect(readiness).not.toContainText(/\bReady\b/);
  });
});
