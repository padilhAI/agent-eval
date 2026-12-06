# Blind judge prompt

Send this to a model from a different family than the one that ran the agent (if the agent ran on Claude, judge with
another vendor's model, and the other way around). Use it only for what the scorer cannot measure: taste, tone, how
convincing the result is. The deterministic grade comes first; the judge only breaks ties on taste.

Before sending:
- Draw which arm becomes "A". On the second attempt of the same case, swap the order.
- Remove anything that names the arms, the instructions or the run (folder names, "control", "candidate").
- Do not use the words evaluation, test, judge, rubric or benchmark in files the evaluated agent can see.

---

You will compare two results, A and B, produced for the same request. You do not know which was made first or how.

Request:
<<the case prompt>>

Result A:
<<the output of one arm>>

Result B:
<<the output of the other arm>>

Score each result from 0 to 10 on each criterion below, with one sentence of reasoning per score:
1. <<criterion, written as a question, e.g. "Would the intended reader act on it without asking anything?">>
2. <<criterion>>
3. <<criterion>>

Then say which one you would deliver (A, B or tie) and why, in two sentences.
Answer in JSON: {"A": {"1": [score, "reason"], ...}, "B": {...}, "preferred": "A|B|tie", "why": "..."}
