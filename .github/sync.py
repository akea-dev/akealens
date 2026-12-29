"""Reconcile one same-repository PR. Only run this file from the trusted main tip."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

REPO = 'akea-dev/akealens'
URL = f'https://github.com/{REPO}'
IMAGE = 'image-smoke.yml'
LAB = 'vfr-lab.yml'
JOBS = {
    IMAGE: {'regression', 'smoke (ubuntu-24.04)', 'smoke (ubuntu-24.04-arm)'},
    LAB: {'workers'},
}


class Blocked(Exception):
    pass


class Waiting(Exception):
    """An expected handoff to another workflow, never permission to merge."""


def report(message):
    print(message)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
        print(message, end='\n\n', file=summary)


def api(path, method='GET', **fields):
    endpoint = 'graphql' if path == 'graphql' else f'repos/{REPO}/{path}'
    args = ['gh', 'api', endpoint, '-X', method]
    if fields:
        args.extend(['--input', '-'])
    result = subprocess.run(args, input=json.dumps(fields), text=True, capture_output=True, timeout=30)
    if result.returncode:
        status = re.search(r'HTTP \d+', result.stderr)
        raise Blocked(f'{method} {path} failed ({status[0] if status else "GitHub API error"}). '
                      'Check token permissions and repository rules.')
    return json.loads(result.stdout)


def ensure_pr():
    path = 'pulls?state=open&head=akea-dev:main&base=develop'
    prs = api(path)
    if not prs:
        try:
            created = api('pulls', 'POST', head='main', base='develop',
                          title='Merge stable changes from main into develop',
                          body='Track the current stable tip with a merge commit. '
                               'Review the combined CI and approve pending workflows if appropriate. '
                               '**Never use Update branch or resolve conflicts here.** '
                               f'See [recovery steps]({URL}/blob/main/docs/BRANCHES.md).')
            return created['number'], True
        except Blocked as error:
            prs = api(path)  # A maintainer may have opened it concurrently.
            if not prs:
                raise Blocked(f'{error} [Open the PR manually]({URL}/compare/develop...main?expand=1) '
                              'or check Allow GitHub Actions to create and approve pull requests.') from error
    if len(prs) != 1:
        raise Blocked('Ambiguous PR list. Inspect open main to develop PRs.')
    return prs[0]['number'], False


def checked_pr(number, main, develop):
    for delay in (0, 1, 2, 4, 8):
        if delay:
            time.sleep(delay)
        pr = api(f'pulls/{number}')
        if pr['state'] != 'open' or pr['draft']:
            raise Blocked('PR closed or draft. Check maintainer intent.')
        for side, branch in [('head', 'main'), ('base', 'develop')]:
            ref = pr[side]
            if (ref['repo']['full_name'], ref['ref']) != (REPO, branch):
                raise Blocked(f'Unexpected {branch} repository or branch.')
        if pr['head']['sha'] != main:
            raise Blocked('main changed. Discard stale results.')
        # base.sha can remain at the original PR base after develop advances.
        # Verify the live ref and the ordered parents of the actual merge preview.
        if api('git/ref/heads/develop')['object']['sha'] != develop:
            raise Blocked('develop changed. Discard stale results.')
        if pr['mergeable'] is False:
            raise Blocked('Merge conflict. Merge main on a temporary branch from develop. '
                          'Never update main from this PR.')
        if (pr['mergeable'] and pr['merge_commit_sha']
                and parents(pr['merge_commit_sha']) == [develop, main]):
            return pr
    raise Blocked('No current two-parent preview. Wait for GitHub to compute the merge.')


def parents(sha):
    return [parent['sha'] for parent in api(f'git/commits/{sha}')['parents']]


def needs_lab(files):
    # Reuse the lab filter. Its current syntax uses literal directories, * and trailing **.
    workflow = (Path(__file__).parent / 'workflows/vfr-lab.yml').read_text()
    patterns = re.findall(r"^      - '([^']+)'$", workflow, re.M)
    if not patterns or len(files) >= 300:  # GitHub truncates compare results.
        return True
    paths = [f[key] for f in files for key in ('filename', 'previous_filename') if key in f]
    for pattern in patterns:
        regex = re.escape(pattern).replace(r'\*\*', '.*').replace(r'\*', '[^/]*')
        if any(re.fullmatch(regex, path) for path in paths):
            return True
    return False


def check_ci(number, main, preview, lab, *, opened=False):
    """Repeat successful checks if any job tested a different merge preview."""
    data = api(f'actions/runs?event=pull_request&head_sha={main}&per_page=100')
    runs = [r for r in data['workflow_runs']
            if r['head_sha'] == main and r['head_branch'] == 'main'
            and r['head_repository']['full_name'] == REPO
            and any(pr['number'] == number for pr in r.get('pull_requests', []))]
    retest = False
    for workflow, required in JOBS.items():
        matching = [r for r in runs if r['path'] == f'.github/workflows/{workflow}']
        if not matching:
            if workflow == LAB and not lab:
                continue
            if opened and not runs:
                raise Waiting(f'PR #{number} opened. Check workflow approval while {workflow} starts.')
            raise Blocked(f'Missing {workflow}. Check PR workflow approval and trigger filters.')
        run = max(matching, key=lambda r: r['id'])
        run_id = run['id']
        state = run['conclusion'] or run['status']
        report(f'[{workflow}]({URL}/actions/runs/{run_id}) — {state}')
        if state == 'action_required':
            raise Waiting(f'Inspect PR #{number} and select **Approve workflows to run** if appropriate.')
        if run['status'] in ('queued', 'in_progress', 'pending', 'waiting', 'requested'):
            raise Waiting(f'{workflow} is {state}. Check pending workflow approvals. '
                          'Completion triggers reconciliation.')
        if run['status'] != 'completed' or state != 'success':
            raise Blocked(f'{workflow} is {state}. Approve pending workflows or investigate the checks.')
        jobs = api(f'actions/runs/{run_id}/jobs?filter=latest&per_page=100')['jobs']
        if not required <= {job['name'] for job in jobs if job['conclusion'] == 'success'}:
            raise Blocked(f'{workflow} lacks successful required jobs. Inspect skipped or missing tests.')
        verified = {job['name'] for job in jobs if job['conclusion'] == 'success'
                    and any(step['name'] == f'Verify checkout {preview}' and step['conclusion'] == 'success'
                            for step in job.get('steps', []))}
        if not required <= verified:
            retest = True
    return retest


def only_coordinator_pending(contexts):
    # A workflow_run on main adds a pending check to the very head we are merging.
    # Never ignore another workflow, a legacy status, or an incomplete response.
    if contexts['pageInfo']['hasNextPage']:
        return False
    own_check = False
    for check in contexts['nodes']:
        if check.get('state') == 'SUCCESS' or check.get('conclusion') == 'SUCCESS':
            continue
        run = (check.get('checkSuite') or {}).get('workflowRun')
        if not run or run['workflow']['resourcePath'] != f'/{REPO}/actions/workflows/sync.yml':
            return False
        own_check = True
    return own_check


def check_reviews(number, main):
    query = """
    query($number: Int!) {
      repository(owner:"akea-dev",name:"akealens") {
        pullRequest(number:$number) {
          reviewDecision
          reviewRequests(first:1) { totalCount }
          latestOpinionatedReviews(first:100) { nodes { state } pageInfo { hasNextPage } }
          reviewThreads(first:100) { nodes { isResolved } pageInfo { hasNextPage } }
          commits(last:1) { nodes { commit {
            oid
            statusCheckRollup { contexts(first:100) {
              pageInfo { hasNextPage }
              nodes {
                ... on CheckRun { conclusion checkSuite { workflowRun { workflow { resourcePath } } } }
                ... on StatusContext { state }
              }
            } }
          } } }
        }
      }
    }"""
    pr = api('graphql', 'POST', query=query, variables={'number': number})['data']['repository']['pullRequest']
    reviews, threads = pr['latestOpinionatedReviews'], pr['reviewThreads']
    if (pr['reviewDecision'] not in (None, 'APPROVED') or pr['reviewRequests']['totalCount']
            or any(page['pageInfo']['hasNextPage'] for page in (reviews, threads))
            or any(r['state'] == 'CHANGES_REQUESTED' for r in reviews['nodes'])
            or any(not t['isResolved'] for t in threads['nodes'])):
        raise Blocked('Outstanding or incomplete review. Resolve feedback and obtain required approvals.')
    commit = pr['commits']['nodes'][0]['commit']
    if commit['oid'] != main:
        raise Blocked('Head changed during review. Recheck the new pair.')
    return only_coordinator_pending(commit['statusCheckRollup']['contexts'])


def reconcile(stage, main, develop):
    number, opened = ensure_pr() if stage == 'plan' else (int(os.environ['PR']), False)
    report(f'[PR #{number}]({URL}/pull/{number}) · main {main} → develop {develop}')
    pr = checked_pr(number, main, develop)
    preview = pr['merge_commit_sha']
    lab = needs_lab(api(f'compare/{develop}...{main}?per_page=1')['files'])
    retest = check_ci(number, main, preview, lab, opened=opened)
    if stage == 'plan':
        report(f'Merge preview {preview}. ' + ('Repeating CI for this preview.' if retest else 'PR tests passed.'))
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print(f'pr={number}\npreview={preview}\nretest={str(retest).lower()}\nlab={str(lab).lower()}', file=output)
        return

    if preview != os.environ['PREVIEW'] or str(retest).lower() != os.environ['RETEST']:
        raise Blocked('Preview or check coverage changed. Reconcile the new pair.')
    if retest and (os.environ['IMAGE'] != 'success' or (lab and os.environ['TIMING'] != 'success')):
        raise Blocked('Updated merge tests failed or were skipped. Inspect image and timing jobs.')
    own_pending = check_reviews(number, main)
    pr = checked_pr(number, main, develop)
    state = pr['mergeable_state']
    if pr['merge_commit_sha'] != preview or not (state == 'clean' or (state == 'unstable' and own_pending)):
        raise Blocked(f'GitHub merge state {pr["mergeable_state"]} or preview changed. Check PR requirements.')
    if api('git/ref/heads/develop')['object']['sha'] != develop:
        raise Blocked('Develop advanced before the merge. Retest the new pair.')
    result = api(f'pulls/{number}/merge', 'PUT', sha=main, merge_method='merge')
    if not result['merged']:
        raise Blocked('GitHub declined the merge. Check rules and permissions.')
    if parents(result['sha']) != [develop, main]:
        raise Blocked(f'Merge {result["sha"]} has unexpected parents. Inspect develop and validate immediately.')
    report(f'Integrated {main} in [merge {result["sha"]}]({URL}/commit/{result["sha"]}).')


if __name__ == '__main__':
    try:
        stage, = sys.argv[1:]
        if stage not in ('plan', 'merge') or os.environ['GITHUB_REPOSITORY'] != REPO:
            raise Blocked('Unexpected command or repository.')
        reconcile(stage, os.environ['MAIN'], os.environ['DEVELOP'])
    except Waiting as error:
        report(f'**Waiting. No merge.** {error}')
    except (Blocked, KeyError, IndexError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
        report(f'**Synchronization incomplete** — {error} '
               'After resolving the cause, run **Sync main into develop** again on main.')
        sys.exit(1)
