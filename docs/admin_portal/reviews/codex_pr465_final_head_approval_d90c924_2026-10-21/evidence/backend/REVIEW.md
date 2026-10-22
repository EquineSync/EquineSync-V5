# Backend current-main integration review at d90c924

No blocking integration issue found in this narrow review. The only backend delta from approved c81f918 is main's horse-transfer export-preview implementation and its new regression file. Both are inherited unchanged from fe478c8. P01-D session enforcement, MFA claim/restore, auth routes, access-token epochs, reset implementation and platform permission gate blobs remain identical to c81f918.

The route reuses the actual authentication dependency, which is wired from core.auth.get_current_user by server.py:42,773-779. The refreshed call's keyword arguments match its signature. That dependency still checks current account suspension, access-token epoch, verification and active membership before supplying the actor; it also attaches P01-D's verdict for platform accounts. The preview authority check itself uses present source-barn ownership or the barn-management role, not platform_role. Thus this change neither adds a privileged bypass nor adds a new platform action to the step-up inventory. A platform role alone is denied by the supplied regression. Ordinary source-owner/manager access remains product access, consistent with P01-D's customer-access boundary.

At horse_transfers.py:366-377, authentication is refreshed and actor authority, transfer and horse are re-read before the captured projection is returned. Auth failures propagate and changed snapshots are discarded. This is a bounded recheck, as the source documents, not an atomic disclosure lock. No session issuance, refresh, epoch or step-up write is introduced here.

## Measured validation

The current-head `tests/test_horse_transfer_preview_authority.py` passed **57/57** using the supplied isolated launcher and existing Python dependencies. Shared conftest/application lifespan were excluded. The launcher reported zero socket or child-process attempts. These tests execute the actual preview handler and owner-safe summary with controlled collections; the authentication dependency is a synthetic seam returning fresh actors or refusing them. Their assertions do not independently prove real JWT/Mongo/lifespan behavior or durable audit persistence. Source wiring/signature and unchanged auth/epoch implementation were inspected separately.

The cases cover present authority and privacy projection, former actors/wrong context/platform-only denial, ineligible transfer/horse states, authority changes during projection, authentication refusal, source/read-back failure and no writes. The builder's full 86-test combined claim is not repeated as reviewer execution; only the measured 57 cases are claimed here.

Reproduce:
```sh
/Users/rianray/EquineSync-V5/.venv/bin/python run_isolated_pytest.py /private/tmp/equinesync-pr465-d90c924/source tests/test_horse_transfer_preview_authority.py
```

No source file was modified, no GitHub action performed, no live database/provider/staging/production call made. The disposable checkout remains tracked-clean. `identity.json` records the blob comparisons and scope.
