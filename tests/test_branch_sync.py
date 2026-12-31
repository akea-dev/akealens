"""Exercise the coordinator offline. Git computes real two-parent previews in a temporary repo."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('branch_sync', ROOT / '.github/sync.py')
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / 'outputs'
        self.enterContext(patch.dict(os.environ, GITHUB_OUTPUT=str(self.output),
                                     GITHUB_STEP_SUMMARY=str(self.root / 'summary')))
        self.enterContext(patch.object(sync, 'api', side_effect=self.request))
        self.enterContext(patch.object(sync, 'report'))
        self.main, self.develop, self.preview = 'a' * 40, 'b' * 40, 'c' * 40
        self.open = False
        self.writes = []
        self.status = 'success'
        self.review = None
        self.mergeable = True
        self.tested = self.preview
        self.original_base = self.develop
        self.preview_base = None
        self.files = []
        self.jobs = sync.JOBS[sync.IMAGE]
        self.state = 'clean'
        self.contexts = []
        self.tip = None

    def request(self, path, method='GET', **data):
        if path == 'graphql':
            empty = {'nodes': [], 'pageInfo': {'hasNextPage': False}}
            commit = {'oid': self.main, 'statusCheckRollup': {'contexts': dict(empty, nodes=self.contexts)}}
            return {'data': {'repository': {'pullRequest': {
                'commits': {'nodes': [{'commit': commit}]},
                'reviewDecision': self.review, 'reviewRequests': {'totalCount': 0},
                'latestOpinionatedReviews': empty, 'reviewThreads': empty}}}}
        if method != 'GET':
            self.writes.append((path, method, data))
        if path == 'pulls':
            self.assertEqual((data['head'], data['base']), ('main', 'develop'))
            self.assertFalse(self.open)
            self.open = True
            return {'number': 7}
        if path.startswith('pulls?'):
            return [{'number': 7}] if self.open else []
        if path == 'pulls/7':
            def ref(name, sha):
                return {'ref': name, 'sha': sha, 'repo': {'full_name': sync.REPO}}
            return {'state': 'open', 'draft': False, 'mergeable': self.mergeable,
                    'merge_commit_sha': self.preview, 'mergeable_state': self.state,
                    'head': ref('main', self.main), 'base': ref('develop', self.original_base)}
        if path == 'pulls/7/merge':
            self.assertEqual(data, {'sha': self.main, 'merge_method': 'merge'})
            return {'merged': True, 'sha': self.preview}
        if path == f'git/commits/{self.preview}':
            return {'parents': [{'sha': self.preview_base or self.develop}, {'sha': self.main}]}
        if path == 'git/ref/heads/develop':
            return {'object': {'sha': self.tip or self.develop}}
        if path.startswith('compare/'):
            return {'files': self.files}
        if path.startswith('actions/runs?'):
            return {'workflow_runs': [{
                'id': 42, 'head_branch': 'main', 'head_sha': self.main,
                'head_repository': {'full_name': sync.REPO}, 'path': '.github/workflows/image-smoke.yml',
                'pull_requests': [{'number': 7}],
                'status': 'completed' if self.status else 'queued', 'conclusion': self.status}]}
        if path.startswith('actions/runs/42/jobs'):
            return {'jobs': [{'name': name, 'conclusion': 'success',
                              'steps': [{'name': f'Verify checkout {self.tested}', 'conclusion': 'success'}]}
                             for name in self.jobs]}
        self.fail(path)

    def plan(self):
        self.output.write_text('')
        sync.reconcile('plan', self.main, self.develop)
        outputs = dict(line.split('=') for line in self.output.read_text().splitlines())
        os.environ.update(PR=outputs['pr'], PREVIEW=outputs['preview'], RETEST=outputs['retest'])
        return outputs

    def test_coalesces_pushes_and_discards_stale_pairs(self):
        self.plan()
        old_main = self.main
        self.main = 'd' * 40
        with self.assertRaisesRegex(sync.Blocked, 'main changed'):
            sync.reconcile('merge', old_main, self.develop)
        self.plan()
        old_base = self.develop
        self.develop = 'e' * 40
        self.preview = 'f' * 40
        with self.assertRaisesRegex(sync.Blocked, 'develop changed'):
            sync.reconcile('merge', self.main, old_base)
        self.assertEqual(self.plan()['retest'], 'true')
        os.environ.update(IMAGE='failure', TIMING='skipped')
        with self.assertRaisesRegex(sync.Blocked, 'tests failed'):
            sync.reconcile('merge', self.main, self.develop)
        os.environ.update(IMAGE='success')
        sync.reconcile('merge', self.main, self.develop)
        self.assertEqual([w[:2] for w in self.writes], [('pulls', 'POST'), ('pulls/7/merge', 'PUT')])

    def test_conflict_missing_job_approval_and_review_block(self):
        self.mergeable = False
        with self.assertRaisesRegex(sync.Blocked, 'conflict'):
            self.plan()
        self.mergeable = True
        self.jobs = {'regression', 'smoke (ubuntu-24.04)'}
        with self.assertRaisesRegex(sync.Blocked, 'lacks'):
            self.plan()
        self.jobs = sync.JOBS[sync.IMAGE]
        self.status = None
        with self.assertRaises(sync.Waiting):
            self.plan()
        self.status = 'action_required'
        with self.assertRaisesRegex(sync.Waiting, 'Approve workflows'):
            self.plan()
        self.status = 'success'
        self.plan()
        for self.review in ('REVIEW_REQUIRED', 'CHANGES_REQUESTED'):
            with self.assertRaisesRegex(sync.Blocked, 'review'):
                sync.reconcile('merge', self.main, self.develop)
        self.assertEqual(len(self.writes), 1)

    def test_new_pr_waits_for_ci_and_plain_title_cannot_authorize_a_merge(self):
        with patch.object(sync, 'api', return_value={'workflow_runs': []}):
            with self.assertRaisesRegex(sync.Waiting, 'opened'):
                sync.check_ci(7, self.main, self.preview, False, opened=True)
            with self.assertRaisesRegex(sync.Blocked, 'Missing'):
                sync.check_ci(7, self.main, self.preview, False)
        run = self.request('actions/runs?')['workflow_runs'][0]
        run.update(display_title='Merge stable changes from main into develop',
                   conclusion='action_required', pull_requests=[{'number': 7}])
        with patch.object(sync, 'api', return_value={'workflow_runs': [run]}):
            with self.assertRaisesRegex(sync.Waiting, 'Approve workflows'):
                sync.check_ci(7, self.main, self.preview, False)
            run.update(conclusion='success', pull_requests=[{'number': 8}])
            with self.assertRaisesRegex(sync.Blocked, 'Missing'):
                sync.check_ci(7, self.main, self.preview, False)
        self.assertFalse(self.writes)

    def test_original_pr_base_can_lag_behind_the_actual_two_parent_preview(self):
        self.original_base = 'f' * 40
        self.assertEqual(self.plan()['retest'], 'false')
        self.preview_base = self.original_base
        with patch.object(sync.time, 'sleep'), self.assertRaisesRegex(sync.Blocked, 'two-parent'):
            sync.reconcile('merge', self.main, self.develop)
        self.assertEqual(len(self.writes), 1)

    def test_all_required_jobs_must_verify_the_exact_preview(self):
        jobs = self.request('actions/runs/42/jobs')
        for steps in ([], [{'name': f'Verify checkout {self.preview}', 'conclusion': 'skipped'}],
                      [{'name': 'Verify checkout other', 'conclusion': 'success'}]):
            jobs['jobs'][0]['steps'] = steps
            with patch.object(sync, 'api', side_effect=[self.request('actions/runs?'), jobs]):
                self.assertTrue(sync.check_ci(7, self.main, self.preview, False))
        self.assertFalse(self.writes)

    def test_permissions_and_lab_fail_closed(self):
        with patch.object(sync, 'api', side_effect=[[], sync.Blocked('HTTP 403'), []]):
            with self.assertRaisesRegex(sync.Blocked, 'Open the PR manually'):
                self.plan()
        for path in ['source/recorder/deep/worker.py', 'source/top.py', 'source/akealens/archive_time.py',
                     'tests/rtsp/vfr_workers.py']:
            self.files = [{'filename': 'moved', 'previous_filename': path}]
            with self.assertRaisesRegex(sync.Blocked, 'Missing vfr-lab'):
                self.plan()
        self.assertFalse(sync.needs_lab([{'filename': 'source/another/module.py'}]))
        self.assertEqual(len(self.writes), 1)

    def test_only_own_pending_check_is_ignored_and_base_is_read_again(self):
        def pending(workflow):
            identity = {'resourcePath': f'/{sync.REPO}/actions/workflows/{workflow}'}
            return {'conclusion': None, 'checkSuite': {'workflowRun': {'workflow': identity}}}
        self.plan()
        self.state = 'unstable'
        self.contexts = [pending('sync.yml'), {'conclusion': 'SUCCESS'}]
        for extra in (pending('other.yml'), {'state': 'PENDING'}, {'conclusion': 'FAILURE'}):
            self.contexts.append(extra)
            with self.assertRaisesRegex(sync.Blocked, 'merge state'):
                sync.reconcile('merge', self.main, self.develop)
            self.contexts.pop()
        self.tip = 'e' * 40
        with self.assertRaisesRegex(sync.Blocked, 'develop changed'):
            sync.reconcile('merge', self.main, self.develop)
        self.assertEqual(len(self.writes), 1)
        self.tip = self.develop
        sync.reconcile('merge', self.main, self.develop)
        self.assertEqual(len(self.writes), 2)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True, env=env).strip()

    def commit(self, path, contents):
        (self.root / path).write_text(contents)
        self.git('add', path)
        self.git('commit', '-qm', path)
        return self.git('rev-parse', 'HEAD')

    def diverge(self, path, contents):
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        self.commit('value', '1')
        self.git('branch', 'develop')
        self.main = self.commit('value', '2')
        self.git('switch', '-q', 'develop')
        self.develop = self.commit(path, contents)
        self.git('switch', '-q', '-c', 'preview')

    def test_text_conflict_in_temporary_repo(self):
        self.diverge('value', '3')
        with self.assertRaises(subprocess.CalledProcessError):
            self.git('merge', '-q', '--no-ff', 'main', '-m', 'conflict')
        self.assertEqual(self.git('diff', '--name-only', '--diff-filter=U'), 'value')
        self.assertEqual(self.git('rev-parse', 'develop'), self.develop)
        self.assertEqual(self.git('rev-parse', 'main'), self.main)

    def test_hotfix_and_feature_keep_both_histories(self):
        self.diverge('feature', 'independent')
        self.git('merge', '-q', '--no-ff', 'main', '-m', 'preview')
        self.tested = self.preview = self.git('rev-parse', 'HEAD')
        self.plan()
        sync.reconcile('merge', self.main, self.develop)
        self.git('switch', '-q', 'develop')
        self.git('merge', '--ff-only', 'preview')
        self.assertEqual(self.git('show', 'develop:feature'), 'independent')
        self.assertEqual(self.git('show', 'develop:value'), '2')
        self.assertEqual(self.git('ls-tree', '--name-only', 'main'), 'value')
        self.assertEqual(self.git('merge-base', 'main', 'develop'), self.main)
        self.assertEqual(self.git('rev-parse', 'main'), self.main)
        self.assertEqual(len(self.writes), 2)

    def test_clean_merge_with_incompatible_behavior(self):
        self.diverge('feature', 'requires 1')
        self.git('merge', '-q', '--no-ff', 'main', '-m', 'preview')
        self.tested = self.preview = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.git('show', '-s', '--format=%P'), f'{self.develop} {self.main}')
        if self.git('show', 'HEAD:feature') != 'requires ' + self.git('show', 'HEAD:value'):
            self.status = 'failure'
        with self.assertRaisesRegex(sync.Blocked, 'failure'):
            self.plan()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.git('rev-parse', 'develop'), self.develop)
