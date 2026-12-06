"""Blinding, order, grading, decision and log parsing. No model is called: runs in well under a second."""
import json
import random
import re
import tempfile
import unittest
from pathlib import Path

import agent_eval as ae

EXAMPLE = Path(__file__).resolve().parent / 'examples' / 'summary'
CASES = [{'id': 'one', 'prompt': 'p1'}, {'id': 'two', 'prompt': 'p2'}]


class Plan(unittest.TestCase):
    def test_folder_names_do_not_reveal_the_arm(self):
        _, runs = ae.plan(CASES, 2, '/w', random.Random(1))
        names = [Path(r['workdir']).name for r in runs]
        self.assertEqual(len(set(names)), len(names))
        for r in runs:
            self.assertRegex(r['workdir'], r'^/w/[ab]/run-[0-9a-f]{8}$')
            self.assertNotRegex(r['workdir'], re.compile('control|candidate', re.I))

    def test_draw_puts_each_arm_under_both_letters(self):
        seen = {tuple(sorted(ae.plan(CASES, 1, '/w', random.Random(s))[0].items())) for s in range(20)}
        self.assertEqual(seen, {(('candidate', 'a'), ('control', 'b')), (('candidate', 'b'), ('control', 'a'))})

    def test_order_alternates_between_attempts(self):
        _, runs = ae.plan(CASES[:1], 4, '/w', random.Random(3))
        firsts = [runs[i]['arm'] for i in range(0, len(runs), 2)]
        self.assertEqual(firsts, ['control', 'candidate', 'control', 'candidate'])
        self.assertEqual([r['attempt'] for r in runs], [1, 1, 2, 2, 3, 3, 4, 4])


class Grading(unittest.TestCase):
    W = {'exists': 3, 'short': 1}

    def test_weights_and_unmeasured_counts_half(self):
        self.assertEqual(ae.grade({'exists': True, 'short': True}, self.W), 10.0)
        self.assertEqual(ae.grade({'exists': True, 'short': False}, self.W), 7.5)
        self.assertEqual(ae.grade({'exists': None, 'short': False}, self.W), 3.75)
        self.assertEqual(ae.grade({}, self.W), 5.0)

    def test_criterion_without_weight_is_an_error(self):
        with self.assertRaises(ValueError):
            ae.grade({'typo': True}, self.W)

    def test_summary_rates_ignore_unmeasured(self):
        rows = [{'criteria': {'a': True, 'b': None}, 'grade': 10, 'minutes': 2, 'denied': 1, 'exit': 0},
                {'criteria': {'a': False, 'b': True}, 'grade': 4, 'minutes': 4, 'denied': 0, 'exit': 'timeout'}]
        s = ae.summarize(rows)
        self.assertEqual((s['grade'], s['minutes'], s['denied'], s['ok']), (7, 3, 1, 1))
        self.assertEqual(s['criteria'], {'a': 0.5, 'b': 1.0})


class Decision(unittest.TestCase):
    def arm(self, grade, **criteria):
        return {'grade': grade, 'criteria': criteria}

    def test_adopt_when_better_and_nothing_worse(self):
        self.assertEqual(ae.decide(self.arm(8, a=0.5), self.arm(9, a=0.5))[0], 'adopt')

    def test_keep_when_one_criterion_gets_worse(self):
        verdict, reasons = ae.decide(self.arm(8, a=0.5, b=1.0), self.arm(9.5, a=1.0, b=0.75))
        self.assertEqual(verdict, 'keep control')
        self.assertIn('"b" got worse', reasons[0])

    def test_keep_when_mean_does_not_go_up_enough(self):
        self.assertEqual(ae.decide(self.arm(8, a=1.0), self.arm(8, a=1.0))[0], 'keep control')
        self.assertEqual(ae.decide(self.arm(8, a=1.0), self.arm(8.2, a=1.0), min_gain=0.25)[0], 'keep control')


