import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance, models, quality_gate_evaluation, quality_gate_skills as skills, quality_scan
from rdplatform.coordination import commit_group
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform


class QualityGateSkillLifecycleTests(unittest.TestCase):
    workspace = 'quality-skill-test'
    owner = Actor('Owner', workspace, 'owner', 'owner')
    editor = Actor('Editor', workspace, 'editor', 'editor')
    issue = {'repository': 'example/qa', 'number': 1, 'url': 'https://github.com/example/qa/issues/1'}
    scope = {'policy': quality_scan.POLICY, 'repositories': ['audit', 'orders'],
             'rules': ['unreviewed-delivery-placeholder']}

    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = Platform(self.data, tracked_repos={})
        maintenance.register_bootstrap(self.app.store, (self.owner, self.editor))
        self.project = self.apply('create_project', name='Quality checks', mode='new', repos='audit,orders')['id']
        self.source = {'run': 'req-source-v1', 'requirement': 'REQ-SOURCE', 'version': 1, 'gate': 'QG-source',
                       'group': 'CG-source', 'fixed_gate': 'QG-fixed', 'fixed_group': 'CG-fixed',
                       'deployment': 'TD-source', 'issue': self.issue}
        self.tasks = [{'repo': name, 'base': base * 40, 'change': {'commit': change * 40}}
                      for name, base, change in [('audit', '1', '2'), ('orders', '3', '4')]]
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.workspace)
            for name in ('source', 'holdout', 'other'):
                requirement, run = f'REQ-{name.upper()}', f'req-{name}-v1'
                state['requirements'][requirement] = {'id': requirement, 'project': self.project}
                state['runs'][run] = {'key': run, 'requirement': requirement, 'tasks': self.tasks}
            self.app.store.save(db, self.workspace, state)
        self.enterContext(patch.object(skills.deployments, 'release_eligible', return_value=True))
        self.enterContext(patch.object(skills.promotions, 'current_test_release', return_value={'id': 'TD-source'}))
        self.enterContext(patch.object(skills, '_recovered', return_value=(self.source, self.scope, 'a' * 64)))
        self.installed = self.enterContext(patch.object(self.app.test_deployments, '_check_installed'))

    def apply(self, action, *, actor=None, **payload):
        return self.app.apply(actor or self.owner, action, payload)

    def propose(self):
        return self.apply(skills.PROPOSE, run=self.source['run'], gate=self.source['gate'])

    def freeze(self, db, state, actor, platform, project, row, run, gate):
        return {'workspace': self.workspace, 'project': project, 'run': run['key'], 'requirement': run['requirement'],
                'version': 1, 'gate': gate, 'failed_round': 1,
                'failed_group': commit_group(self.workspace, run['key'], self.tasks), 'receipt_sha256': '1' * 64,
                'policy': quality_scan.POLICY, 'acceptance_sha256': '2' * 64, 'smoke_sha256': None,
                'model': {'id': 'local-qwen', 'label': 'Local Qwen', 'model': models.QWEN_MODEL, 'provider': 'local',
                          'endpoint': 'http://127.0.0.1:12345/v1', 'transport': 'managed-qwen',
                          'runtime_scope': '3' * 64, 'destination': 'local'},
                'paths': {row['repo']: ['service.py'] for row in self.tasks},
                'budget': {'max_calls': 2, 'max_output_tokens': 2400}, 'skill': skills._pin(row), 'comment_sha256': '4' * 64}

    def complete(self, evaluation, *, better):
        def verdict(frozen, ordinary, candidate):
            return {'eligible': better, 'checkpoint_sha256': quality_gate_evaluation.checkpoint_sha256(frozen),
                    'report_sha256': '5' * 64, 'arms': {'ordinary': ordinary, 'candidate': candidate}}

        self.enterContext(patch.object(quality_gate_evaluation, 'validate', side_effect=verdict))
        with self.app.store.transaction() as db:
            state = self.app.store.load(db, self.workspace)
            candidate = skills.complete_evaluation(db, state, self.app, evaluation, {}, {})
            self.app.store.save(db, self.workspace, state)
            return candidate

    def test_no_uplift_blocks_approval_later_evidence_activates_and_rollback_keeps_history(self):
        self.installed.side_effect = OSError('synthetic changed deployment')
        with self.assertRaises(PlatformError):
            self.propose()
        self.installed.side_effect = None
        skill = self.propose()
        self.assertEqual(skill['id'], self.propose()['id'])
        options = {'project': self.project, 'skill': skill['id']}
        with patch.object(skills, '_freeze', side_effect=self.freeze):
            first = self.apply(skills.EVALUATE, **options, run='req-holdout-v1', gate='QG-one')['evaluation']['id']
            self.assertEqual(self.complete(first, better=False)['status'], 'pending_evaluation')
            with self.assertRaises(PlatformError):
                self.apply(skills.APPROVE, **options, evaluation=first)
            with self.assertRaises(PlatformError):
                self.apply(skills.EVALUATE, **options, run='req-holdout-v1', gate='QG-one')
            second = self.apply(skills.EVALUATE, **options, run='req-other-v1', gate='QG-two')['evaluation']['id']
            self.assertEqual(self.complete(second, better=True)['status'], 'pending_approval')
        with self.assertRaises(PlatformError):
            self.apply(skills.APPROVE, **options, evaluation=second, actor=self.editor)
        self.assertEqual(self.apply(skills.APPROVE, **options, evaluation=second)['status'], 'active')
        self.apply(skills.ROLLBACK, **options)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.workspace)
            ledger = skills.public(db, state, self.owner, self.project)
            self.assertEqual((ledger['active'], ledger['generation']), ('baseline', 2))
            version = ledger['versions'][0]
            self.assertEqual([job['status'] for job in version['evaluations']], ['failed', 'passed'])
            self.assertEqual(version['approval']['evaluation'], second)

    def test_same_github_issue_cannot_supply_a_new_holdout_even_with_another_requirement(self):
        row = self.propose()
        holdout = {'issue': self.issue, 'gate': 'QG-other', 'scope': self.scope,
                   'requirement': 'REQ-HOLDOUT', 'group': 'CG-other'}
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.workspace)
            with patch.object(skills, '_holdout_view', return_value=holdout), self.assertRaises(PlatformError) as denied:
                skills._freeze(db, state, self.owner, self.app, self.project, row, state['runs']['req-holdout-v1'], 'QG-other')
        self.assertEqual(denied.exception.status, 409)
