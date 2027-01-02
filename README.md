# ci-agents

The CI agents shared by the Odoo suites of terrabit-solutions, in one place, so a fix is
made once and reaches every suite.

| Agent | What it does | Workflow |
|---|---|---|
| Argus | AI review of every PR, drafts included: approves a clean head, requests changes on a blocking issue, only comments when important ones are left (its approvals and change requests on older heads are dismissed when a new review starts), and its `argus / review` check fails while blocking or important issues are left (a suite may make it required). A draft with no blocking or important issue goes to Ready by itself (label `wip` keeps it a draft; a `[REPRO]` of Hefaistos stays a draft). With the `codex` input (off by default), a second job, `argus / codex`, runs Codex (OpenAI) next to `argus / review`, informative only: it reads the PR read-only in Codex's own sandbox (`/opt/codex/<version>` on the runner, installed by root), answers with JSON (`argus/codex-schema.json`, `argus/codex-prompt.md`), and `argus/codex_post.py`, with no AI, posts the findings with the `[Codex]` prefix, skipping what Argus already flagged. Needs the `OPENAI_API_KEY` secret; skips `[DOC]` / `[I18N]` PRs; never touches `argus-ok`, the draft or Argus's verdict | `.github/workflows/argus.yml` |
| Mentor | `mentor.yml` (review): checks that each module the PR changes functionally has its consultant sheet, with the fisa-modul structure and a step for each change (`review_check.py` without AI, then one read-only Claude session), in one light job: no Odoo, nothing committed, the report as one PR review (Approve when every sheet is there and clean, Request changes on a critical or major finding or on more than 2 minor ones on the PR, Comment otherwise; its approvals and change requests on older pushes are dismissed when a new run starts) and `mentor-ok` when clean; with any of those left the `mentor / review` check fails after the report, so a suite can make it a required check. `mentor_full.yml`: as the fisa-completa skill, in three jobs: writes or updates the consultant sheet of the modules a PR changes functionally, regenerates the screenshots whose screens changed or that the sheet calls for (view, wizard or OWL XML, the screenshot test, new steps in the sheet), then has the sheet audited against them, up to three rounds of fixes (the author on Sonnet; the checker on Opus when a module is accounting, by suite, name or depends, or large, over 1,500 lines of Python and XML, and on Sonnet otherwise: `mentor/checker_model.py`, input `checker-model` to force one); all as commits on the PR, with the report as one PR comment | `.github/workflows/mentor.yml` |
| Pacioli | Accounting check of a PR labelled `needs-pacioli` (Argus adds it when a PR touches accounting entries, accounts or taxes; Hefaistos sets it on its repro PRs for accounting/VAT bugs): one read-only Claude session (Opus) compares the entries, accounts and taxes of the diff with the RO accounting reference (`terrabit-solutions/pacioli`) and posts `## Verificare Pacioli` with the verdict, the findings (Dr/Cr, legal basis) and `Commit: <sha>`; again on every new head while the label stays. The verdict is Pacioli's and opens Argus's gate: on `OK` or `Fără obiect` the workflow takes the label off; on `De corectat` it stays, for a fix; on `De clarificat` it asks the consultant (login in `terrabit-claude`, `ci-agents/pacioli/consultant`) for a review, and their review starts Pacioli again with the answer (the caller needs `pull_request_review: [submitted]`). Never approves or merges | `.github/workflows/pacioli.yml` |
| Hefaistos | Reproduces a bug: on a new issue labelled `bug` and `19.0`/`20.0`/`18.0` (the first of them the issue has) (opened by a member, by someone with write access or by Tibi, at most `daily-limit` a day) or labelled `repro` by hand, one Claude session (Opus, at most 40 turns) writes `<module>/tests/test_repro_<issue>.py` and runs it on the version branch (Odoo + PostgreSQL, the suite's `.github/mentor/install.sh`). The workflow runs the test once more and decides: a failing test becomes a draft PR on `<version>-repro-<issue>` with only the test (Argus reviews it and leaves it a draft), a passing one a comment on the issue with what was tried; a fault in standard Odoo is reported on the issue, without a PR. `needs-pacioli` on accounting/VAT bugs. Never writes to 18.0/19.0/20.0. Second stage, only by hand: the label `repara` on one of his reproduction PRs (or `workflow_dispatch` with `pr`) lets Claude fix the module, not its tests or `security/`; the workflow then runs the reproduction test and all the module's tests, and only when both pass (the tests that failed before the fix too are named, not counted) the fix, with the README and the Apps Store page written by the suite's generators, becomes a commit on the same PR, which Argus marks ready after a clean review, for a person to read and merge. Otherwise he comments why. Not started when another open PR refers to the issue. App: Hefaistos Terrabit (`HEFAISTOS_APP_CLIENT_ID` org variable, `HEFAISTOS_APP_PRIVATE_KEY` secret). Pilot: bitshop | `.github/workflows/hefaistos.yml` |
| Zeus | The coordinator of the agents: it keeps each agent going until the agent has nothing left to do, with no AI. Hefaistos's queue: when a Hefaistos run ends and every 30 minutes of the night (`window`; the last start is `run-minutes` before it closes) it starts Hefaistos through `workflow_dispatch` on one old bug issue when Hefaistos is idle (no run queued or in progress, the daily limit not reached): open, `bug` + the version label (`queue-versions`: 19.0, then 20.0 when 19.0 has none left), the module first in the title (`[module]` or `[19.0] module:`), no `no-repro`, never tried by Hefaistos (one technical failure is not a try, two are); P1, P2, P3, then the oldest; one that an open PR to the branch handles ("Refs #N") waits, one with such a PR merged goes last. Before it, he sets the version label on the bugs that state their version and have none. One issue a run. It stops for the night after two reproductions in a row without a verdict (a run Hefaistos's gate refused is not counted), and starts nothing at `open-limit` open reproduction PRs or at `night-limit`, the safety net (`zeus/queue.py`; `--dry-run` says what it would choose). Night sheets (`zeus/sheets.py`, no AI, off unless `sheet-limit` is above 0): he labels `mentor-full` one PR that Mentor's review left red, so `mentor_full.yml` writes its sheet; one try a PR, no push in the last `sheet-quiet-minutes`, never a draft or one labelled `wip`, `mentor-skip` or `automerge`. Before the queue, the repairs (`zeus/repair.py`, with Claude): Zeus reads one bug Hefaistos reproduced, with everything around it, and decides on the PR: `repair` with indications for Hefaistos, `ask` a person, `wait`, `elsewhere`, or, after a fix, `ready`. The PRs of the first of `queue-versions` come first, then those of the next (20.0), where he also reads the suite on 19.0 and writes whether the bug is fixed, present or absent there. He judges in a job that can only read; the script holds the limits (the hour, `needs-pacioli`, `argus-ok`, no conflicts, three attempts) and the merge stays a person's. He starts a repair himself when every limit allows it; the label `repara` starts it at once. With `propose-first` above 0 (default 0), the first ones are only proposed and the label accepts them. He looks at a PR again only when something changed, without his earlier decisions nobody answered: he would repeat them. When a merged fix covered only a part of an issue, he comes back to it (`zeus/leftover.py`): a script lists every function of the suites and of standard Odoo that uses the methods and the fields of the fix (`zeus/sites.py`), he answers for each, twice and independently, compares the two judgements in the code, and he writes on the issue what is left, as separate cases; the label `accepta`, set by a person, opens each as an issue of its suite, where Hefaistos has to reproduce it. The dispatch uses the suite's own GITHUB_TOKEN (`gate.py` trusts `github-actions[bot]`). Pilot: bitshop. `zeus_watch.yml` (`zeus/watch.py`), from the agent's own repository: Tibi again at once when a run leaves New tickets unseen (MAXIM reached), inside its window, and Tibi's review of the tickets a customer answered on (Odoo's `terrabit_zeus_events` dispatches it on a new ticket or a reply); Hermes as soon as a suite branch has settled commits newer than its last run, at least `gap` minutes apart. Second task, `zeus_tibi.yml` (`zeus/tibi_check.py`), called by terrabit-solutions/tibi once a working day: the New tickets Tibi neither analysed nor skipped after two runs, today's missing or failed runs of `tibi.yml`, the stale tickets its review has not reached and the answers due from us, and the open project tasks that need somebody (`zeus/tasks_check.py`: a customer's message unanswered, nobody responsible, left in a first stage, past the deadline; the MCP key needs read and chatter on `project.task`), and the load of each colleague and of each agent, as figures that never flag (`zeus/load_check.py`: open tickets and tasks, handoffs and timesheet hours by person; the hours of the month against the timesheets and the estimates of the tasks and of the tickets, the ticket's `allocated_hours` when the helpdesk has the field; the handoff register and the workflow runs by agent); a comment on one issue of `tibi` only when there is something to flag. Reads the helpdesk, never writes to it | `.github/workflows/zeus.yml`, `.github/workflows/zeus_watch.yml`, `.github/workflows/zeus_tibi.yml` |
| Automerge | Merges a PR labelled `automerge` once Argus is clean (`argus-ok`), Mentor is done and clean (`mentor-ok`), nothing runs on its branch and every run on its head passed (an empty test matrix, skipped next to a successful `Plan test shards` and `tests passed`, counts as passed, and so does the nightly `coverage` job skipped on a PR next to the same two); `wip`, `needs-pacioli` and `no-merge` stop it. With the suite's `auto-risk-low` input (off by default) a Hefaistos `[FIX]` aimed at `risk-base` (`19.0`) whose diff `risk.py` rates low merges without the label, one at a time in the whole repository so that the daily limit holds, while everything else runs per branch (low = only `.py` in models/wizard/report, no controllers, no removed guards, no sensitive module name, tests only added or extended, never trimmed or skipped). Then it tells the person in charge of the bug (assignee of the linked issue) when a PR needs them (`needs-pacioli`, red checks on a fix, ready without `automerge`), once per reason and commit. No AI | `.github/workflows/automerge.yml` |
| ci-gate | Sets the `ci-gate` commit status on each PR whose head is a branch of the suite. The org ruleset on 18.0/19.0/20.0 requires it, so a PR from a fork (no workflow runs on it in a private repository) stays blocked until a maintainer reads the diff and runs `fork-pr/mirror.sh`, which mirrors it into `fork-pr/<n>` with a PR of its own: the whole CI runs there, on the fork's commit. No AI | `.github/workflows/ci-gate.yml` |
| cancel-on-merge | When a PR of the suite is merged, cancels the runs still queued or in progress on its head (tests, Argus, Mentor, ...), except `ci-gate`: their result no longer matters and they hold the runners. No AI | `.github/workflows/cancel-on-merge.yml` |
| codex-runner-check | Checks whether the org's runners can host a Codex review next to Argus: what `openai/codex-action` needs (Node 24, passwordless sudo, `setpriv`, ACLs), unprivileged user namespaces, and the Codex CLI's own sandbox, run from the root-owned `/opt/codex/<version>` (reads the workspace, cannot write or reach the network). No AI, no key; Codex must already be installed there (ticket #10182). The runner group serves no public repository, so a private suite calls it, from a throw-away branch | `.github/workflows/codex-runner-check.yml` |

Both are reusable workflows (`workflow_call`), run on the self-hosted runners of the
organization: the light jobs (Argus, Mentor's review, Mentor's sheet, the screenshots commit) on
the ones labelled `agents`, kept for the agents, and Mentor's screenshots (Odoo + Chrome, `mentor_full.yml`
only) on the `odoo` ones, with the tests. A suite calls `mentor_full.yml` instead of `mentor.yml` to have Mentor write
the sheets and regenerate the screenshots again. A suite outside the organization (`dhongu/deltatech`) passes
`runs-on: '"ubuntu-latest"'` and runs them on its own GitHub-hosted minutes.
It also passes the secrets by name (`secrets: inherit` only works inside the organization).

Argus takes `lint: true` (off by default, pilot on bitshop): it first runs `tb-odoo-lint`
from `dhongu/terrabit-pre-commit-hooks` (fixed commit) on the PR's `.py`/`.xml` files and
hands the findings to Argus as `.argus/lint.json`, to confirm or reject on the PR's lines.

Argus and Mentor take `odoo-version` (default `"19.0"`), the series of the branch the
caller lives on: the Odoo core Argus checks the API against (and the version it gives to the
rules, which have a section per series), the OCA image of Mentor's screenshots job
(`py3.10-odoo19.0`, `py3.12-odoo20.0`) and the branch the screenshot tooling and the RO
accounting reference come from. Each branch of a suite has its own callers (`branches:` and
`odoo-version:` set to that series).

Automerge needs no version, but GitHub fires `workflow_run` only from the workflow file on
the default branch: the 19.0 caller looks after the PRs to every branch once their workflows
end. A 20.0 caller only adds the `pull_request: labeled` trigger, which reads the workflow file
of the PR's base branch.

## In a suite

```
.github/workflows/argus.yml      calls ci-agents/.github/workflows/argus.yml@main
.github/workflows/mentor.yml     calls ci-agents/.github/workflows/mentor.yml@main (review), or mentor_full.yml@main (sheets and screenshots)
.github/workflows/pacioli.yml    calls ci-agents/.github/workflows/pacioli.yml@main, on labeled/synchronize/reopened
.github/workflows/automerge.yml  calls ci-agents/.github/workflows/automerge.yml@main, after each PR workflow
.github/workflows/ci-gate.yml    calls ci-agents/.github/workflows/ci-gate.yml@main, on every PR, on every branch
.github/workflows/cancel-on-merge.yml  calls ci-agents/.github/workflows/cancel-on-merge.yml@main, on `pull_request: closed`
.github/argus/REVIEW.local.md    optional: the suite's own review rules, read after the shared rules
.github/mentor/private_repos.sh  the private clones of its test.yml (the only code with credentials)
.github/mentor/install.sh        what its test.yml installs before `pip install -r`
```

The suite's scripts and REVIEW.local.md are read from the PR's base branch, the shared rules
from `terrabit-claude` main and the rest from this repository: a PR cannot change how it is
reviewed or what Mentor commits.

## Here

- `argus/`: `comment.sh`, `inline.py` and `needs-pacioli.sh` (the only writes Argus may make;
  `inline.py` posts a line comment only on code the PR adds and never twice for the same rule
  on an unchanged line, and refuses a body that does not open with its severity, since the
  verdict step counts the open blocking and important threads by that opening), `verdict.sh` (the counts; a workflow step, not Argus, moves the draft),
  `next_version.py` (run before the review, no AI: the next series' branch, e.g. 20.0 for a PR
  into 19.0, its version of the changed files in `.argus-next/` and the port PRs found, in
  `.argus/next.json`; Argus reports per module "ported / to port / not applicable" in the
  summary, advisory, outside the verdict)
- `fork-pr/`: `mirror.sh <owner/repo> <pr>`, run by a maintainer (their gh login, so the mirror PR
  starts the workflows) after reading a fork's diff; it refuses a diff touching `.github/`
  unless `ALLOW_GITHUB_CHANGES=1`, and moves the branch again after each push on the fork
- `cancel-on-merge/`: `cancel.py` (lists and cancels the runs of the merged head, standard library only: the
  VPS runners have no gh; red when the runs cannot be listed) and `caller.yml`, the workflow a suite copies
- `pacioli/`: `comment.sh` (the only write Claude may make: one comment, which must open with
  `## Verificare Pacioli` and have one `Verdict:` line, gets the reviewed commit appended) and
  `release.sh` (takes `needs-pacioli` off when the verdict passes), `ask.sh` (review request to the
  consultant on `De clarificat`) and `consultant_answers.sh` (what the consultant wrote), run by the workflow
- `mentor/`: `select_modules.py`, `review_check.py` (the review's checks without AI), `push_commit.py`, `push_screenshots.py`, `pr_comment.py`,
  `show_sessions.py`, `carry_result.py`, `verify_left.py` (what the last check left open: the critical and
  major findings, plus each selected module the checker did not report, so an empty report gives no `mentor-ok`)

- `tests/`: the scripts' tests, `python3 -m unittest discover -s tests` (`.github/workflows/tests.yml`)

The rules themselves (Argus's `REVIEW.md`, Mentor's `MENTOR.md`, Pacioli's `PACIOLI.md`) are not here: they live in
`ci-agents/` of the private `terrabit-solutions/terrabit-claude` and are read with the Argus
Terrabit token, so only the plumbing is public.

## Requirements

- This repository is public, so any suite can call its workflows and check it out
  without a token, including the public `dhongu/deltatech` (a public repository cannot call
  a private one's workflows). It holds no secrets and no rules: they stay with the suites
  and in `terrabit-claude`.
- Apps installed on the suite's owner (the organization, or the user account for a suite
  outside it): Argus Terrabit (contents write, PR comments; Claude gets a read-only token, the write one only marks a clean draft ready) and Mentor Terrabit (contents write).
  Argus Terrabit must also stay installed on terrabit-solutions: its token reads
  `l10n_ro_ent` (l10n_ro_doc_screenshots) and `terrabit-claude` (the rules, the fisa-modul skill) for
  every suite.
- Secrets visible to the suite (org secrets, or repository secrets outside the org):
  `ARGUS_APP_*`, `MENTOR_APP_*`, `CLAUDE_CODE_OAUTH_TOKEN`, plus what its
  `private_repos.sh` uses (`BITSHOP`, `ENTERPRISE_TOKEN`, `TERRABIT_TOKEN`).
- Mentor's screenshot job uses `deltatech_doc_screenshots` from `dhongu/deltatech` (from
  the checkout, in deltatech itself) when the series has it (not 20.0 yet).
