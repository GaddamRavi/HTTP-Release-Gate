# Maintainer automation

On main, open **Actions → Maintainer digest → Run workflow** or inspect the daily run around 01:57 IST. Scheduled starts can be delayed. Read the job summary and warnings. This report is public. It uses the repository token, checks out no code and publishes no comment text.

* Inspect open PRs for conflicts, draft status and review decisions. UNKNOWN needs another check. Continue to inspect required CI, reviews and the current diff before merging.
* The last ordinary comment from someone other than the owner or Actions bot is a possible reply. Read the full conversation including inline reviews. Seven days without an update is a reminder for the maintainer to check in.
* A standalone `/assign` as the latest comment on an unassigned issue flags a volunteer. Read earlier claims, withdrawals and linked work before assigning. Natural language and older requests still need the regular review. No automatic assignment or reassignment.
* Below ten unassigned issues the report emits a warning. Only the existing maintenance task evaluates the batch rule after assignments.
* External results cover public PRs updated in a rolling 72-hour window, including up to 50 recent approval reviews per PR. Results may repeat or be incomplete due to search indexing, token scope or search limits. Keep independent verification and notification history.
* Read queries retry twice on API errors. A failed job can be run again manually. No writes are retried. The separate 03:15 IST fallback still handles missed maintenance runs.

**Welcome first issue** posts one fixed greeting only for an unaffiliated human's first issue when it is still open, unlocked and unanswered. It skips reruns and prior issue or PR authors when returned by the issues API. It has issue write permission only. Disable either workflow independently from Actions.

## Handoff

Keep the existing scheduler until a real digest has been compared with GitHub and a qualifying welcome has been observed. Never give a coding assistant a repository token. Optional Copilot Free work includes drafting synthetic test fixtures, examples and spelling corrections. Review the diff and run the checks in CONTRIBUTING.md before accepting suggestions. Keep security, publishing, approvals and merges under maintainer control.
