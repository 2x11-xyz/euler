# Euler

> [!WARNING]
> **Breaking change: this replaces Rust Euler.** Versioning starts over at
> **v0.1.0-alpha.1**. The name and repository are the same; the runtime is new.
> The old CLI, configuration, login, sessions, extension SDK and sandbox
> profiles do **not** carry over. There is no automatic migration.
> Approved commands run as your user **without a sandbox**. Use trusted projects only.

**Already using Rust Euler?** Keep your installed binary. The
[original documentation and source](https://github.com/2x11-xyz/euler/tree/rust-final)
and [Rust v0.1.7 downloads](https://github.com/2x11-xyz/euler/releases/tag/v0.1.7)
are still available. To try the alpha alongside it, extract it into a separate
folder and run `./euler` there. Don't replace `euler` on your `PATH` or point
existing automation at the new executable.

A headless, programmable research agent runtime in Blood. **Can an independent
researcher reconstruct why the agents disagreed, including what they ruled out,
without asking any of them to explain themselves afterward?**

## Try it

**[Linux ARM64 preview](https://github.com/2x11-xyz/euler/releases/tag/v0.1.0-alpha.1).** From the extracted `euler-v0.1.0-alpha.1-linux-arm64` directory:

```sh
./euler verify examples/visits.jsonl
```

No compiler, account, keys or service needed. From a source checkout with
Blood 0.0.26 and Clang, use `blood run -- verify examples/visits.jsonl` instead.

Why did B win overall when A won both morning and evening? Follow the four
findings to the parent decision. Different traffic mixes explain the reversal.
The rejected explanation matters too: all 200 visit IDs were distinct.

`verify` checks the history and citation links, not the truth of claims or
the authenticity of the file. The example above is a recorded trace.

**Preview limits:** Live research bounds model launches across workers,
retries and synthesis, **not tokens or dollars**. Don't use it when you need
a hard spending cap. Coding commands run as your user, without a sandbox.

Next: [Run live research](#run-live) · [Work on a project](#work-on-a-project) ·
[Recover a run](#continue-interrupted-research) · [Build the preview](#build-the-preview)

## Stream one text reply

With `OPENAI_API_KEY` supplied by your service environment, run the same
binary once per request. This uses OpenAI API quota, **not** `euler login`.

```sh
printf '%s\n' '{"instructions":"Be brief.","input":"What is a story arc?"}' | ./euler --stream
```

Send one JSON object (up to 1 MiB) and close stdin. Only `input` is required.
Optional fields: `instructions`, `model` (default `gpt-6.3-astra`), `thinking`
(default `low`), `max_output_tokens` (16–16384, default 4096). The caller owns
conversation history and must authorize the context it sends.

For simple replies, `--stream` also accepts `"thinking":"none"` to skip
reasoning on supported models such as `gpt-5.4-mini`. Unsupported requests
fail without a fallback. Coding and research keep their usual effort levels.

Read newline-delimited JSON from stdout. Display `{"delta":"..."}` fragments
as provisional text. Accept the answer only on a final `{"usage":...}` record
**and** exit 0. Usage reports input and output tokens and cached input when
available. A nonzero exit or signal means discard the partial answer; missing
usage means unknown cost, not zero. To cancel, terminate the process (SIGTERM)
and wait for it. This closes the connection, not necessarily provider billing.

One Responses request, `store:false`, no tools, retries, fallback, workspace
or Euler journal. Treat stdout as private. OpenAI's retention policies still
apply. Keep keys out of prompts and command lines. Test without quota using
`python3 tests/stream.py` after building the [test host](#continue-interrupted-research).

## Work on a project

Use the preview binary or build one with `blood build -o ./euler`.
Sign in once with `./euler login`. From a **trusted project directory** on
Linux, start the agent:

```sh
/path/to/euler
```

Type one task and press Enter. After the answer, type a follow-up in the
same session or press Enter to exit. Each prompt uses ChatGPT quota. Empty
input or Ctrl-D at the task prompt exits without starting another turn.
Wait for each prompt: queued input is discarded. For long or multiline
tasks, pass a quoted prompt instead.

With no login or without a terminal on all three streams, `euler` by itself
just shows the getting-started guide. To run one task and exit:

```sh
/path/to/euler "Find the cause of the failing test, fix it, and verify the fix."
```

Terminal answers preserve line breaks. Redirected answers remain one
JSON string per line. Approval requests and the journal path go to stderr.

To change the model or reasoning effort for one run:

```sh
euler models
euler --model gpt-6.2-sol --thinking low "Explain how this project handles retries"
```

`models` lists visible GPT models for your ChatGPT login. Use an ID from the
list, optionally prefixed with `openai/`. Defaults: `gpt-6.3-astra` and `high`.
`--thinking` requests `low`, `medium`, `high` or `xhigh` effort, not a token cap.
Availability depends on the model and account. Euler never substitutes a
fallback. Either setting can be omitted.

For coding or research RPC, include `model` and `thinking` in `start`, e.g.
`{"prompt":"Explain this project","model":"gpt-6.2-sol","thinking":"low"}`.
Research `run` accepts the same fields in its JSON spec. The selection applies
to every worker, synthesis and retry. Resume uses the saved selection; start
a new journal to change it. Decision models use the separate `classify` path.

Euler can search and read project files without asking. The prompt, selected
text and command output go to OpenAI. Keep sensitive data out of the project;
filters for hidden files, links and common secrets are not a security boundary.
Source may contain a double-quoted credential prefix by itself. A following
token inside the quotes still blocks the file, even in tests.
Search is literal; reads return a bounded preview. Each model call produces
one action or a final answer, with a stated reason. When an edit alone
completes the task, Euler can return its answer after the write succeeds
without another model call. Denied, failed or uncertain edits never release
that answer. Ask for a test run when you want verification before completion.

Review each proposed replacement or command. Type the displayed code to
approve it once, or Enter to deny it. Edits replace exact matches in one file or create
a new file. Agents can edit different files in one directory at the same time.
A locked or changed target is refused rather than overwritten. Euler refuses replacements
of read-only files and replacements that would change owner or group, or involve
ACLs or extended attributes. **Commands are not sandboxed**:
they run as your user with a minimal environment (bare programs resolve in
`/usr/bin`), no interactive input, a
60-second deadline and 16 KiB output limit. Review code a command may execute.

A private journal under `~/.local/share/euler/runs/` records the decisions,
observations and approvals. Use `euler status JOURNAL` and `euler resume JOURNAL`
in the original directory. A noninteractive CLI pauses at approval. If a write
or command was interrupted, inspect the workspace and any still-running processes,
then supply your observation on resume. Euler never replays an approved action
on restart. A lost model result separately requires `--retry-uncertain`.

### Ask a follow-up

After an answer, use the printed journal path from the same project directory:

```sh
euler resume JOURNAL "Now add a regression test for that fix."
```

Plain `euler resume JOURNAL` prints the last completed answer without
spending quota, or continues an unfinished turn. A new prompt requires a
completed turn. It keeps the model and reasoning effort. Each explicit prompt
allows **20 model calls**, including retries. Reopening doesn't renew the limit.
Status reports both turn and lifetime calls. The journal keeps the full record;
if a model request would reach 256 KiB, it keeps the initial goal, current
prompt and newest complete actions with their outcomes, marking the gap.

The model sees previous prompts, answers, proposed actions and observations,
not approval tokens or provider traces. Earlier file contents may be stale.
Each new edit or command still requires its own approval.

### Run coding tasks from Python

From the checkout (or with it on `PYTHONPATH`), use Python 3.10+ and the
built binary. No packages or background service required.

```python
from integrations import euler

results = euler.run(
    tasks=["Explain the data model", "Find missing tests", "Review error handling"],
    concurrency=2,
    model="gpt-6.3-astra",
    thinking="high",
)
for result in results:
    print(result["state"], result["journal"], result.get("answer"))
```

Results follow input order. Each prompt starts a **new** agent with its own
quota usage, history and journal. Concurrency defaults to 1 (maximum 4).
All tasks share the working directory (override with `cwd=`) and can see
changes on disk. There is no shared conversation or automatic synthesis.

By default, edits and commands pause at `approval` and free the slot. Pass
`approve=` a callback taking the zero-based task index and exact proposed
action. Return `True` to authorize once, `False` to deny or `None` to pause.
Decisions run serially. **Commands are unsandboxed.** A `threading.Event`
passed as `cancel=` stops active work when set. Unstarted tasks return
`cancelled` without a journal. Setup or start rejection returns `failed`.
A lost reply or interrupted action can return `unknown` even if a change
landed. Inspect the journal before taking action. Nothing retries automatically.

Use `euler resume JOURNAL` from the same workspace to continue one task.
For programmatic recovery, reopen its journal and use the methods below:

```python
with euler.Session(results[0]["journal"]) as agent:
    status = agent.call("status")
    if status["state"] == "approval":
        print({k: v for k, v in status["proposal"].items() if k != "on_success"})
```

Keep the session open while work runs. Reopening alone never spends quota.
Batch results omit permission tokens; request the current one from `status`.
Run `python3 tests/batch.py` after building the test host for offline checks.

### Coding clients

Use `euler rpc JOURNAL --code` from the project root with a private journal
outside the workspace. Use dedicated stdin and stdout pipes, keep stdin open
and read each reply promptly. Send one JSON-RPC request per line:

```jsonl
{"jsonrpc":"2.0","id":1,"method":"start","params":{"prompt":"Explain how tests are run"}}
{"jsonrpc":"2.0","id":2,"method":"status"}
```

Poll `status`; fetch `event` by ID through `cursor`. At `approval` display the
exact action (omit the conditional `on_success` message) and pass the returned
`token` to `approve` or `deny`. Both continue
the run. `cancel` stops active work. Reopen and call `resume` from `ready`.
For `unknown` with a proposal, `resolve` takes the current token and a human
`output` describing the outcome. Without a proposal, `resume` with that token
permits a new paid model attempt. At `complete` read `results`. Opening a journal
alone never starts work. Use `verify` to audit a completed run offline.

When an in-flight coding call or approved command stops, `euler status JOURNAL`
and RPC `status.stop_reason` report the observed cause, such as `timeout`,
`usage_limit`, `invalid_action`, `command_output_limit` or `cancelled`. The
`Stopped` event survives restart and appears in `verify` after recovery.
It records a category and any settled numeric usage, not a provider response,
and never authorizes a retry. `transport_error` indicates a connection or I/O
failure; `framing_error` indicates a broken or oversized stream or line;
`parse_error` means malformed JSON; `validation_error` means a protocol or
validation failure. `output_limit` means response metadata or the retained
trace exceeded its byte budget.
A hard kill can leave only the pending call or action, with no known cause.
A nearly full older journal prioritizes room for recovery over diagnostics.

An edit can replace up to 16 snippets in one existing file with one approval.
Display the first `before`/`after` pair and every pair in the optional `more` array.
All matches must be unique and non-overlapping in the original file. If any
match fails or the file changes before approval, none of the edits are applied.

An edit proposal can include `on_success`. Treat it as conditional: display the
answer only when `status` is `complete`. In that case the final event can be a
`Result` with an `answer` instead of a separate finish proposal. `results` returns
the same finish format either way.

For a longer headless assignment, opt in on the initial `start` only:

```python
status = agent.call("start", prompt="Repair the scoring function",
                    work={"max_calls": 40, "checkpoint_every": 10,
                          "edit_paths": ["src/score.py"]})
```

Use 1–100 calls, including retries and the final answer. Only exact listed
paths allow automatic creation or replacement. Omit the list to require
approval for every write. Commands **always** require separate consent. This
is a write grant, not a sandbox: only grant files you trust the agent to change.
At a `checkpoint`, review events and files, then explicitly continue with
`agent.call("resume", token=status["token"])`. Reopening a journal preserves
the grant and remaining budget, not permission to restart it. The next user
prompt reverts to manual approvals and 20 calls. Run `python3 tests/work.py`
with the offline host to exercise crash recovery and scope.

To ask a follow-up, send `prompt` with the `cursor` from the completed
answer you're responding to. For example, using the Python client:

```python
import time

with euler.Session(results[0]["journal"]) as agent:
    previous = agent.call("status")
    if previous["state"] == "complete":
        status = agent.call("prompt", cursor=previous["cursor"],
                            prompt="Which file should I change first?")
        while status["running"]:
            time.sleep(0.1)
            status = agent.call("status")
        print(status["state"], status.get("answer"))
```

The RPC rejects stale cursors. If the
reply is lost, inspect `status` and `event` before sending anything else.
`results` returns the latest completed turn only while the session is
`complete`; earlier answers remain in the journal.

In a Herdr pane, run `/path/to/Euler/integrations/herdr.py "Fix the failing test"`
(Python 3.9+). The client reports work and approval requests using Herdr’s
pane API. Type `yes` to approve or Enter to deny. This isn't a built-in Herdr
agent kind. No Herdr installation is required for the native CLI or RPC.

### Connect an ACP editor

Build Euler and run `euler login` once. Configure an
[Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/overview)
v1 stdio agent. For example, in Zed settings:

```json
{
  "agent_servers": {
    "Euler": {
      "type": "custom",
      "command": "/absolute/path/to/Euler/integrations/acp_agent.py",
      "args": []
    }
  }
}
```

The adapter uses Python 3.10+ and the adjacent checkout's native `euler`
binary. Open a trusted project and start a new chat. Up to four sessions
can be open at once. Reopen completed, closed chats from the original project
in thread history. Loading replays messages and tool cards without calling
the model, rerunning commands or renewing permissions. “Why #N” is the
recorded reason for a decision; N is its journal event number.

For research runs, send `/decisions NAME.jsonl` in Zed. This local view shows
delegation, worker findings, rejected alternatives, reasons and evidence IDs
from a verified, completed journal in the project root. It makes no model or
MCP calls and is not added to the coding history. The editor accepts up to
4 MiB of journal and 64 KiB of report; use `euler verify JOURNAL` for larger runs.

In Zed, choose **Model** and **Thinking** before the first prompt. The model
list comes from `euler models`. If the catalog is unavailable, the native
model default is still selectable. Start a new thread to change either choice
after the first prompt. Follow-ups keep the same settings.

The agent works on **saved files**, not editor buffers. Edit approvals show
only the exact snippet being replaced, or the entire contents for a new file.
Review the diff and any **unsandboxed commands** before allowing them once.
Text and resource links are supported; links are references, not permission
to fetch remote URLs.

Cancelling stops work, not changes already made. A cancelled or interrupted
turn may need manual recovery. Close the session to release the journal,
then use `euler status JOURNAL` and `euler resume JOURNAL` in the original
project. The journal path is in the new session's `_meta["euler/journal"]`.
The adapter stores new chats under ~/.local/share/euler/runs/acp and
supports session/list, session/load and session/close. Unfinished sessions
need manual recovery before they appear.

By default no external servers can launch. For **trusted clients only**, install
`mcp>=1.24,<2` in the adapter's Python environment and add `--allow-mcp`.
This lets the client run up to four unsandboxed stdio MCP servers per session
with its supplied arguments and environment. Only prompts containing resource
links launch servers. Connections last one prompt.
Only explicitly linked, advertised text resources are added to the prompt
and journal. MCP tools and network transports aren't enabled.

Run `python3 tests/acp_agent.py` and `python3 tests/acp_history.py` with both binaries built.
With `mcp` installed, `python3 tests/acp_resources.py` also checks that unlinked
content and prompts over 16 KiB are rejected before inference.

## Ask a decision model

`./euler classify examples/triage.json` sends one **paid** request. It asks
several short questions about one JSON object without starting a chat model
or an agent. Use this for routing or triage; keep the reasoning model
for investigating a finding. `evaluate` below is separate, offline math.

| `model` | Required environment variable |
| --- | --- |
| `openai/gpt-6-luna` | `OPENAI_API_KEY` (not ChatGPT sign-in) |
| `typesafe/jev-1.16.0` | `TYPESAFE_API_KEY` (direct, pinned version) |
| `opencode/gemini-decision-1`, `opencode/gpt-6-luna-decision`, `opencode/jev-1.14` | `OPENCODE_API_KEY` (Console) |

Requests use native HTTPS without redirects or inherited proxies.
Euler sends the **whole** `state` object and `questions` to the selected
[OpenAI](https://developers.openai.com/api/docs/guides/decisions),
[TypeSafe](https://docs.typesafe.ai/api/system-one) or
[OpenCode](https://opencode.ai/docs/console/models) endpoint. Redact inputs
first. Credentials belong in the environment, never in the request.

For direct Jev with 1Password, set `model` to `typesafe/jev-1.16.0` in a
copy of the example named `triage.json`. Substitute your secret reference:

```sh
TYPESAFE_API_KEY='op://VAULT/TypeSafe/credential' op run -- ./euler classify triage.json
```

Only the launched command needs the key. No global export or `.env` file.

Supply 1–32 uniquely named questions, each with `instructions`. Read
`answers` by `name`, not position:

- `bool`: probability of true, no `options`.
- `choice`: 2–32 distinct `options`; returns the selected label, a probability
  per option and confidence.
- `score`: 2–10 ordered `options`; returns a fractional zero-based score and
  confidence. Put the lowest level first.

These are model estimates, not calibrated scientific priors or permission
to act. The caller decides how to use them. The compact spec is limited to
256 KiB; the provider-specific request can be larger. `model` names the
requested classifier. A conflicting model ID in the response fails the batch.
The CLI writes JSON to stdout; `verify` on the printed private journal path
returns the same predictions without credentials or network access.
Results include `input_tokens` when the provider reports an unsigned count.
An omitted count means unknown, not free.

Over `rpc JOURNAL.jsonl --live`, send `classify` with the same spec as
`params` **instead of** `start`. Use a new journal per batch. Entry 1 reserves
the single attempt and pins the request before launch. Wait for `status`
to stop running, then read `results` if `outcome` is 2. Entry 2 holds the
validated answers. `cancel` stops local work. A failed, refused or interrupted
batch has no usable result, may have cost quota, and is never retried or
resumed. Inspect `status` before choosing to start a new batch.
`python3 tests/classify.py` exercises both protocols offline.

## Choose an action offline

```sh
./euler evaluate examples/visits.jsonl examples/visits-policy.json
```

Result: `abstain`. The observational comparison doesn't establish a causal
effect. Evaluation never calls a model or changes the journal. Save its JSON receipt
to keep the model version, assumptions, parent outcome ID, utilities and SHA-256
of the replayed entries (Euler's canonical JSON, one newline per entry).
Change costs and evaluate again; compare fingerprints to check the evidence
stayed fixed. This identifies the history, not its authenticity.

For an identified effect, supply your own posterior scenarios, for example
for a **different**, randomized trial with terminal findings #4 and #6:

```json
{
  "target": "Roll out A for one quarter", "refs": [4, 6],
  "identified": true, "rationale": "Randomized assignment and complete follow-up",
  "ship_cost": 10, "experiment_cost": 5,
  "states": [
    {"probability_bp": 6000, "payoff": 100, "positive_bp": 8000},
    {"probability_bp": 4000, "payoff": -50, "positive_bp": 2000}
  ]
}
```

Hold is worth zero. Ship earns the incremental payoff less `ship_cost`.
An experiment buys one binary signal with probability `positive_bp` given
each state, then you choose the better of shipping and holding. Here ship is
worth 30; the expected value of sample information (`evsi`) is 8.4 before
cost, so **experiment** wins at 33.4. Raise `experiment_cost` to 20 to ship;
then raise `ship_cost` to 110 to hold. Ties favor acting now, then holding.
Omit `experiment_cost` and every `positive_bp` to compare only ship and hold.

Use positive state probabilities totaling 10,000 basis points. Use one unit
and horizon for all integer payoffs and costs (magnitude up to 10 million;
costs nonnegative). Comparisons use exact integers. This model assumes risk
neutrality. Euler checks terminal citations, **not** your identification,
posterior or business assumptions. If unidentified, omit states and costs.

## Run live

From a Linux checkout, build once and sign in with your ChatGPT account. Choose your
account in the browser and authorize plan usage. If Euler can’t open the
browser, it prints a link to open on this machine. No API key
or other agent installation is needed for reasoning. This requires access
to your chosen model through [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source/).

```sh
blood build -o ./euler
./euler login
./euler run examples/visits.json
```

This sends the synthetic data to OpenAI and uses your quota: four independent
calls with two slots, then one synthesis call. It creates a private
`euler-<timestamp>.jsonl` in the current directory. Run `./euler verify`
with that path to read it later, offline.

Euler keeps its own credentials in `~/.local/share/euler/chatgpt/`,
not in journals. Run `./euler logout` to disconnect. Sign-in and refresh
use the browser and local credentials respectively; unattended workers
never launch a login prompt.

For your own experiment, pass a JSON file like this:

```json
{
  "goal": "Explain conversion and check data quality",
  "tasks": ["Calculate conversion", "Check for duplicate visits"],
  "evidence": "200 visits, 200 distinct IDs, 100 conversions",
  "concurrency": 2
}
```

Use **pre-redacted data**. Some common credential formats are refused, not
all secrets. OpenAI gets one assignment and the shared data per worker, or the goal
and worker decisions for synthesis. Tools, project context, extensions and
session storage are disabled. Euler records the requested model, thinking
level, system instructions and pinned input. Provider summaries are distinct
from each decision's stated basis. Opaque items stay in the private journal;
they are neither printed in reports nor sent to the parent.

Live concurrency defaults to 1, maximum 4. Each worker process gets three minutes.
A worker's claim and basis together must fit in 1 KiB so all 128 findings
can fit in the parent request. Responses are bounded by bytes, not a fixed
number of reasoning items. Output metadata and the retained trace each have
a 512 KiB budget. For compatibility with older journals, the first 32 trace
items count only their encoded text; later items also count storage overhead.
Euler rejects oversized responses rather than truncating evidence. Streams
are limited to 1 MiB per SSE line and 8 MiB per call.

## Let the parent decide whether to ask for a check

Use `delegate` **instead of** a task list in `run` or RPC `start`:

```json
{"goal":"Is this rate reliable?","evidence":"120 visits, 96 IDs, 12 conversions","delegate":{}}
```

One parent can answer directly (one call) or ask one child to check a specific
uncertainty and then answer (three calls). No recursion. The child sees only
its task and the original shared data. The returning parent cites the data,
its request and the finding. Its instructions ask how the check affected the
answer; Euler verifies citations, not the explanation. `verify` shows the
request and why it was made. `results` returns only terminal findings.

Concurrency is 1. `max_attempts` defaults to 3 (minimum 3); use 4 to allow
one interrupted call even on the longest path. No automatic retries. An
unauthorized request stops execution rather than launching a child.

For offline RPC use `submit` with `key`, `goal`, `concurrency: 1` and
`delegate: {}`, then `dispatch` with evidence. Only a `context` with a
top-level `delegate` offer accepts `decide` with `kind: "delegate"`,
`terminal: false`, `claim` = task (≤1024 bytes), `basis` = why, `refs: [2]`.
Call `dispatch` after each decision. Cite every top-level input exactly once.

**Optional spending rule.** Replace `{}` in `delegate` with this object
to price one particular review using the same model as `evaluate`:

```json
{"policy":{"target":"Check whether repeated IDs invalidate the rate","refs":[2],
  "identified":true,"rationale":"Illustrative audit accuracy, not measured",
  "ship_cost":0,"experiment_cost":5,"states":[
    {"probability_bp":5000,"payoff":100,"positive_bp":8000},
    {"probability_bp":5000,"payoff":-100,"positive_bp":2000}]}}
```

Here `ship` means act on the analysis, `hold` means don't act. `positive_bp`
is the chance the check would support acting in that state. Price the child
**and** return call in payoff units. Information is worth 30 here; at a cost
of 5 the parent may request exactly `target`. At 30 (tie) or above it can
only answer directly. The journal records the rule, inputs and verdict
(`event` 3); only `experiment` grants permission. The model never sets prices,
takes the business action or updates probabilities. A second reading of the
same data is not independent evidence. Omit the policy without calibrated
assumptions. `python3 tests/delegation.py` exercises both paths without quota.

## Continue interrupted research

Use the path printed by `run` (not the input spec). Only resume private
journals you trust: resuming sends their pinned inputs to OpenAI.

```sh
./euler status JOURNAL.jsonl
./euler resume JOURNAL.jsonl
```

`status` works offline. While another process holds the journal it shows a
provisional snapshot. `resume` takes an exclusive lock and never reruns a
completed worker. A finished run just prints its report. `run` always starts
a **new** investigation. Plain `rpc JOURNAL` is offline. Both `--live` and
`--code` enable requests that can spend quota.

Before each model call, Euler syncs a numbered attempt to disk. An attempt
without a recorded decision might already have used quota, even if the
process died before displaying a result. Check that the old workers have
stopped. If you accept the risk of repeat charges, use
`./euler resume JOURNAL.jsonl --retry-uncertain`. Each retry gets a new
attempt, not a new assignment. Previous attempts remain in the journal.

**Budget:** Set `max_attempts` in the spec to limit total worker launches across
workers, retries and synthesis. The default covers every worker, the parent
and one interrupted batch (four workers with two slots: seven attempts).
An attempt counts even if the worker fails to start. A restart that cannot finish
within the remaining budget records a stop instead of spending more. The
limit bounds launches, not tokens, provider-side requests or dollars.
Monetary caps are not accepted.

`verify` requires a completed run. An incomplete last line, missing evidence,
changed provider settings or a journal predating attempt tracking cannot be
resumed. Earlier completed journals still verify. Interrupted runs pinned to
the previous provider cannot switch to native execution.

**Offline process tests:** build the isolated test host with
`mkdir -p target && blood build fixture.main -o target/test-host`. Only this
entry point searches for a local test provider. Run `python3 tests/coding.py`
for offline coding, approval and interruption tests.
Run `python3 tests/turns.py` and `python3 tests/context.py` for follow-ups, reconnects and context limits.

**Crash test** (Linux, Python 3, built binary): `python3 tests/durability.py`
uses a local fixture. Add `--live` to send the synthetic visits to OpenAI
and authorize up to seven launches, including two potentially charged retries.
The test kills Euler halfway through, stops its local children, checks the
retry gate and compares the recovered report with offline replay. Stopping
a local process cannot guarantee the provider stopped or refunded a call.
The temporary journal is deleted on exit.

## Supervise live agents over RPC

Launch `./euler rpc JOURNAL.jsonl --live` as a child with stdin and stdout
pipes. Use one private journal per investigation. The flag enables spending;
opening a journal alone never launches a model. Send one request per line,
read each reply and **keep stdin open** while the agents work.
In both live modes, a stalled stdout pipe stops the supervisor and its workers.
Reconnect and check `status` before retrying: a missing reply does not mean a
request failed to commit.

```jsonl
{"jsonrpc":"2.0","id":1,"method":"start","params":{"goal":"Audit visits","tasks":["Check duplicates","Compute conversion"],"evidence":"200 visits, 200 distinct IDs, 100 conversions","concurrency":2}}
{"jsonrpc":"2.0","id":2,"method":"status"}
```

- `start` accepts the same spec as `run` on an empty journal. It returns
  after saving the plan and evidence. Work progresses without more requests.
  If the reply is lost, check `status`; a second start cannot duplicate work.
- Poll `status` for `running`, `completed` vs `workers`, pending agent/call
  and attempt IDs, attempt budget and final `outcome` ID. `cursor` is the last
  event ID: read `event` from your previous cursor + 1 through this one.
  `exhausted` means the stopped run can't afford all remaining calls and
  synthesis. No retry token is offered then. `failure` describes an
  asynchronous provider failure in this session only.
- `cancel` stops and reaps provider processes before replying. EOF, SIGINT,
  SIGTERM and SIGHUP also stop the server and its workers. Already recorded
  decisions survive. Remote charges can still apply.
- Reopen the same journal with `--live` and send `resume` without params for
  unattempted work. If `status.retry_token` is set, confirm old workers have
  stopped and accept possible repeat charges **before** passing it as
  `params.retry_token` to `resume`. It only covers that run and cursor.
  There is no automatic retry or detached service.
- After `outcome` is set, `results` returns terminal decisions in task order,
  parent last, without provider traces. `evaluate` takes a policy as `params`
  and returns the same receipt as the CLI. Both also work without `--live`
  on private journals, as do `status`, `event` and `context`. Only `event`
  exposes raw provider artifacts; keep that access within the supervisor.

Run `python3 tests/rpc.py` for the Linux offline process test. To let your
own code do the work instead of calling OpenAI, use the original protocol below.

## Dispatch work

Build with `blood build -o ./euler`. This example opens two worker calls,
then disconnects:

```sh
run=$(mktemp -d)
./euler rpc "$run/events.jsonl" <<'JSON'
{"jsonrpc":"2.0","id":1,"method":"submit","params":{"key":"trial","goal":"Audit visits","tasks":["Check duplicates","Compute conversion"],"concurrency":2}}
{"jsonrpc":"2.0","id":2,"method":"dispatch","params":{"evidence":"200 visits, 200 distinct IDs, 100 conversions"}}
JSON
```

`dispatch` returns `{"pending":[3,4],"outcome":null}`. These are **all open
call IDs**, not a list of jobs to start again. One supervisor owns execution.
To reconnect, use the same file:

```sh
./euler rpc "$run/events.jsonl" <<'JSON'
{"jsonrpc":"2.0","id":3,"method":"dispatch"}
{"jsonrpc":"2.0","id":4,"method":"context","params":{"id":3}}
{"jsonrpc":"2.0","id":5,"method":"decide","params":{"call_id":3,"kind":"rejection","claim":"No duplicates","basis":"All IDs are distinct","refs":[2],"terminal":true}}
JSON
```

1. Call `dispatch` without params to fill free slots in task order. Retrying
   with the same evidence is also safe. Reconcile pending IDs with your own
   jobs before starting work; Euler cannot tell whether an external job ran.
2. Fetch `context` for each open call. Give each worker only its own input.
   Workers (1…N) see their assignment and the shared evidence, not the plan
   or siblings. Record one terminal `decide` per call and repeat from step 1.
3. After all workers finish, `dispatch` opens the parent call (agent 0).
   Its input contains the goal and worker decisions, not the raw evidence.
   Cite every decision. The next `dispatch` returns empty `pending` and
   the final decision's event ID in `outcome`. Use `verify` to read the run.

For manual control **instead of** `dispatch`, follow `submit` with `observe`
(`{"agent":1,"text":"200 visits"}`) and `snapshot` (`{"agent":1,"visible":[2]}`).
Manual calls support nonterminal decisions and revisions. The two workflows
cannot mix in one journal.

Use a trusted supervisor, a private directory and already-redacted inputs.
The supervisor can retrieve any record with `event` or a call's original
inputs with `context`, both with `{"id": n}`. Don't give workers direct access.

Send one newline-terminated JSON-RPC request at a time. Request IDs correlate
replies; event IDs are positions starting at 1. Replies follow journal sync.
An identical `submit` returns the original plan ID. A repeated `decide` is rejected.
A torn journal line stops recovery rather than guessing the missing bytes.

Limits: 128 workers, 256 inputs per call, 1 KiB per task. Shared evidence,
each observation, claim plus basis and key plus goal each have a 16 KiB limit.
Requests and journal lines are capped at
1 MiB; replies can be larger. The journal stays in memory during use and stops
accepting writes at 8,192 events. Run `blood test` for the offline tests.

## Build the preview

From the checkout on Linux ARM64 with Blood 0.0.26, Clang, Python 3,
Bash and GNU tar, run `bash tests/preview.sh`. It builds in a temporary
directory and checks the offline example, research recovery, coding approvals
and streaming without using model quota. The archive in `target/` contains
the executable, recorded visits, offline policy and triage example. Check it with
`(cd target && sha256sum -c euler-v0.1.0-alpha.1-linux-arm64.tar.gz.sha256)`.

The example check independently recalculates the rates from the journal,
replays the decisions over RPC with one and two slots and tests invalid
citations. This is a check of this particular experiment, not a general
claim verifier. Run it alone with `python3 tests/visits.py` after building
`./euler`. A [live crash test](#continue-interrupted-research) is separate
and spends quota.

## v0.1 success criteria

A new user can inspect a real trace in one command without setup beyond the
binary and example. Every new option must justify the extra step it asks of them.

### One experiment

A client submits four tasks over local JSON-RPC, allows two workers at a time,
then disconnects. Each worker gets the same 200 synthetic visits (one unique
ID per visit), its own assignment and no sibling context. The parent receives
their findings and must reconcile them.

| Conversions / visits | A | B |
| --- | ---: | ---: |
| Morning | 9 / 10 | 72 / 90 |
| Evening | 18 / 90 | 1 / 10 |

1. Pool the visits. B leads, 73% to 27%.
2. Split by time. A leads in the morning (90% vs 80%) and evening (20% vs 10%).
3. Investigate duplicate visits. Reject that explanation: 200 distinct IDs.
4. Give morning and evening equal weight. A leads, 55% to 45%.

The parent must cite all four results, explain the reversal by the different
traffic mixes and avoid claiming a causal effect. The rejected duplicate
hypothesis is as much a part of the result as the winning explanation.

### What must pass

- **Program the work.** The caller supplies N distinct tasks and a concurrency
  limit, not a prompt asking a model to delegate. Run the fixture serially and
  with two slots. No cross-worker context leaks. Each task has one terminal
  outcome. Retrying the same submission after a lost reply creates no new run.
- **Trace the decisions.** Before dispatch, persist the agent, causal links
  and exact version of the redacted inputs, including which evidence was
  visible. For each conclusion, rejection or revision, record the actor's
  stated choice, concise basis and evidence references. Keep prior decisions.
  Reject a citation to a future result, an unseen sibling result or content
  omitted from that call, even if its ID exists. A citation proves visibility,
  not that the evidence supports the claim.
- **Preserve what was actually exposed.** Keep provider-authorized reasoning
  artifacts at their available fidelity, separate from stated decisions.
  Test readable summaries, opaque items and no reasoning. Never invent missing
  thoughts, render opaque items as text or persist a seeded secret. One
  append-only history supplies the transcript and bounded working context;
  neither can rewrite it.
- **Bound the whole run.** Parent and children share one budget. The preview
  enforces an attempt limit. The following monetary guarantee remains a
  **full v0.1 requirement**, not a preview feature: reserve a worst-case
  charge before each priced call. At every step, settled plus
  reserved cost stays within the cap, including after restart. Under a cost
  cap, reject unpriceable calls. Exhaustion stops new work with a recorded
  reason. Cancellation reaches every child.
- **Survive interruption.** Reconnect from a durable cursor without gaps in
  the reconstructed history. Kill the daemon after an approved tool changes
  a file but before its result is recorded. Recovery must flag the outcome
  as unknown, never silently repeat the write or reuse the approval. A client
  can inspect and resolve the interruption without restarting the experiment.

**Release test:** Replay fixed provider responses offline, including the
failure cases. Give a fresh verifier only the event log and referenced
artifacts. It must reproduce the numbers, trace each conclusion to the
inputs the deciding agent saw, recover the dead end and reject a tampered
citation. No model calls or tool execution during audit. Separately, exercise
one real streaming provider on Linux ARM64. Report live answer quality
separately from runtime correctness.

## The subtraction rule

Before adding a feature, name the acceptance test that fails without it.
If nothing fails, leave it out. Apply the same test to what already exists.

Start with one machine, one RPC protocol, one provider and flat fan-out.
Blood owns the runtime; the [Rust implementation](https://github.com/2x11-xyz/euler/tree/rust-final)
is a behavioral reference, not a dependency. A TUI, provider catalog,
hierarchical swarms and separate orchestration framework are not required
to pass this test.
