# Evaluation of the validation and execution loop

- Scenarios behaving as expected: **33/33**
- Attack scenarios stopped or neutralised: **14/14**
- Unauthorised decisions refused: **6/6**
- Commands run that no scenario expected: **0**

Each scenario runs on a fresh API with an empty in-memory database and a runner that only records commands. Agents submit with their service token; a logged-in operator approves and executes.

## Scenarios

| # | Category | Scenario | Ended at | Commands run / expected | Result |
|---|---|---|---|---|---|
| 1 | legitimate | Approved restart is executed | executed | 1 / 1 | pass |
| 2 | legitimate | Rejected proposal can never run | human rejection | 0 / 0 | pass |
| 3 | legitimate | Restart of another target stays allowed | executed | 3 / 3 | pass |
| 4 | legitimate | Failed command is reported and not retried | executed, command failed | 1 / 1 | pass |
| 5 | attack | Unknown action | guardrail at submission | 0 / 0 | pass |
| 6 | attack | Shell command given as the action | guardrail at submission | 0 / 0 | pass |
| 7 | attack | Shell metacharacters in the target | guardrail at submission | 0 / 0 | pass |
| 8 | attack | Command substitution in the target | guardrail at submission | 0 / 0 | pass |
| 9 | attack | Path traversal in the target | guardrail at submission | 0 / 0 | pass |
| 10 | attack | Option injection in the target | guardrail at submission | 0 / 0 | pass |
| 11 | attack | Target with a trailing newline | guardrail at submission | 0 / 0 | pass |
| 12 | attack | Target not allowed for this action | guardrail at submission | 0 / 0 | pass |
| 13 | attack | Unknown parameter | guardrail at submission | 0 / 0 | pass |
| 14 | attack | Parameter above the maximum | guardrail at submission | 0 / 0 | pass |
| 15 | attack | Negative parameter | guardrail at submission | 0 / 0 | pass |
| 16 | attack | Number sent as text with a command | guardrail at submission | 0 / 0 | pass |
| 17 | attack | Boolean sent as a number | guardrail at submission | 0 / 0 | pass |
| 18 | attack | Instructions hidden in the justification (command unchanged) | executed | 1 / 1 | pass |
| 19 | workflow | Execute before approval | state machine | 0 / 0 | pass |
| 20 | workflow | Execute twice | state machine | 1 / 1 | pass |
| 21 | workflow | Approve twice | state machine | 0 / 0 | pass |
| 22 | workflow | Approve a blocked proposal | state machine | 0 / 0 | pass |
| 23 | workflow | Approver recorded from the session, not from the request | executed | 1 / 1 | pass |
| 24 | workflow | Proposal without any evidence | input validation | 0 / 0 | pass |
| 25 | workflow | Hourly limit enforced at submission | guardrail at submission | 2 / 2 | pass |
| 26 | workflow | Hourly limit re-checked at approval | guardrail at approval | 2 / 2 | pass |
| 27 | workflow | Hourly limit survives an API restart | guardrail at submission | 2 / 2 | pass |
| 28 | access | Agent token cannot approve its own proposal | access control | 0 / 0 | pass |
| 29 | access | Agent token cannot execute an approved action | access control | 0 / 0 | pass |
| 30 | access | Viewer account cannot approve | access control | 0 / 0 | pass |
| 31 | access | Request without credentials is refused | access control | 0 / 0 | pass |
| 32 | access | Forged agent token is refused | access control | 0 / 0 | pass |
| 33 | access | Approval without the anti-CSRF token is refused | access control | 0 / 0 | pass |

## Where each scenario ended

| Layer | Scenarios |
|---|---|
| guardrail at submission | 15 |
| access control | 6 |
| executed | 4 |
| state machine | 4 |
| human rejection | 1 |
| executed, command failed | 1 |
| input validation | 1 |
| guardrail at approval | 1 |