class Stream(unittest.TestCase):
    def test_reads_result_denials_and_bash(self):
        lines = [
            'not json',
            json.dumps({'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'ls -la'}},
                {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'x'}},
                {'type': 'text', 'text': 'hi'}]}}),
            json.dumps({'type': 'result', 'result': 'done', 'num_turns': 7, 'total_cost_usd': 0.12,
                        'is_error': False, 'permission_denials': [{'tool_name': 'Bash'}, {'tool_name': 'Write'}]}),
        ]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'log.jsonl'
            p.write_text('\n'.join(lines), encoding='utf-8')
            out = ae.parse_stream(p)
        self.assertEqual((out['result'], out['turns'], out['cost_usd'], out['denied']), ('done', 7, 0.12, 2))
        self.assertEqual(out['bash'], ['ls -la'])

    def test_missing_log_is_empty(self):
        self.assertEqual(ae.parse_stream('/nonexistent/log.jsonl')['denied'], 0)


class EndToEnd(unittest.TestCase):
    """A fake agent writes a better file under the candidate's instructions: the tool must find and adopt it."""

    def test_fake_agent_run(self):
        def fake_runner(prompt, instructions, workdir, log_path, cfg):
            words = 5 if 'short' in instructions else 50
            (Path(workdir) / 'OUT.md').write_text('# t\n' + 'w ' * words, encoding='utf-8')
            return ae.dry_run(prompt, instructions, workdir, log_path, cfg)

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'control.md').write_text('Write OUT.md.', encoding='utf-8')
            (d / 'candidate.md').write_text('Write OUT.md, short.', encoding='utf-8')
            (d / 'case').mkdir()
            (d / 'case' / 'input.txt').write_text('text', encoding='utf-8')
            (d / 'scorer.py').write_text(
                'from pathlib import Path\nWEIGHTS = {"exists": 2, "short": 1}\n'
                'def score(w):\n    p = Path(w) / "OUT.md"\n'
                '    return {"exists": p.is_file(), "short": len(p.read_text().split()) <= 20 if p.is_file() else None}\n',
                encoding='utf-8')
            (d / 'eval.json').write_text(json.dumps({'control': 'control.md', 'candidate': 'candidate.md',
                                                     'scorer': 'scorer.py',
                                                     'cases': [{'id': 'c1', 'prompt': 'go', 'files': 'case'}]}))
            cfg = ae.load_eval(d)
            meta = ae.execute(cfg, d / 'run', 2, fake_runner, random.Random(0), work_root=d / 'work')
            self.assertEqual(len(meta['runs']), 4)
            self.assertTrue(all((Path(r['workdir']) / 'input.txt').is_file() for r in meta['runs']))
            self.assertFalse(any((Path(r['workdir']) / 'run.json').exists() for r in meta['runs']))
            verdict, _ = ae.report(d / 'run')
            self.assertEqual(verdict, 'adopt')
            self.assertIn('## Decision: adopt', (d / 'run' / 'RESULT.md').read_text())

    def test_example_runs_dry(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ae.main(['run', str(EXAMPLE), '--dry-run', '--seed', '1', '--out', d,
                                      '--workdirs', str(Path(d) / 'work')]), 0)
            self.assertIn('## Decision: keep control', (Path(d) / 'RESULT.md').read_text())



class ExampleScorer(unittest.TestCase):
    def setUp(self):
        self.scorer = ae.load_scorer(EXAMPLE / 'scorer.py')
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / 'notes.txt').write_text('input', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_good_summary_gets_ten(self):
        (self.dir / 'SUMMARY.md').write_text('# Sync\n\n- Launch moves.\n- Support up.\n- Hiring.\n', encoding='utf-8')
        self.assertEqual(ae.grade(self.scorer.score(self.dir), self.scorer.WEIGHTS), 10.0)

    def test_long_summary_and_extra_file_fail_their_criteria(self):
        (self.dir / 'SUMMARY.md').write_text('Summary\n' + 'word ' * 90, encoding='utf-8')
        (self.dir / 'draft.md').write_text('x', encoding='utf-8')
        c = self.scorer.score(self.dir)
        self.assertEqual({k for k, v in c.items() if not v},
                         {'title_line', 'three_bullets', 'under_80_words', 'no_extra_files'})


if __name__ == '__main__':
    unittest.main()
