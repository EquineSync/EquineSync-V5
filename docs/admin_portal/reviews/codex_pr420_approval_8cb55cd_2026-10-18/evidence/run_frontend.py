import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

root = Path('/tmp/equinesync-pr420-8cb55cd')
out = root / 'evidence'
paths = ['src/hooks/useRegisteredEditor.test.jsx', 'src/hooks/useRegisteredEditor.audit.test.jsx', 'src/hooks/useFinanceEditor.test.jsx', 'src/pages/admin/AdminLayout.auditDegraded.test.jsx', 'src/components/InvoiceFinancialEvidence.test.jsx', 'src/components/FinancialImportObservations.test.jsx', 'src/components/InvoiceDocumentActions.test.jsx', 'src/context/InputRecoveryContext.test.jsx', 'src/pages/Billing.noticeRecovery.test.jsx', 'src/components/TrainerFinancialOperations.drafts.test.jsx', 'src/pages/AiAutomation.paymentBoundary.test.jsx', 'src/components/AiInvoiceDraftPanel.test.jsx']
cmd = ['/usr/local/bin/node', '/Users/rianray/EquineSync-V5/frontend/node_modules/@craco/craco/dist/bin/craco.js', 'test', '--watchAll=false', '--ci', '--runInBand', '--no-cache', '--runTestsByPath', *paths, '--json', '--outputFile', str(out / 'frontend_focused.json')]
env = {k: os.environ[k] for k in ('HOME','PATH','TMPDIR','LANG') if k in os.environ}
env.update(CI='true', REACT_APP_BACKEND_URL='http://127.0.0.1:1')
meta = {'head': '8cb55cd4e5708449669a081ec59c133d6befb643', 'source': str(root/'source'), 'command': cmd, 'started_utc': datetime.now(timezone.utc).isoformat()}
r = subprocess.run(cmd, cwd=root/'source/frontend', env=env, capture_output=True, text=True, timeout=180)
(out/'frontend_focused.log').write_text(r.stdout+r.stderr)
meta.update(exit_code=r.returncode, finished_utc=datetime.now(timezone.utc).isoformat())
(out/'frontend_metadata.json').write_text(json.dumps(meta, indent=2)+'\n')
print('\n'.join((r.stdout+r.stderr).splitlines()[-15:]))
raise SystemExit(r.returncode)
