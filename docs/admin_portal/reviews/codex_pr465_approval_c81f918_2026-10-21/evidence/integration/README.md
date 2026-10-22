# Current-main integration preview, not the published PR head

Reviewed PR head: c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79.
During review main advanced from 894b2b5d9ddf96868b79d2b60a7b58eabcef3e07 to 4a70f76f3213896b46edbf83c5fc5de0ed095c62 (#476).

`git merge-tree --write-tree c81f918 4a70f76` produced conflict-free tree **31de09553d83301a7e7ca4eea0bbe329deb09887**. No branch or source checkout was moved. Its frontend subtree was exported to `integration_preview/` for a local serial Jest run. Main's five changed frontend paths have no path overlap with the PR change set; the combined tree adds only those five paths relative to the reviewed head. No backend or records file changes in this preview.

Seven suites / 144 tests passed: AppShell.aiEntry, AppShell.setupEntry, Dashboard.careReadState, MfaCard, AdminLogin, AdminLayout.privilegedSession, AdminReauth.integration. The supplied Jest config uses pre-existing node_modules read-only and synthetic API responses. The preload refuses socket connects, datagram sends and global fetch. No package installation, live backend/browser, provider or environment changes were made.

This is additional local evidence for the expected integration tree, not CI or technical approval of a yet-unpublished replacement commit. Return the updated head, its base/tree identity and fresh checks for a narrow final-head review; no full restart is requested if the resulting tree matches this preview. Any additional records or code delta must be identified separately.

Harness history is retained: the initial config omitted the project's @/ alias (three suites could not load); after adding the alias one suite could not load CSS. The final config maps both, and all seven suites pass. Those are reviewer harness setup failures, not source regressions. The failed-load runs are separate files, not included in the passing count.

Reproduce using NODE_ENV=test CI=true, the pre-existing Jest binary, --require network_fence.cjs, --config jest.config.cjs, --runInBand --runTestsByPath, and the seven paths printed in jest.log. Generate the frontend source with `git archive 31de09553d83301a7e7ca4eea0bbe329deb09887 frontend`. No whole frontend suite or production build is claimed here.
