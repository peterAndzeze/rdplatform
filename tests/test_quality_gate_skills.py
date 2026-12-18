import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rdplatform import maintenance, models, quality_gate_evaluation, quality_gate_skills as skills, quality_gates, quality_scan
from rdplatform.coordination import commit_group
from rdplatform.development import model_descriptor
from rdplatform.domain import Actor, PlatformError
from rdplatform.platform import Platform
from tests.workspace_cleanup import cleanup_workspace


class QualityGateSkillLifecycleTests(unittest.TestCase):
    workspace = 'quality-skill-test'
    owner = Actor('Owner', workspace, 'owner', 'owner')
    editor = Actor('Editor', workspace, 'editor', 'editor')
    issue = {'repository': 'example/qa', 'number': 1, 'url': 'https://github.com/example/qa/issues/1'}
    scope = {'policy': quality_scan.POLICY, 'repositories': ['audit', 'orders'],
             'rules': ['unreviewed-delivery-placeholder']}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(cleanup_workspace, temp)
        self.data = Path(temp.name)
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

    def propose(self, **options):
        return self.apply(skills.PROPOSE, run=self.source['run'], gate=self.source['gate'], **options)

    def freeze(self, db, state, actor, platform, project, row, run, gate):
        return {'workspace': self.workspace, 'project': project, 'run': run['key'], 'requirement': run['requirement'],
                'version': 1, 'gate': gate, 'failed_round': 1,
                'failed_group': commit_group(self.workspace, run['key'], self.tasks), 'receipt_sha256': '1' * 64,
                'policy': quality_scan.POLICY, 'acceptance_sha256': '2' * 64, 'smoke_sha256': None,
                'model': {'id': 'local-qwen', 'label': 'Local Qwen', 'model': models.QWEN_MODEL, 'provider': 'local',
                          'endpoint': 'http://127.0.0.1:12345/v1', 'transport': 'managed-qwen',
                          'runtime_scope': '3' * 64, 'destination': 'local'},
                'paths': {row['repo']: ['service.py'] for row in self.tasks},
                'budget': {'max_calls': 4 if row['strategy'] == skills.STRATEGY_V2 else 2, 'max_output_tokens': 2400},
                'skill': skills._pin(row), 'comment_sha256': '4' * 64}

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

    def test_same_source_can_nominate_v2_without_changing_v1(self):
        original = self.propose()
        with patch.object(skills.promotions, 'current_test_release', return_value=None):
            candidate = self.propose(strategy=skills.STRATEGY_V2)
        self.assertNotEqual(original['id'], candidate['id'])
        self.assertEqual((original['version'], candidate['version']), (1, 2))
        self.assertEqual(original['source'], candidate['source'])
        self.assertEqual(self.propose(), original)
        self.assertEqual(self.propose(strategy=skills.STRATEGY_V2), candidate)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.workspace)
            versions = state[skills.LEDGER][self.project]['versions']
            self.assertEqual(versions[original['id']]['source_sha256'], versions[candidate['id']]['source_sha256'])

    def test_v2_checkpoints_two_rounds_only_after_both_repositories_fail_the_same_rule(self):
        candidate = self.propose(strategy=skills.STRATEGY_V2)
        model = {'id': 'fixture', 'label': 'Local Qwen', 'model': models.QWEN_MODEL, 'provider': 'local',
                 'runtime': 'managed-qwen', 'runtime_dir': '/private/tmp/model-fixture',
                 'base_url': 'http://127.0.0.1:12345/v1', 'workspaces': [self.workspace]}
        self.app.development.models['fixture'] = model
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.workspace)
            run = state['runs']['req-holdout-v1']
            group = commit_group(self.workspace, run['key'], self.tasks)
            config = {'model': model_descriptor(model), 'integration': {'sha256': '2' * 64},
                      'repositories': [{'repo': row['repo'], 'paths': ['service.py']} for row in self.tasks]}
            run.update(version=1, quality_policy=quality_scan.POLICY, requirement_design={'status': 'approved'},
                       commit_group=group, workflow={'round': 1, 'development': config})
            gate = {'id': 'QG-independent', 'round': 1, 'policy': quality_scan.POLICY, 'passed': False,
                    'group': group['id'], 'commits': group['commits'], 'review': {'reason': 'reviewed'},
                    'checks': [{'repo': row['repo'], 'passed': False} for row in self.tasks],
                    'findings': [{'repo': 'audit', 'path': 'service.py', 'line': 1, 'rule': skills.V2_RULE}]}
            run[quality_gates.RECEIPTS] = [gate]
            state['github_issue_links'] = {'holdout': {'requirement': run['requirement'], 'version': 1,
                        'snapshot': {**self.issue, 'number': 2, 'revision': '3' * 64},
                        'writeback': {'status': 'posted', 'stage': 'confirmed', 'id': 2}}}
            with (patch.object(skills.quality_gates, 'prepare_retry'), patch.object(self.app.development, 'check_current_scope')):
                with self.assertRaisesRegex(PlatformError, '两仓实际命中'):
                    skills._freeze(db, state, self.owner, self.app, self.project, candidate, run, gate['id'])
                gate['findings'].append({**gate['findings'][0], 'repo': 'orders'})
                frozen = skills._freeze(db, state, self.owner, self.app, self.project, candidate, run, gate['id'])
                self.assertEqual(frozen['budget'], {'max_calls': 4, 'max_output_tokens': 2400})
                self.assertEqual(frozen['receipt_sha256'], skills._digest(gate))
                gate['checks'][1]['passed'] = True
                with self.assertRaisesRegex(PlatformError, '两仓实际命中'):
                    skills._freeze(db, state, self.owner, self.app, self.project, candidate, run, gate['id'])

    def test_v2_approval_and_rollback_use_ordinary_only_after_v1_is_rolled_back(self):
        v1, v2 = self.propose(), self.propose(strategy=skills.STRATEGY_V2)
        v1_options = {'project': self.project, 'skill': v1['id']}
        v2_options = {'project': self.project, 'skill': v2['id']}
        with patch.object(skills, '_freeze', side_effect=self.freeze):
            old = self.apply(skills.EVALUATE, **v1_options, run='req-holdout-v1', gate='QG-one')['evaluation']['id']
            self.assertEqual(self.complete(old, better=True)['status'], 'pending_approval')
            self.apply(skills.APPROVE, **v1_options, evaluation=old)
            with self.assertRaisesRegex(PlatformError, '请先回退'):
                self.apply(skills.EVALUATE, **v2_options, run='req-other-v1', gate='QG-two')
            self.apply(skills.ROLLBACK, **v1_options)
            new = self.apply(skills.EVALUATE, **v2_options, run='req-other-v1', gate='QG-two')['evaluation']['id']
            self.assertEqual(self.complete(new, better=True)['status'], 'pending_approval')
        self.assertEqual(self.apply(skills.APPROVE, **v2_options, evaluation=new)['status'], 'active')
        self.apply(skills.ROLLBACK, **v2_options)
        with self.app.store.transaction(write=False) as db:
            state = self.app.store.load(db, self.workspace)
            ledger = skills.public(db, state, self.owner, self.project)
            self.assertEqual((ledger['active'], ledger['generation']), ('baseline', 4))
            self.assertEqual([row['evaluation']['id'] for row in ledger['versions']], [old, new])
