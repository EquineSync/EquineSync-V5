import os,subprocess,sys
from pathlib import Path
root=Path('/private/tmp/equinesync-pr487-10216db/source')
out=root.parent/'evidence/tests'
env=os.environ.copy()
env['PYTHONPATH']=os.pathsep.join(map(str,[out,root/'backend/tests',root/'backend',root]))
env['PYTHONDONTWRITEBYTECODE']='1'
args=['/Users/rianray/EquineSync-V5/.venv/bin/python','-m','pytest','--noconftest','-p','review_plugin','-p','no:cacheprovider','-q','-m','not live','--junitxml='+str(out/'isolated_regression.xml')]+['backend/tests/test_directive23_webhook_resolution.py', 'backend/tests/test_provider_fee_tier_assignment.py', 'backend/tests/test_provider_payouts.py', 'backend/tests/test_recovery_disposition.py', 'backend/tests/test_store_subscriptions_admin.py', 'backend/tests/test_store_subscriptions_lifecycle.py', 'backend/tests/test_provider_kyc_eligibility.py', 'backend/tests/test_input_recovery.py', 'backend/tests/test_admin_portal_dunning.py', 'backend/tests/test_admin_audit_durability_p01e.py', 'backend/tests/test_admin_audit_p01e2.py::test_ae1_the_77_approved_classes_are_implemented_exactly_and_nothing_stays_unresolved', 'backend/tests/test_barn_platform_fee.py', 'backend/tests/test_equinesync_admin_console.py', 'backend/tests/test_assist_query_projection_p01a.py', 'backend/tests/test_apg_p01a_staging_specimens_script.py', 'backend/tests/test_provider_practices.py', 'backend/tests/test_provider_practice_payee.py', 'backend/tests/test_provider_payments.py', 'backend/tests/test_dunning_engine.py', 'backend/tests/test_service_register_and_stead.py', 'backend/tests/test_permission_matrix_records.py', 'backend/tests/test_admin_8_seed_scripts.py']
with (out/'isolated_regression.log').open('w') as log:
 result=subprocess.run(args,cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
print((out/'isolated_regression.log').read_text())
sys.exit(result.returncode)
