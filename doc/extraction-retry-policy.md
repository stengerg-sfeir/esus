# Extraction retry policy — fresh-server retry

## Decision

When a prompt fails extraction or validation, the preferred recovery is:

1. keep the failed run directory;
2. restart `llama-server` cleanly and wait for a healthy server;
3. rerun **that prompt only** from scratch on the fresh server;
4. compare the normalized documents and re-run the probe.

At most **two attempts** are made for one prompt. If the same failure returns,
it is treated as deterministic and stops the retry loop.

Perplexity-based retry ordering is **not** the default. Perplexity remains a
possible diagnostic metric, not a retry trigger.

## Why

Perplexity measures how predictable text is to the model. It does not measure
whether an extraction is correct:

- a high-perplexity prompt may simply be unusual;
- a low-perplexity extraction can be confidently wrong;
- grammar-constrained JSON can look highly probable even when it omits a
  method, field or entity.

Extraction also runs at temperature 0 with a fixed seed. Reordering independent
prompts does not change what each prompt produces. Rerunning the most
perplexing prompt first changes when a failure is seen, not whether it exists.

A clean server restart is different: it removes process/KV-cache state and
tests whether the failure was:

- a long-run server or cache problem;
- a transient server failure;
- a GPU-arithmetic variation that produced a different sample;
- or a genuinely deterministic extraction defect.

The restart is therefore a **clean-state re-roll**, not a quality fix. A
different result still has to pass the probe and acceptance gates.

## Trigger the fresh-server retry for

Infrastructure-shaped failures:

- timeout or server error;
- truncated output;
- malformed JSON after the normal in-pipeline retry;
- missing documents after a step that reported success;
- failure only on the last prompt of a long batch;
- different results between otherwise identical runs.

Do **not** use it first for semantic failures:

- missing commands, methods, entities, repositories or operations;
- probe blockers or coverage gaps;
- contract/shape mismatches;
- missing required fields.

Those are normally deterministic. Run the deterministic repairs and sidecar
review first. If the defect remains, it needs an extractor/generator change,
not another server restart.

## Procedure

### 1. Preserve the failure

Do not overwrite the failed directory. Keep its documents, `run.log`,
`metrics.json` and probe output as the baseline for comparison.

### 2. Restart the server

Stop the existing `llama-server`, start a new one, and wait for:

```text
GET /health -> {"status":"ok"}
```

Do not start the retry while the old server is still shutting down or while a
validation runner holds the output lock.

### 3. Rerun only the failed prompt

Use a new run id and select the failed prompt:

```bash
python3 scripts/run_validation.py \
  --prompts prompts/validation \
  --prompts prompts/initial \
  --out out/validation/runs \
  --run-id retry-<timestamp> \
  --only <prompt_name> \
  --model server
```

If several prompts failed, restart once and rerun all failed prompts against
that same fresh server. Do not restart the server separately for every prompt.

### 4. Compare and validate

Normalize the documents and compare them with the failed attempt:

- models, errors, services, repositories, adapters and commands;
- generated artifacts, if the failure reached generation;
- probe blockers and acceptance checks.

A retry is accepted only when it passes the same gate as the original run.

### 5. Stop on a repeated failure

If the fresh-server retry produces the same failure:

- stop retrying that prompt;
- classify it as deterministic;
- repair it deterministically or report the required extractor/generator fix.

If the retry produces a different but still failing result:

- inspect the difference before another attempt;
- do not blindly rerun a third time.

## Attempt budget

- Normal in-pipeline retry: existing JSON/truncation retry.
- Fresh-server prompt retry: one.
- Total attempts for one prompt: at most two.

## Observability

Record for every retry:

- original and retry run ids;
- server start time and health result;
- prompt name and failure class;
- whether normalized documents changed;
- probe blockers and acceptance result;
- retry count and final disposition.

Future optional metrics, useful for analysis but not for gating:

- prompt NLL/perplexity;
- generated-token NLL/perplexity;
- truncation and token budget;
- repairs applied and sidecars recreated;
- probe/checker findings.

These metrics can show whether high uncertainty correlates with failure, but
they should not replace the retry decision above.

## Relationship to step-level retries

The full-prompt retry is the simple recovery path. If it proves too expensive,
the same policy can later be narrowed to the earliest failing step with
`--from-step`, on a fresh server. The decision rule stays the same:

- retry only the failed unit;
- change the clean server state;
- validate the result;
- stop after a repeated failure.
