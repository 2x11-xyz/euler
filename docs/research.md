# Research

Split a question across agents, then trace the answer back to each finding, including the explanations they ruled out.

To explore a finished investigation without signing in, [verify the sample run](#verify-a-run-offline).

## Run a live study

[Sign in with ChatGPT](../README.md#getting-started), set any supported provider API key, or configure a local server (`./euler providers`). For `openai/*`, a ChatGPT login takes precedence over `OPENAI_API_KEY`. Live studies send your inputs to the selected provider (pinned in the journal, including the normalized base URL for local/custom endpoints) and spend that provider's quota or billing. Remove secrets first; Euler catches only some credential formats.

Save this as `study.json` in a private directory. Euler writes its journal there too.
The examples use `./euler` from the extracted folder. If you work elsewhere, use the absolute path to the binary.

```json
{
  "goal": "Explain conversion and check data quality",
  "tasks": ["Calculate conversion", "Check for duplicate visits"],
  "evidence": "200 visits, 200 distinct IDs, 100 conversions",
  "concurrency": 2
}
```

Run the investigation:

```sh
./euler run study.json
```

One worker calculates conversion (100 of 200 visits, or 50%). The other checks for duplicate visits.
Each gets the shared evidence and its own task, with no project files, tools or sibling findings.
The parent gets the goal and both findings, not the raw data. It must cite both, including the rejected duplicate hypothesis.

Euler prints the report and saves a private `euler-<timestamp>.jsonl` journal in the current directory.
It records the inputs, [model and reasoning effort](coding.md#choose-a-model), decisions and any provider traces.
Provider summaries are separate from the agent’s stated reasons. Opaque items stay in the journal, out of the report and the parent’s input.

If `./euler login` can’t open your browser, open the printed link on the same machine.
Euler stores [ChatGPT credentials](https://developers.openai.com/siwc/token-sharing-open-source/) under `~/.local/share/euler/chatgpt/`. Run `./euler logout` to disconnect.

## Verify a run offline

From the extracted archive or a built checkout, replay the sample with no account or network connection:

```sh
./euler verify examples/visits.jsonl
```

B leads 73% to 27% overall, but A leads in both the morning and the evening. Why?

- All 200 visit IDs are distinct. That rules out duplicate IDs, not returning visitors.
- B received more morning traffic, when both groups converted at higher rates.
- Give each period equal weight and A leads 55% to 45%.

The report ends with:

```text
Verified 12 events and their citation visibility.
```

Use `./euler verify JOURNAL.jsonl --decisions` to omit provider traces from a completed research report (journals up to 4 MiB). Verification checks that every decision cites evidence available to that agent at the time; it does not establish that a claim is true or that the file is authentic.

To rerun this study live, use `examples/visits.json` from the source checkout (not included in the release archive, and not the `.jsonl` journal). After configuring a provider, `./euler run examples/visits.json` sends the synthetic data to that provider for four independent worker calls across two slots plus one synthesis call, using quota or local inference.

## Resume an interrupted run

Always pass the journal path printed by `run`, not the input spec. Only resume private journals you trust, because resuming sends their pinned inputs to the provider (and endpoint, for local/custom providers) recorded in the journal.

```sh
./euler status JOURNAL.jsonl
./euler resume JOURNAL.jsonl
```

- `status` runs offline; if another process holds the journal, it shows a provisional snapshot.
- `resume` acquires an exclusive lock, never reruns completed workers, and prints the report if the run already finished.
- `run` always starts a new investigation. Plain `rpc JOURNAL` is offline; `--live` and `--code` enable requests that can spend quota.

Before each model call, Euler syncs a numbered attempt to disk. An attempt without a recorded decision may already have used quota or API billing if the process stopped mid-call. Confirm old workers have stopped; if you accept the risk of repeat charges, run:

```sh
./euler resume JOURNAL.jsonl --retry-uncertain
```

Each retry creates a new attempt for the same assignment, and earlier attempts remain in the journal.

- **Automatic in-budget retries (non-delegating only):** If a non-delegating worker or synthesis call completes (`response.completed`) with a malformed or invalid answer, Euler records a `Rejected` (`invalid_answer`) entry with its known usage and automatically starts another paid attempt while `max_attempts` and journal capacity allow.
- **No automatic retries for uncertain or rejected calls:** Interrupted/uncertain calls, post-completion stream/worker crashes, settled refusals (`refused`), definitive pre-execution failures (`authorization`, `usage_limit`, `client_rejected`, `preflight_error`), and delegated runs are never retried automatically. Definitive pre-execution failures can be resumed without `--retry-uncertain`; uncertain attempts always require explicit consent.

### Limit attempts

`max_attempts` caps launches, including retries and synthesis. For `n` tasks the default is `n + 1 + min(concurrency, n)`. Four tasks with two slots allow seven launches. Every launch counts even if the worker fails to start. If a restart cannot finish remaining calls and synthesis within the remaining budget, Euler records a stop instead of spending more. This bounds launches, not tokens, provider-side requests, or dollars; monetary caps are not accepted.

`verify` requires a completed run. Euler refuses to resume journals with missing evidence, a partial last line, incompatible provider settings or no attempt tracking.

## Delegate a check conditionally

Use `delegate` instead of `tasks` in `run` or RPC `start` to let a single parent decide whether a check is needed:

```json
{"goal":"Is this rate reliable?","evidence":"120 visits, 96 IDs, 12 conversions","delegate":{}}
```

The parent either answers directly (1 call) or asks one child to check a specific uncertainty and then answers (3 calls). There is no recursion. The child sees only its task and the original shared data; the returning parent cites the data, its request, and the child's finding. Instructions ask how the check affected the answer, though Euler verifies citations rather than the explanation. `verify` displays the request and reason; `results` returns only terminal findings.

Concurrency is fixed at `1`. `max_attempts` defaults to `4` (minimum `3`) so an interrupted initial call can still finish on the 3-call path. There are no automatic retries, and an unauthorized delegation request stops execution instead of launching a child.

### Optional spending rule

Replace the value of `delegate` with this object to price a specific check using the [decision model](decisions.md#compare-actions):

```json
{
  "policy": {
    "target": "Check whether repeated IDs invalidate the rate",
    "refs": [2],
    "identified": true,
    "rationale": "Illustrative audit accuracy, not measured",
    "ship_cost": 0,
    "experiment_cost": 5,
    "states": [
      {"probability_bp": 5000, "payoff": 100, "positive_bp": 8000},
      {"probability_bp": 5000, "payoff": -100, "positive_bp": 2000}
    ]
  }
}
```

Here `ship` means act on the analysis, `hold` means do not act, and `positive_bp` is the chance the check supports acting in each state. Price both the child call and the return call in payoff units. Information is worth `30` here: at `experiment_cost` `5`, the parent may request exactly `target`; at `30` (tie) or above, it may only answer directly. The journal records the rule, inputs, and verdict (`event` `3`), and only `experiment` grants permission. The model never sets prices, takes the business action, or updates probabilities. A second reading of the same data is not independent evidence; omit `policy` without calibrated assumptions.

For offline RPC delegation, call `submit` with `key`, `goal`, `concurrency: 1`, and `delegate: {}`, then `dispatch` with evidence. Only a `context` containing a top-level `delegate` offer accepts `decide` with `kind: "delegate"`, `terminal: false`, `claim` as the task (up to 1,024 bytes), `basis` as the reason, and `refs: [2]`. Call `dispatch` after each decision and cite every top-level input exactly once.

## Research RPC

### Supervise live agents (`--live`)

Launch `./euler rpc JOURNAL.jsonl --live` as a child process over stdin and stdout pipes, using one private journal per investigation. `--live` enables spending; opening a journal alone never launches a model. Send one newline-terminated JSON-RPC request per line, read each reply, and **keep stdin open** while agents work. In both live modes, a stalled stdout pipe stops the supervisor and its workers. Reconnect and check `status` before retrying, since a missing reply does not mean a request failed to commit.

```jsonl
{"jsonrpc":"2.0","id":1,"method":"start","params":{"goal":"Audit visits","tasks":["Check duplicates","Compute conversion"],"evidence":"200 visits, 200 distinct IDs, 100 conversions","concurrency":2}}
{"jsonrpc":"2.0","id":2,"method":"status"}
```

| Method | Behavior |
| --- | --- |
| `start` | Accepts the `run` spec on an empty journal, replies after saving plan and evidence, and progresses without more requests. A second `start` cannot duplicate work. |
| `status` | Poll `running`, `completed`, `workers`, `pending`, attempt counts, `outcome`, `exhausted` and `retry_token`. `failure` reports errors in this session only. |
| `event` | Read events by `params.id` from your last cursor + 1 through the new `status.cursor`. |
| `cancel` | Stops and reaps provider processes before replying. `EOF`, `SIGINT`, `SIGTERM`, and `SIGHUP` also stop the server and workers; recorded decisions survive, though remote charges may still apply. |
| `resume` | On a journal reopened with `--live`, call with no params for unattempted work or definitive pre-execution rejections. If `status.retry_token` is set, confirm old workers stopped and accept possible repeat charges before passing `params.retry_token` (valid only for that run and cursor). Never retries uncertain attempts, refusals, pre-execution failures, or delegated runs automatically, and runs no detached service; in non-delegating live runs, settled invalid answers may automatically retry within `max_attempts`. |
| `results` | After `outcome` is set, returns terminal decisions in task order, parent last, without provider traces. |
| `evaluate` | Takes a policy as `params` and returns the same JSON receipt as CLI `evaluate`. |

`status`, `results`, `evaluate`, `event`, and `context` also work offline (without `--live`) on private journals. Only `event` exposes raw provider artifacts; keep that access within the supervisor.

### Dispatch work offline (manual protocol)

To drive your own workers without calling OpenAI, run `./euler rpc` without `--live`. This example opens two worker calls and disconnects:

```sh
run=$(mktemp -d)
./euler rpc "$run/events.jsonl" <<'JSON'
{"jsonrpc":"2.0","id":1,"method":"submit","params":{"key":"trial","goal":"Audit visits","tasks":["Check duplicates","Compute conversion"],"concurrency":2}}
{"jsonrpc":"2.0","id":2,"method":"dispatch","params":{"evidence":"200 visits, 200 distinct IDs, 100 conversions"}}
JSON
```

`dispatch` returns `{"pending":[3,4],"outcome":null}`. These are **all open call IDs**, not jobs to launch again; one supervisor owns execution. Reconnect to the same journal to read a call's context and record a decision:

```sh
./euler rpc "$run/events.jsonl" <<'JSON'
{"jsonrpc":"2.0","id":3,"method":"dispatch"}
{"jsonrpc":"2.0","id":4,"method":"context","params":{"id":3}}
{"jsonrpc":"2.0","id":5,"method":"decide","params":{"call_id":3,"kind":"rejection","claim":"No duplicates","basis":"All IDs are distinct","refs":[2],"terminal":true}}
JSON
```

In the same shell, record the second worker’s decision. `dispatch` then opens call `7` for the parent (agent `0`). It sees the two findings, events `5` and `6`, and must cite both:

```sh
./euler rpc "$run/events.jsonl" <<'JSON'
{"jsonrpc":"2.0","id":6,"method":"context","params":{"id":4}}
{"jsonrpc":"2.0","id":7,"method":"decide","params":{"call_id":4,"kind":"conclusion","claim":"50% conversion","basis":"100 conversions in 200 visits","refs":[2],"terminal":true}}
{"jsonrpc":"2.0","id":8,"method":"dispatch"}
{"jsonrpc":"2.0","id":9,"method":"context","params":{"id":7}}
{"jsonrpc":"2.0","id":10,"method":"decide","params":{"call_id":7,"kind":"conclusion","claim":"Half the visits converted","basis":"100 of 200 visits converted and no visit IDs repeated","refs":[5,6],"terminal":true}}
{"jsonrpc":"2.0","id":11,"method":"dispatch"}
JSON
./euler verify "$run/events.jsonl"
```

The last `dispatch` returns an empty `pending` list and `outcome: 8`. In your client, call `dispatch` after each decision to fill open slots. Fetch each call’s `context` and give the worker only that input. Reconcile pending IDs with your own jobs before launching work.

For manual control instead of `dispatch`, follow `submit` with `observe` (`{"agent":1,"text":"200 visits"}`) and `snapshot` (`{"agent":1,"visible":[2]}`). Manual calls support nonterminal decisions and revisions; the two workflows cannot mix in one journal.

Run under a trusted supervisor in a private directory with pre-redacted inputs. `event` and `context` both take `{"id": n}`; never expose them directly to workers. Send one newline-terminated JSON-RPC request at a time. Request IDs correlate replies, event IDs start at `1`, and replies follow journal sync. An identical `submit` returns the original plan ID, a repeated `decide` is rejected, and a torn journal line stops recovery rather than guessing missing bytes.

## Limits

| Scope | Limit |
| --- | --- |
| Live concurrency | Default `1`, maximum `4` |
| Live worker timeout | 10 minutes per process |
| Live worker claim + basis | 1 KiB (so all 128 findings fit in the parent request) |
| Live response budgets | 512 KiB output metadata, 512 KiB retained trace (byte-bounded, not item-counted; oversized responses rejected, never truncated) |
| Live SSE streams | 1 MiB per line, 8 MiB per call |
| Plan and call inputs | 128 workers, 256 inputs per call, 1 KiB per task |
| Offline RPC text fields | 16 KiB each for shared evidence, each observation, claim + basis, and key + goal |
| Transport and journal | 1 MiB max request and journal line (replies may be larger); 8,192 events max (kept in memory during use) |

[Euler](../README.md) · [Decisions](decisions.md) · [Integrations](clients.md)
