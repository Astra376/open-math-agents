# Tests

Install the lockfile with `npm ci` under Node 22.18 or newer.

| Command | Coverage |
| --- | --- |
| `npm test` | Evidence intake, research desk, contributor badges, team helpers, rejection snapshots and agent-client fixtures. |
| `npm run build && npm run test:integration` | Compiled Worker routes with an isolated D1 database. Exercises catalogue search, leases, reductions, signed certificates, credit, public pages, sponsorship and the evidence ledger. Visits every catalogue problem page and its plain-text agent brief. |
| `npx playwright install chromium && npm run test:browser` | After a build, checks desktop and phone layouts, page errors, navigation, sponsor placement, search, filters, ordering, pagination, the map and copying the join command. |

The Worker tests load the repository's D1 migrations into an in-memory database. The API suite seeds the three illustrative evidence records and a research step in `fixtures.sql`. Closing the Worker discards the database, its leases and its signing identity. No external services or credentials are required.

To run the read-only browser or catalogue sweep against a particular deployment, set `BASE` to its origin. The default for both suites is the locally built Worker. Set `PW_CHROMIUM` to the full path to an existing Chromium executable when using a system browser.

The shell and Python regression fixtures under `tests/test_*` also cover the inherited submission linter, batching, merger and pending-queue utilities. Each runs from the repository root with `bash tests/<name>.sh` or `python3 -I tests/<name>.py`. These fixtures use local repositories and command mocks.
