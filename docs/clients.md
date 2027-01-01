# Integrations

Run coding tasks from Python, connect an editor, or build your own client.

| Interface | What you need | Authentication |
| --- | --- | --- |
| [Python](#run-coding-tasks-from-python), [Zed](#connect-an-acp-editor), [Herdr](#herdr) | [Source checkout with a built binary](development.md#build-from-source) | `./euler login`, any supported provider API key, or local `llama.cpp`/Ollama ([Providers](providers.md)) |
| [Coding RPC](#coding-rpc), [research RPC](research.md#research-rpc) | Binary only | `./euler login`, any supported provider API key, or local endpoint for live calls |
| [Text streaming](#stream-one-text-reply) | Binary only | `OPENAI_API_KEY` (not ChatGPT login), any other provider API key, or local endpoint |

## Run coding tasks from Python

Run this with Python 3.10+ in a trusted checkout, or put the Euler checkout on `PYTHONPATH` and run from your project. Each task sends selected project context to the chosen provider: pass `model="PROVIDER/MODEL"` explicitly (or set `EULER_MODEL`) to constrain the destination. When `model` and `EULER_MODEL` are omitted, Euler uses your ChatGPT session (`./euler login`) or `OPENAI_API_KEY` first, and otherwise falls back to the first configured hosted provider API key in the inherited environment (see [Providers](providers.md)). To prevent unexpected API-key billing or routing, pass an explicit `model=` or isolate provider key environment variables in the caller environment.

```python
from integrations import euler

results = euler.run(
    tasks=[
        "Explain the data model",
        "Find missing tests",
        "Review error handling",
    ],
    concurrency=2,
)
for r in results:
    print(r["state"], r.get("journal"), r.get("answer"))
```

Results come back in input order. You can also pass `model=` and `thinking=` to [choose a model](coding.md#choose-a-model).

Each prompt starts a new agent with its own history and journal. `concurrency` defaults to `1` (maximum `4`). All tasks share the working directory (`cwd=` to override) and see on-disk changes, with no shared conversation or automatic synthesis.

**Use a trusted project.** Agents edit files and run unsandboxed commands as your user. Pass a `threading.Event` as `cancel=` to stop active work and skip queued tasks.

For optional review, pass `approve=fn`. Euler calls `fn(task_index, proposal)` serially with a zero-based index. Return `True` to authorize once, `False` to deny or `None` to pause and free the slot.

| State | Meaning |
| --- | --- |
| `complete` | Turn finished; `answer` holds the final reply |
| `approval` | Paused for consent (slot freed); batch results omit permission tokens—read the current token from `status` |
| `cancelled` | Task never started; `journal` is `None` |
| `failed` | Setup, request or run failed; inspect `failure` |
| `unknown` | Lost reply or interrupted action (a change may still have landed); inspect journal before acting, never retried automatically |

Continue a task in the CLI with `/path/to/euler resume JOURNAL` from the same workspace, or reopen it in Python. Keep `Session` open while work runs; reopening alone never spends quota. This example sends a **new prompt** if the first task finished:

```python
import time
from integrations import euler

# Uses `results` from the previous snippet, or set a saved journal path directly.
journal = results[0].get("journal")
if journal:
    with euler.Session(journal) as agent:
        status = agent.call("status")
        if status["state"] == "approval":
            print({k: v for k, v in status["proposal"].items() if k != "on_success"})
        elif status["state"] == "complete":
            status = agent.call(
                "prompt",
                cursor=status["cursor"],
                prompt="Which file should I change first?",
            )
            while status["running"]:
                time.sleep(0.1)
                status = agent.call("status")
            print(status["state"], status.get("answer"))
```

## Coding RPC

These examples use alpha.2. If you still use alpha.1, omit `ask`: that version already pauses for each edit and command.

Start `/path/to/euler rpc JOURNAL --code` from the project root using a **trusted private journal outside the workspace** and **dedicated stdin and stdout pipes**. Keep stdin open and read each reply promptly. Send one JSON-RPC 2.0 request per line:

```jsonl
{"jsonrpc":"2.0","id":1,"method":"start","params":{"prompt":"Explain how tests are run"}}
{"jsonrpc":"2.0","id":2,"method":"status"}
```

Both requests return `state`, `cursor` and `running` in `result`. Opening a journal alone never starts work. Poll `status` until `running` is false. If a reply goes missing, check `status` and `event` before sending anything again.

| Method | Purpose |
| --- | --- |
| `start` | Pass `prompt` and optional `model`, `thinking`. For review, add `ask: true` or a [scoped `work` policy](#allow-edits-to-specific-files), not both. |
| `status` | Poll `state`, `running` and `cursor`. Check `proposal`, `token` and `stop_reason` when paused, or `answer` when complete. |
| `event` | Read a raw event with `params.id` from 1 through `cursor`; keep traces private |
| `approve` / `deny` | Pass the current `token` at `approval` and check the returned state |
| `cancel` | Stop active work |
| `resume` | Continue a paused run from `ready`; pass `token` at `checkpoint`, or at `unknown` without a proposal to permit a new paid call |
| `resolve` | At `unknown` with a proposal, pass `token` and human `output` describing the observed outcome |
| `prompt` | Ask a follow-up with `cursor` from the `complete` turn (stale cursors fail; inspect `status`/`event` if a reply is lost) |
| `results` | Read the latest completed turn while `state` is `complete` (earlier turns stay in the journal) |

Audit completed runs offline with `/path/to/euler verify JOURNAL`.

### Display an approval

One edit can replace up to 16 snippets in one file. Show the `before`/`after` pair and every pair in `more`. Matches must be unique and non-overlapping in the original file. If any match fails or the file changes before approval, nothing is applied.

Don’t show `proposal.on_success` as an answer during approval. Wait for `state: "complete"` and use `answer` or `results`.

### Handle a stop

`status.stop_reason` records the observed cause, such as `timeout`, `usage_limit`, `invalid_action`, `transport_error` or `cancelled`. A hard kill may leave no reason. Never treat a stop as permission to retry. At `unknown`, check for a proposal to distinguish an interrupted action from a lost model response.

### Allow edits to specific files

For the first turn only, you can grant write access to named files and pause for review at regular intervals. Supply `work` on `start` in a fresh journal:

```json
{"jsonrpc":"2.0","id":1,"method":"start","params":{"prompt":"Repair the scoring function","work":{"max_calls":40,"checkpoint_every":10,"edit_paths":["src/score.py"]}}}
```

`max_calls` accepts 1–100 (including retries and the final answer). Set `checkpoint_every` between 1 and `max_calls`. Only exact paths in `edit_paths` allow automatic creation or replacement; omit it to require approval for every write. **Commands always require separate consent.** This is a write grant, not a sandbox—list only files you trust the agent to change. At `checkpoint`, review events and files, then continue explicitly with `resume` and the current `token`. Reopening preserves the grant and remaining budget, not permission to restart automatically. The next user prompt reverts to manual approvals and 20 calls.

## Connect an ACP editor

Build Euler, run `./euler login`, and configure an [Agent Client Protocol](https://agentclientprotocol.com/protocol/v1/overview) v1 stdio agent (Python 3.10+). In Zed `settings.json`:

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

Open a trusted project and start a new chat. The adapter launches the adjacent checkout's `./euler` binary, stores chats under `~/.local/share/euler/runs/acp`, allows up to 4 open sessions at once, and supports `session/list`, `session/load`, and `session/close`.

- **Model and thinking:** Choose both before the first prompt. With `EULER_MODEL=PROVIDER/MODEL`, the editor queries only `./euler models PROVIDER`; otherwise it uses `./euler models`. If discovery fails, the native default stays selectable. Follow-ups keep both; start a new thread to change them.
- **Files and commands:** Euler works on saved files, not editor buffers. Tool cards show edits and commands. Commands run as you without a sandbox. Text and resource links are references, not permission to fetch remote URLs.
- **Thread history:** Reopen completed, closed chats from the original project to replay messages and tool cards without calling the model, rerunning commands, or renewing permissions. "Why #N" shows the recorded reason for journal event `N`.
- **Research view:** Send `/decisions NAME.jsonl` in Zed for a local view of delegation, worker findings, rejected alternatives, reasons, and evidence IDs from a verified, completed journal in the project root (no model or MCP calls; not added to coding history). Limits: 4 MiB journal and 64 KiB report; use `/path/to/euler verify JOURNAL` for larger runs.
- **Cancel and recovery:** Cancelling stops active work, not changes already made. Close the session to release the journal (path in `_meta["euler/journal"]`), then run `/path/to/euler status JOURNAL` and `/path/to/euler resume JOURNAL` in the original project. Unfinished sessions need recovery before appearing in history.
- **Optional MCP resources (trusted clients only):** Disabled by default. Install `mcp>=1.24,<2` in the adapter's Python environment and add `"--allow-mcp"` to `args`. Allows up to 4 unsandboxed stdio MCP servers per session with client-supplied arguments and environment. Servers launch only for prompts containing resource links and last one prompt; only explicitly linked, advertised text resources enter the prompt and journal. The prompt including resources is limited to 16 KiB. MCP tools and network transports remain disabled.

## Herdr

From a Herdr pane (Python 3.9+, built source checkout, `./euler login`):

```sh
/path/to/Euler/integrations/herdr.py "Fix the failing test"
```

Progress appears in the sidebar. The pane shows actions and results. If you start the adapter with `EULER_ASK=1`, type `yes` to approve or Enter to deny. Herdr is not required for the CLI or RPC.

## Stream one text reply

With any supported API key (such as `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `OPENCODE_API_KEY`) or a local server (`llama.cpp`, `ollama`, `openai-compatible`), run the binary once per request. For `openai/*`, `--stream` uses `OPENAI_API_KEY` and **not** `./euler login` (when `model` is omitted and `OPENAI_API_KEY` is unset, `--stream` skips ChatGPT OAuth and picks `EULER_MODEL` or the first configured API-key provider).

```sh
printf '%s\n' '{"instructions":"Be brief.","input":"What is a story arc?"}' | ./euler --stream
```

Send one JSON object (up to 1 MiB) and close stdin. Only `input` is required.

| Field | Default | Notes |
| --- | --- | --- |
| `input` | *(required)* | Caller owns conversation history and authorizes context |
| `instructions` | *(none)* | System/developer instructions |
| `model` | `EULER_MODEL`, else `gpt-6.3-astra` (or first configured API-key provider) | Explicit `""`, `null`, or non-string values are rejected; fails without fallback if unsupported |
| `thinking` | `low` | Accepts `"none"` on supported models; Anthropic and Gemini 2.5 fail preflight if `max_output_tokens <= thinking budget` |
| `max_output_tokens` | `4096` | Integer `16`–`16384` |

Display `{"delta":"..."}` as provisional text and accept the answer only on a final `{"usage":...}` record **and** exit `0`. Usage reports input, output, and cached input tokens when available. A nonzero exit or signal means discard partial text; missing usage means unknown cost, not zero. To cancel, send `SIGTERM` and wait for exit (closes the connection, not necessarily provider billing).

Each invocation makes one streaming request to the selected provider (`store:false` on OpenAI Responses; native streaming requests on Anthropic Messages, Google Gemini, and OpenAI-compatible Chat Completions) with no tools, retries, fallback, workspace, or Euler journal. Treat stdout as private, review the selected provider's retention policies, and keep API keys out of prompts and command lines.

[Euler](../README.md) · [Coding in the terminal](coding.md) · [Research RPC](research.md#research-rpc)
