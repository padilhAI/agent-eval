<h1><img src="docs/banner.png" alt="agent-eval: changed a prompt, skill or CLAUDE.md? Prove it is better before you adopt it. Control against candidate, graded by a scorer you write."></h1>

Unit tests for agent instructions. Before you change the prompt, skill or `CLAUDE.md` an agent runs on, run the
current version (control) and the new one (candidate) on the same fixed cases, grade both with checks you write, and
adopt the change only if it wins without making anything worse.

The idea comes from treating evals as the unit tests of an agent, as [Lauren Tan](https://github.com/poteto) argues.
I use it to decide changes to a video editing agent that runs for 15 to 20 minutes per case. The first real run also
caught a bug in my own scorer (it failed clips that correctly dropped a trailing filler word), so the scorer has
tests too.

## How a run works

![Flow: fixed cases run with the control and the candidate instructions in Claude Code, your scorer grades both, RESULT.md compares them. Adopt if the mean goes up and no criterion gets worse; otherwise reject.](docs/how-it-works.png)

1. Every case is copied into a folder with a neutral name (`a/run-3f9c01ab`). The arms are drawn as `a` and `b`, so
   neither the agent nor you, reading the logs, can tell which is which.
2. Each arm runs `claude -p` with its instructions appended to the system prompt, `k` times per case. Who goes first
   alternates between attempts, so a slow afternoon or a cache warm-up does not favor one arm.
3. Your scorer grades each folder with yes/no criteria and weights, from 0 to 10.
4. `RESULT.md` shows the mean grade, the pass rate of every criterion, minutes per run, denied permissions and the
   decision.

**Decision rule:** adopt only if the mean grade goes up and no criterion passes less often. A higher mean with one
worse criterion means the change traded something away; find out what before adopting it.

## Try it in one minute

Python 3.9+, standard library only.

```bash
python3 agent_eval.py run examples/summary --dry-run   # no model call: checks folders, scorer and report
python3 agent_eval.py run examples/summary             # real run: 2 cases x 2 attempts x 2 arms with Claude Code
python3 agent_eval.py report examples/summary/runs/<date-time>   # grade a finished run again
python3 -m unittest -v test_agent_eval                 # 15 tests, no model needed
```

The example compares a one-line summarizer prompt with one that asks for a title, three bullets and under 80 words.

A real run on 6 Dec 2026 (Claude Code with Haiku, 8 sessions, 1 min 49 s):

| | control | candidate |
|---|---|---|
| mean grade (0-10) | 6.00 | 9.50 |
| three_bullets | 0% | 100% |
| under_80_words | 0% | 75% |
| other criteria | 100% | 100% |

Decision: **adopt**. The candidate went up and no criterion got worse.

## Write your own eval

A folder with `eval.json`, the two instruction files, a scorer and one folder of input files per case:

```json
{
  "control": "control.md",
  "candidate": "candidate.md",
  "scorer": "scorer.py",
  "k": 2,
  "timeout_min": 30,
  "permission_mode": "acceptEdits",
  "claude_args": ["--model", "sonnet"],
  "cases": [{"id": "meeting", "files": "cases/meeting", "prompt": "Summarize the text file in this folder."}]
}
```

The scorer is a Python file with `WEIGHTS` and `score(workdir)`:

```python
WEIGHTS = {'summary_exists': 3, 'under_80_words': 2}

def score(workdir):
    ...
    return {'summary_exists': True, 'under_80_words': False}   # None = could not measure (counts half)
```

Only grade what can be checked without opinion: a file exists, a format holds, a limit is respected, nothing outside
the task was touched. For taste (tone, how convincing it is), use `templates/judge-prompt.md` with a model from another
family, blind and with the A/B order swapped, and only after the deterministic grade.

Write the hypothesis before running ("the new rule takes `under_80_words` from 50% to 100% without lowering the
rest"), and read the tool calls in `logs/` before adopting: a better grade can come from luck.

## Cost

The tool itself costs nothing. The agent runs are the cost: `cases x k x 2` full agent sessions on your Claude Code
plan or API key. Start with `--dry-run`, then a cheap model and `k=1`, before a full run.

## License

MIT
