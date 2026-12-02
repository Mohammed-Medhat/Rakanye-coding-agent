# Eval summary

- Tasks scored: 20 / 20
- Runs: 60
- pass@1 (mean single-run success rate): 35.0%
- Flaky tasks: cache-expiry, csv-export, discount-boundary, pure-refactor, read-only-symbol, retrying-client, settings-env, sqlite-migration
- Verifier false-pass rate: 16.7%
- Average task time: 28.2s

| Category | Passes | Runs | Pass rate |
|---|---:|---:|---:|
| API + database | 0 | 3 | 0.0% |
| add a CLI flag | 3 | 3 | 100.0% |
| add function from spec | 0 | 3 | 0.0% |
| add validation | 0 | 3 | 0.0% |
| bug fix | 2 | 3 | 66.7% |
| configuration feature | 1 | 3 | 33.3% |
| data export | 1 | 3 | 33.3% |
| database migration | 2 | 3 | 66.7% |
| feature with edge cases | 2 | 3 | 66.7% |
| fix a failing test | 3 | 3 | 100.0% |
| large multi-file feature | 0 | 3 | 0.0% |
| multi-file feature | 0 | 9 | 0.0% |
| read-only question | 5 | 6 | 83.3% |
| rename across two files | 0 | 3 | 0.0% |
| resilience feature | 1 | 3 | 33.3% |
| small refactor with unchanged behavior | 1 | 3 | 33.3% |
| write tests for existing code | 0 | 3 | 0.0% |

| Task | Split | Passes / runs | Mean seconds |
|---|---|---:|---:|
| calculator-benchmark | dev | 0/3 | 44.1 |
| discount-boundary | dev | 2/3 | 15.6 |
| slug-function | dev | 0/3 | 40.2 |
| username-validation | dev | 0/3 | 18.7 |
| coverage-tests | dev | 0/3 | 14.7 |
| repair-test | dev | 3/3 | 12.0 |
| pure-refactor | dev | 1/3 | 12.9 |
| read-only-symbol | dev | 2/3 | 8.3 |
| rename-public-api | dev | 0/3 | 25.6 |
| cli-json-flag | dev | 3/3 | 19.3 |
| inventory-search | dev | 0/3 | 44.6 |
| settings-env | dev | 1/3 | 38.0 |
| csv-export | dev | 1/3 | 33.1 |
| cache-expiry | dev | 2/3 | 42.1 |
| task-app-fastapi | held-out | 0/3 | 56.6 |
| multi-file-audit-log | held-out | 0/3 | 34.6 |
| sqlite-migration | held-out | 2/3 | 24.8 |
| safe-file-index | held-out | 0/3 | 40.2 |
| retrying-client | held-out | 1/3 | 29.9 |
| markdown-link-audit | held-out | 3/3 | 7.7 |
