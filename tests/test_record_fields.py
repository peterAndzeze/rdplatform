import ast
import json
import unittest
from unittest.mock import patch

from rdplatform import record_fields, development


class RecordFieldsTests(unittest.TestCase):
    def setUp(self):
        self.original = {'a.py': 'def report(count: int):\n    return {"prior": count, "origin": "receipt"}\n'}
        self.failed = {'a.py': 'def report(count: int):\n    return {"prior": 0, "origin": "foreign", "boxes": 0}\n'}
        self.plan = {'status': 'approved', 'tasks': [{'repo': 'a', 'items': ['c']}],
                     'clauses': [{'id': 'c', 'repos': ['a'], 'text': '回执新增 boxes 和 extra。只修改 a.py 中的 report。'}]}
        self.scope = {'repository': 'a', 'source': '按每箱三件拆分', 'repair': {'focus': 'boxes count mismatch'}}
        self.model = {'model': 'qwen', 'provider': 'local', 'runtime': 'managed-qwen',
                      'base_url': 'http://127.0.0.1:8795/v1'}

    def propose(self, expressions):
        target = record_fields.targets(self.plan)['a']
        with patch.object(development.model_transport, 'chat', return_value={'id': 'r', 'choices': [
                {'message': {'content': json.dumps(expressions)}, 'finish_reason': 'stop'}]}) as chat:
            result, receipt = record_fields.propose(self.model, self.scope, 'b'*40, self.failed, self.original, target)
        user = json.loads(chat.call_args.args[1]['messages'][-1]['content'])
        if self.scope["repair"].get("attempt") == 2:
            self.assertEqual(user["requirement"]["repair"]["examples"], ["count = 8 -> boxes = 2"])
        else:
            self.assertIn('boxes count mismatch', str(user))
        self.assertNotIn('count // 3', str(user))
        self.assertEqual(receipt['request'], 'r')
        return result['edits'][0]

    def test_only_model_expressions_are_appended_to_the_original_dictionary(self):
        edit = self.propose({'boxes': 'count // 3', 'extra': 'count % 3'})
        self.assertEqual(self.failed['a.py'].count(edit['old']), 1)
        source = self.failed['a.py'].replace(edit['old'], edit['new'])
        expected = 'def report(count: int):\n    return {"prior": count, "origin": "receipt", "boxes": count // 3, "extra": count % 3}\n'
        self.assertEqual(ast.dump(ast.parse(source)), ast.dump(ast.parse(expected)))

    def test_unknown_names_statements_partial_and_duplicate_prior_fields_are_rejected(self):
        for output in ({'boxes':'missing','extra':'1'}, {'boxes':'f(count)','extra':'0'},
                       {'boxes':'1, "prior": 2','extra':'0'}, {'boxes':'count'},
                       {'boxes':'count','extra':'0','prior':'3'}, {'boxes':'count.__class__','extra':'0'}):
            with self.subTest(output=output), self.assertRaises(development.RepairPatchError):
                self.propose(output)

    def test_approval_and_unambiguous_scope_required(self):
        self.assertEqual(record_fields.targets({"status": "approved"}), {})
        self.assertIsNone(record_fields.propose(self.model, {"repository": "a"}, "b"*40,
                                               self.failed, self.original, record_fields.targets(self.plan)["a"]))
        self.assertEqual(record_fields.targets({**self.plan, 'status':'draft'}), {})
        self.plan['clauses'][0]['repos'].append('b')
        self.assertEqual(record_fields.targets(self.plan), {})
        target = ('a.py', 'report', ['prior', 'other'])
        self.assertIsNone(record_fields.propose(self.model,self.scope,'b'*40,self.failed,self.original,target))
        self.assertIsNone(record_fields.propose({**self.model,'provider':'chat'},self.scope,'b'*40,self.failed,
                                               self.original, ('a.py','report',['boxes','extra'])))

    def test_three_way_labels_are_chosen_by_the_model_and_checked_against_the_clause(self):
        source = "正数、负数、零三种。kind 使用 up、down、idle 分别标识。"
        labels = record_fields.signed_labels(source, ['kind', 'change'])
        self.assertEqual(labels, {'kind': ['up','down','idle']})
        choice = {'positive': 'down', 'negative': 'up', 'zero': 'idle'}
        expr = record_fields.signed_expression(choice, labels['kind'], 'value')
        self.assertEqual(expr, "'down' if value > 0 else 'up' if value < 0 else 'idle'")
        with self.assertRaises(ValueError):
            record_fields.signed_expression({**choice,'positive':'invalid'}, labels['kind'], 'value')
        self.assertFalse(record_fields.signed_labels('kind 使用 up、down、idle 分别标识。', ['kind']))

    def test_numeric_contract_collects_a_model_expression_for_each_field(self):
        self.scope["source"] = "正数、负数、零均按每包三件拆分。"
        self.propose({"boxes": {"direction": "保持原符号", "expression": "count // 3"},
                      "extra": {"direction": "保持原符号", "expression": "count % 3"}})

    def test_failure_cases_preserve_expected_values_and_exclude_unrelated_fields(self):
        report = "mismatch (repository, count, field, actual, expected): " + repr([
            ("a", 8, "boxes", "8", 3), ("b", 8, "boxes", 1, 4), ("a", 8, "prior", "x", "y")])
        self.assertEqual(record_fields.examples(report, 'a', ['boxes'], 'count'),
                         {'boxes': [{'count': 8, 'actual': '8', 'expected': 3}]})
        self.assertFalse(record_fields.examples("not a receipt", 'a', ['boxes'], 'count'))

    def test_second_repair_preserves_other_candidate_fields_and_reissues_only_failed_one(self):
        self.failed = {'a.py': self.original['a.py'].replace('}', ', "boxes": count, "extra": count % 3}')}
        self.scope['source'] = "正数、负数、零均按每包三件拆分。"
        self.scope['repair'] = {'attempt': 2, 'focus': "boxes count mismatch (repository, count, field, actual, expected): "
                                + repr([("a", 8, "boxes", "8", 2)])}
        edit = self.propose({'boxes': 'count // 3'})
        self.assertIn('"extra": count % 3', edit['new'])
