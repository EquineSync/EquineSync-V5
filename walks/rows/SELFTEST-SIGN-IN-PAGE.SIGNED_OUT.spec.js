// Not a Build Plan row. A signed-out check that the runner itself works: it
// reaches staging, reads what staging runs, and finds the sign-in form.
'use strict';

const { walk } = require('../lib/walk');

walk({ row: 'SELFTEST-SIGN-IN-PAGE', person: 'SIGNED_OUT' }, async ({ page, step, expect }) => {
  await step('S1', 'The sign-in page opens and shows its form', async () => {
    await page.goto('/login');
    await expect(page.getByTestId('login-form')).toBeVisible();
    await expect(page.getByTestId('login-email')).toBeVisible();
    await expect(page.getByTestId('login-password')).toBeVisible();
    await expect(page.getByTestId('login-submit')).toBeEnabled();
  });
});
