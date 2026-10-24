"""Negative control: keep new fixtures but make acknowledgement impossible."""
import audit_test_support
async def refuse(self, doc):
    raise RuntimeError('Independent review negative control: audit insert refused')
audit_test_support.FakeAuditColl.insert_one = refuse
