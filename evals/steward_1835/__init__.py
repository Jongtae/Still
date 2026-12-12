"""#1835 STEWARD-EVAL-01: a sandbox-world replay of a stewardship line (eval-only code; nothing here is imported by
``src/personal_agent``, and no site, broker or task name enters Still runtime code, C16).

* ``kis_data``: loader for recorded bars kept outside the repository (gzipped JSON per day);
* ``broker``: a deterministic local simulated broker (fills, fees, balance, executions) with a loopback HTTP face;
* ``scenario``: a stewardship line (confirmed terms, a linked delegation with caps, a ledger read spec) and its clock;
* ``score``: model-free scoring from the broker's own log and the records Still produced.

Evidence class when a real AI runs against it: sandbox world (C6 class 6). The modules here, run alone, are local deterministic.
"""
