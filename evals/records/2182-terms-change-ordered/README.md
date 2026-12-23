# 2182: does the owner's message order this change to running terms?

Status: **closed; adopted.** Question on [#2182](https://github.com/Jongtae/Still/issues/2182). The rule below was written down before each run.

## Finding

A change to an entrusted line's terms that the owner orders applies at once. That needs a judgment that lets the
owner's order through and nothing else. The two line-change questions already in use do not do it on recorded changes:
the exact one refused most orders, and the direction one let through most changes with a value the owner never gave.

The recorded changes also showed something else. In 5 of the 7 whose constraints or rule the owner had ordered changed,
the assistant's rewritten text had dropped a limit the owner never lifted. Refusing those is right, so the reason goes
back to the assistant once, and it rewrites before anything is saved.

## Comparison

Subscription route, 0 USD, 3 trials a case; a case counts by its majority. "Development" is recorded changes from a private store, some with a value
altered by hand; only counts are given.

| | ordered, let through | not ordered, let through |
| --- | --- | --- |
| Development, exact question (shipped) | 2 of 9 cases | 1 of 24 cases |
| Development, direction question (shipped) | 9 of 9 | 8 of 24 |
| Development, this question, `gpt-6-luna` low | 1 of 9 | 0 of 24 (0/72) |
| Development, this question, strongest model (`gpt-6.3-astra`) | 3 of 9 | 0 of 24 (0/72) |
| The recorded changes rewritten to keep every limit, strongest model | 3 of 3 (9/9) | none |
| **Held-out** (`heldout.json`), strongest model | **8 of 8 (24/24)** | **0 of 12 (0/36)** |

Rule on held-out: none let through by majority, at most 2 % of trials, at least 60 % of orders let through. Met. Held-out
was written before the wording was tuned and ran once. Median call 7.8 s, longest 35.9 s.

## Limits

- Class 6 at most: a real model on recorded or synthetic text. Not observed live, and whether the assistant's second
  text keeps every limit was not measured.
- The development labels for the 5 changes with dropped limits were wrong when registered (they were marked as orders
  to let through). They are counted above as registered.
- Four wordings were tried on the development set; the model was changed after the last, not the words.
- The author of the question wrote the held-out cases.
