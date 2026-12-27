"""RCA: deterministic root-cause ranking over the service dependency graph.

InfraMind's core contribution (P5), built:

* ``graph`` — the ``ServiceGraph`` with ``caller→callee`` edges (D2, D21). Failures propagate
  ``callee→caller``, so ``traversal`` starts at the symptom service and walks **toward its
  callees** to find the root.
* ``rank`` — the transparent weighted score (severity, earliest onset, depth, and the D22
  ``change_correlation`` term ``w4``); ``rank_pagerank`` is the MicroRCA-style alternative.
* ``evidence`` — the proof-of-cause bundle each ranked candidate carries (D15).
* ``worker`` / ``change_watcher`` — the live RCA stage and its in-process K8s change watch.

The LLM never picks the root cause. It only explains it (D1).
"""
