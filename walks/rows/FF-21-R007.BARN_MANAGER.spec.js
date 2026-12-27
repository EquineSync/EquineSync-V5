// FF-21-R007 Reminders, optional help and escalation. Walk pack
// pack-barn-manager.md, Part 2 (read-only). Screen: Care Notices,
// /care/notices (frontend/src/pages/CareNotices.jsx); notice ids from
// backend/core/care_notice_configuration.py.
'use strict';

const { walk } = require('../lib/walk');

walk({ row: 'FF-21-R007', person: 'BARN_MANAGER' }, async ({ page, step, expect }) => {
  await step('C1', 'Care Notices lists each notice with its status, when, recipients and channels', async () => {
    await page.goto('/care/notices');
    await expect(page.getByTestId('care-notices-page')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Care Notices' })).toBeVisible();
    await expect(page.getByTestId('care-notices-page')).toContainText('Nothing here can be changed.');
    await expect(page.getByTestId('care-notices-rows')).toBeVisible();
    for (const part of ['status', 'trigger', 'recipient', 'channels']) {
      await expect(page.getByTestId(`care-notice-task_due_reminder-${part}`)).toBeVisible();
    }
  });

  await step('C2', 'Each notice says its kind: due reminder, help request or required escalation', async () => {
    await expect(page.getByTestId('care-notice-task_due_reminder-kind')).toContainText('Due reminder');
    await expect(page.getByTestId('care-notice-staff_need_help-kind')).toContainText('Help request');
    await expect(page.getByTestId('care-notice-missed_care-kind')).toContainText('Required escalation');
  });

  await step('C3', 'Need help shows whether it is on or off, and no notice uses SMS', async () => {
    await expect(page.getByTestId('care-notice-staff_need_help-status')).toContainText(/^Status:\s*(On|Off)\./);
    await expect(page.getByTestId('care-notices-sms')).toContainText('Not used by any notice listed here');
  });
});
