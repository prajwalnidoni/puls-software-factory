# Software Factory

Give the factory a plain-text software ticket. It proposes a local change with Codex, runs Python acceptance and regression tests, and creates a Git commit if the checks pass. Every processed ticket has a JSON report with its result, evidence, elapsed time and model usage.

## Setup

- Python 3.12 or newer and Git on `PATH`. The factory uses the Python standard library.
- A recent [Codex CLI](https://developers.openai.com/codex/cli) on `PATH` with `codex exec --ignore-user-config`, `--output-schema` and `--json` support. Run `codex login` with your own evaluator access. The recorded runs used Codex CLI `0.174.0-alpha.17` on Windows and Python `3.12.7`.
- Unzip the submission and keep its `.git` directory. Open a terminal in the extracted directory containing `README.md`.

```text
python --version
git log --oneline
codex login status
python -m factory --help
```

## Process a ticket

Save the ticket as a UTF-8 text file. It can be outside the checkout or the single untracked ticket file inside it. Commit or set aside unrelated changes before starting. A title, expected behavior and acceptance checks help, and a ticket-system export in ordinary prose works too. Keep the data synthetic. The ticket and scoped platform snapshot are sent to the Codex service for the proposal step.

```text
python -m factory run /path/to/ticket.txt
python -m factory verify
python -m unittest discover -s factory_tests -v
```

Use `-` as the ticket path to read UTF-8 text from stdin. Use `--model MODEL` to request a model available through your own sign-in. `--attempts`, `--agent-timeout` and `--test-timeout` control the retry and timeout budget. The default is three attempts, including retries for transient provider failures. You can run another ticket after a pass or a blocked result.

When a ticket deliberately replaces previously specified behavior, describe the change and name the affected test module on its own line, such as `Supersedes test file: tests/test_catalog.py`. That line authorizes replacing that specific module. Use a separate line for each replacement. The other committed tests and fixtures stay protected.

Each run prints the outcome and saves its report to `.factory/runs/`. `passed` means a verified patch was committed. `already_satisfied` means existing tests passed and matched the criteria. `blocked` includes a reason and next action and returns exit code `2`. Inspect a result with `git show <commit>` and the JSON report's criterion-to-test mappings.

## Recorded runs

The first ticket started with an empty platform. Each following ticket used the implementation and tests committed by the preceding run.

| Area and ticket | Tested result | Prior tests passed separately | Full suite passed | Attempts | Wall time | Input + output tokens | Evidence |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| [Product data](examples/tickets/01-product-data.txt) | Validates and normalizes a local PIM CSV export before returning a catalog | 0 | 7 | 1 | 57.937 s | 18,831 + 2,449 = 21,280 | [Report](examples/results/01-product-data.json), `ea444cb` |
| [Documents](examples/tickets/02-documents.txt) | Finds the newest published datasheet by locale, with English fallback and a stable path | 7 | 14 | 1 | 62.547 s | 20,767 + 2,651 = 23,418 | [Report](examples/results/02-documents.json), `9ab5d59` |
| [Leads and CRM](examples/tickets/03-leads-crm.txt) | Validates consent, routes quote requests, and handles replays in SQLite | 14 | 20 | 1 | 57.578 s | 22,794 + 2,399 = 25,193 | [Report](examples/results/03-leads-crm.json), `4763944` |
| **Total** | Three sequential runs | | | | **178.062 s** | **69,891** | |

The table distinguishes the preserved regression suite from the full suite at each commit. Reports list the tests that passed, the acceptance criteria they exercise, and any assumptions or open work from the proposal. Attempts include any proposal the verification gate sent back for repair.

**Open integration work**

- The catalog loader accepts decoded CSV. A real PIM sync needs the provider's export and scheduling contract.
- The datasheet resolver uses a caller-supplied manifest. Serving files and wiring an HTTP route need a hosting layer.
- The CRM stand-in stores requests in a local SQLite database. Live delivery needs the CRM schema, routing agreement and a connector.

Input and output tokens come from Codex completion events. Cached input and reasoning are included in the corresponding input and output totals. Wall time includes model calls, test verification and Git promotion. The account used for the demos reports token usage, so tokens are the unit of cost here.

### Replay the demos from the scaffold

Use a separate branch or clone so the three tickets start with an empty application. Replaying a model run can produce a different implementation.

```text
git switch -c replay-demos 993284c
python -m factory run examples/tickets/01-product-data.txt
python -m factory run examples/tickets/02-documents.txt
python -m factory run examples/tickets/03-leads-crm.txt
python -m factory verify
```

Return to the submitted snapshot with `git switch main`.

## Reviewer-style validation

Three additional tickets exercised a clean ZIP extracted into a Windows path containing spaces. Separate assertions checked the generated search and reservation behavior.

| Scenario | Observed result |
| --- | --- |
| Missing datasheet attachment | Returned an actionable blocked result. The checkout stayed clean and ready for another ticket. |
| Local product search immediately after the blocker | Passed 26 tests, including the existing suite. The input ticket file stayed outside the commit. |
| Inventory reservation from an empty platform | Passed 6 tests. Independent checks also covered insufficient stock, invalid quantities and unchanged inputs. |

The [reviewer validation](examples/reviewer-validation.json) records the ticket text, measured usage and outcomes for these checks. The recorded demo totals above cover the three sequential tickets.

### Regression safeguard validation

A controlled draft tried to replace a committed catalog test, and the factory rejected it. The separate regression suite also exercised a broken catalog against all 20 committed tests and rejected the change. The successful search ticket then passed those same 20 preserved tests in a separate process and 26 tests in the full suite.

## How it works

```text
Plain-text ticket + tracked app/tests at HEAD
  → read-only Codex CLI → structured proposal
  → check result shape and allowed file paths
  → run committed tests alone against the proposed implementation
  → run the full proposed unittest suite in a separate process
     → failing checks: feed the diagnostic back into a bounded retry
     → passing checks: apply the verified patch and commit
  → save report with actual test names, base/result commits, timing and tokens
```

- **Portable runtime.** Python and `unittest` let a reviewer run the delivered code offline without installing packages. Git gives each accepted result an inspectable checkpoint. Codex handles the variable part of the workflow, using a [structured non-interactive run](https://developers.openai.com/codex/noninteractive).
- **Small, general platform contract.** The initial app is empty. The agent gets the current tracked `platform_app/` and `tests/` snapshot, so a new domain can start from scratch and later tickets can extend existing work. There is no routing by demo ticket name. Changes may include Python, browser assets and simple fixtures under those directories.
- **Local implementations.** The examples use a CSV product export, an in-memory document manifest, and a SQLite quote queue. The same approach applies to other system boundaries such as payment or identity. A ticket requiring real integration gets a local version when demonstrable, with missing inputs or interfaces recorded as open work. Product or platform decisions made for each run appear in its report.
- **Verification.** The factory preserves committed test files and fixtures and runs that snapshot by itself against the proposed platform code. It then runs the full proposed suite and checks that the preserved test IDs also ran there. A proposal maps each acceptance criterion to one or more passing test IDs and must include at least one in a new or explicitly superseded test module. The report records the two suites separately when there are prior tests. Test skips and empty suites fail the gate.
- **Execution boundary.** The model is given a synthetic ticket and the scoped tracked platform files. Its structured file proposal is applied in a temporary directory; the model cannot choose the verification command. The test process receives a reduced environment, and a Python audit hook rejects common network and process APIs and limits common file writes to the draft. The audit hook guards against accidental side effects. Use a disposable OS-level sandbox or container for untrusted generated code.
- **Scope limits.** This is a local Python prototype factory. The verifier covers Python tests, including tests for generated assets where applicable. It does not run a browser or deploy a service. The snapshot is limited to 150,000 UTF-8 bytes, individual files to 30,000 bytes, and a proposal to 30 changes. Split requests that exceed this scope.

## Repository layout

| Path | Purpose |
| --- | --- |
| `factory/` | CLI, model adapter, proposal validation, Git promotion and verifier |
| `platform_app/` | Local capabilities implemented by successful tickets |
| `tests/` | Executable acceptance and regression checks for those capabilities |
| `factory_tests/` | Offline checks for the proposal gate, retry, isolation guards and Git promotion |
| `examples/tickets/` | Original plain-text tickets |
| `examples/results/` | Submitted run reports with acceptance checks and token usage |

Local reports omit the Codex conversation and stdout stream. Commit only the reports you intend to share.
