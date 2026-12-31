# Keeping develop current

Use the [branch table](../CONTRIBUTING.md#prepare-a-change) before starting work. Keep `main` as the default branch. Both branches already exist. Never recreate `develop` to catch up.

## Current plan

[1.0.0](https://github.com/akea-dev/akealens/releases/tag/v1.0.0) remains Stable. The [1.1.0 release candidate](https://github.com/akea-dev/akealens/releases/tag/v1.1.0-rc.1) uses the separate `rc` channel. The [1.1.0 milestone](https://github.com/akea-dev/akealens/milestone/3) tracks development work on `develop`. Only an explicitly requested urgent hotfix starts on the stable line. Check the actual branch tips and milestone before assigning work.

## Normal operation

[Sync main into develop](../.github/workflows/sync.yml) reads both remote tips on pushes to either branch and on manual starts. It also reacts to completion of the image and RTSP workflows for head branch `main`. One concurrency group serializes reconciliation. Each run reads the current tips, even when a newer event replaces a queued one.

If `main` is already an ancestor of `develop`, the job stops without opening a PR. Otherwise it finds or opens the single [main to develop PR](https://github.com/akea-dev/akealens/compare/develop...main?expand=1). Additional pushes update that PR naturally. The Actions summary links the PR and shows both revisions. **Opening the PR does not mean the fix has landed.** Check the merge result and test the hotfix on `develop`.

The PR workflows test GitHub's combined merge commit. GitHub can retain the original PR base SHA after `develop` advances. The coordinator checks the live branch tips and the ordered parents of the merge preview. It identifies runs by repository, PR number, head SHA and workflow path. Each required job records the exact commit it checked out in a successful `Verify checkout <sha>` step. Missing or stale checkout evidence on an otherwise successful run triggers read-only tests of the current preview via the same reusable workflows.

Required jobs cover Linux AMD64, ARM64 and regression tests including browser checks. The RTSP lab applies to its configured paths. Keep the workflow names, job names, checkout step and path filter aligned with [the coordinator](../.github/sync.py).

Only the final job requests contents write access. It uses the coordinator at the pinned `main` revision, rechecks both tips, preview, CI, requested reviews, unresolved discussions and GitHub merge state, then requests a regular PR merge with the expected head SHA. GitHub can mark the PR unstable while this coordinator runs on its head. That state is accepted only when all outstanding checks belong to this coordinator and its required tests passed. No workflow pushes to either branch or approves its own PR.

GitHub's [PR merge API](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) accepts a head guard only. Avoid simultaneous manual merges into `develop` during the final request. A mismatch in the returned parents requires immediate inspection and a fresh validation of `develop`.

## Permissions and retries

Keep the default token read-only. The planning job requests pull request write access to open a PR. If creation is disabled, a maintainer can [open it manually](https://github.com/akea-dev/akealens/compare/develop...main?expand=1) and let the same checks and merge gates run. To enable creation with `GITHUB_TOKEN`, an administrator can enable **Allow GitHub Actions to create and approve pull requests** under **Settings → Actions → General → Workflow permissions**, subject to organization policy. The setting covers both operations across the repository. This workflow never approves reviews. No release credentials are required.

GitHub can [require approval for PR workflows triggered by the token](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow). Review the changes, then use **Approve workflows to run** on the PR if shown. This is separate from a code review. The coordinator can finish its planning job successfully while waiting for approval. Check the PR and the summary. Completing CI triggers another check of both tips. Leave protection rules in place. Resolve requested changes and obtain required reviews. For missing or failing tests, inspect the linked runs, correct the cause and rerun the affected CI. A draft, conflict, missing result or unclear permissions keeps the integration open.

If the repository setting is unavailable, check the [organization's workflow permissions](https://docs.github.com/en/organizations/managing-organization-settings/disabling-or-limiting-github-actions-for-your-organization). The coordinator calls the merge API directly after its checks. It does not require GitHub's separate auto-merge setting.

After resolving a blocker, use **Actions → Sync main into develop → Run workflow** on `main`, or run the following from a local checkout.

```sh
gh workflow run sync.yml --repo akea-dev/akealens --ref main
git fetch origin
git merge-base --is-ancestor origin/main origin/develop
```

Wait for the merge before checking ancestry. Exit code zero confirms inclusion. Also run the regression test on the new architecture. Report any pending adoption or behavior check. A blocked sync does not hold up an urgent 1.0.x hotfix.

## Conflicts

**Never click Update branch or resolve conflicts in the direct PR.** The source branch is `main`. From a clean checkout, use a separate temporary branch instead.

```sh
git fetch origin
git switch -c resolve/stable-integration origin/develop
git merge --no-ff origin/main
```

Resolve each conflict deliberately, preserving both lines. Check interfaces, migration order and upgrade paths. Stage the reviewed files, complete the merge and run the regression tests. Push the temporary branch and open a PR to `develop`. Link the original PR, review the combined CI and use **Create a merge commit**. Never squash, rebase, force-push or select one side wholesale. Verify ancestry and behavior, then close the superseded direct PR if still open. Reconcile any later pushes.

## Release boundary

Keep a reviewed release commit at the tip of `main` until its [distribution review](DISTRIBUTION.md) and publication finish or the maintainer retires that candidate. Before releasing from `develop`, verify the final relevant `main` tip and all release checks. Only an explicitly authorized release PR may integrate `develop` into `main`.
