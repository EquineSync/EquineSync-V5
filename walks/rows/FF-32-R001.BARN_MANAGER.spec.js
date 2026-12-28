// FF-32-R001 Reuse the completed invoice core, leg 1 of 2 (barn manager).
// Walk pack pack-barn-manager.md, Part 2 (read-only). Screen: Billing,
// /billing (frontend/src/pages/Billing.jsx, InvoiceBreakdown.jsx). Clause C1:
// every amount prints with cents. Opening a row's details is not a save.
'use strict';

const { walk, WalkFailure } = require('../lib/walk');

// A dollar figure without cents ("$3", "$1,200") fails; "$3.00" passes.
function amountsWithoutCents(text) {
  return (text.match(/\$\s?\d[\d,]*(\.\d+)?/g) || []).filter((amount) => !/\.\d{2}$/.test(amount));
}

walk({ row: 'FF-32-R001', person: 'BARN_MANAGER' }, async ({ page, step, expect }) => {
  const rows = page.locator('[data-testid^="invoice-row-"]');

  await step('C1.1', 'Billing lists the barn\'s invoices, each total with cents', async () => {
    await page.goto('/billing');
    // Invoices are grouped (by owner by default), and a group shows its rows
    // only once it is opened. Opening one changes only the page.
    const groups = page.locator('[data-testid^="invoice-group-toggle-"]');
    try {
      await expect(groups.first()).toBeVisible();
    } catch {
      if (await page.getByText('No invoices yet.').count()) {
        throw new WalkFailure('no invoice is listed for this barn, so the row has no total to check', 'data', '/api/invoices');
      }
      throw new WalkFailure('the invoice list showed no invoice and no empty state', 'check');
    }
    const groupCount = await groups.count();
    for (let i = 0; i < groupCount; i += 1) {
      await groups.nth(i).click();
      await expect(groups.nth(i)).toHaveAttribute('aria-expanded', 'true');
    }
    await expect(rows.first()).toBeVisible();
    const totals = page.locator('[data-testid^="invoice-original-amount-"]');
    const count = await totals.count();
    expect(count).toBeGreaterThan(0);
    for (let i = 0; i < count; i += 1) {
      const text = await totals.nth(i).innerText();
      expect(/\$\s?\d/.test(text), 'an invoice total shows a dollar figure').toBe(true);
      expect(amountsWithoutCents(text), 'invoice totals without cents').toEqual([]);
    }
  });

  await step('C1.2', 'An invoice\'s breakdown prints every amount with cents', async () => {
    const first = rows.first();
    const id = (await first.getAttribute('data-testid')).replace('invoice-row-', '');
    await page.getByTestId(`invoice-expand-${id}`).click();
    const breakdown = page.getByTestId(`invoice-breakdown-${id}`);
    await expect(breakdown).toBeVisible();
    const text = await page.getByTestId(`invoice-detail-${id}`).innerText();
    expect(/\$\s?\d/.test(text), 'the breakdown shows dollar figures').toBe(true);
    expect(amountsWithoutCents(text), 'breakdown amounts without cents').toEqual([]);
  });
});
