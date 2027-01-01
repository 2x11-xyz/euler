# Coding in the terminal

Give Euler a task in a trusted project. It can read and edit files, run commands and check the result.

## Run your first task

[Sign in with ChatGPT](../README.md#getting-started), export any supported provider API key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `OPENCODE_API_KEY`, etc.), or point at a local server (`llama.cpp`, `ollama`, `openai-compatible` — see [Providers](providers.md)), then switch to your project directory.
For `openai/*`, a `./euler login` session takes precedence over `OPENAI_API_KEY` (run `./euler logout` to switch to an API key).
Replace `/path/to/euler` with the absolute path to the binary.
Your prompt, selected file contents, and command output go to the selected provider (and for local/custom endpoints, to the endpoint pinned in the journal) under that provider's billing and retention terms.

```sh
/path/to/euler "Find the cause of the failing test, fix it, and verify the fix."
echo "Summarize this repo" | /path/to/euler
/path/to/euler -c "Add a regression test for that fix."
```

Euler prints the journal path and its actions to stderr, and prints the final answer as plain text to stdout (pass `--json` for a JSON string). Use `-p`/`--print` for prompts that match a subcommand name or explicit stdin mode, `--` before prompts starting with `-`, `--max-calls N` (1–100) to raise the per-turn call budget, and `--journal PATH` (prefer a path outside the workspace) to choose the journal file explicitly. If `AGENTS.md` is present in the project root (up to 16 KiB UTF-8), Euler pins and loads it automatically (printing a note to stderr if skipped).

To work interactively, run `/path/to/euler` without a task. Type a prompt and press Enter.
After the answer, ask a follow-up or press Enter on an empty line to exit. Wait for each prompt; Euler discards queued input.
Without a login/API key or a terminal (and with empty stdin), the bare command prints help instead.

## Work with project files

- **Reads:** Euler searches for literal matches (skipping `.git`, `node_modules`, `target`, `__pycache__`, `dist`, `build`, and reporting any skipped files) and reads bounded file previews (`start_line` and `max_lines` page through larger files up to 4 MiB). Normal project files like `.github/`, `.gitignore`, `auth.py`, `session.py`, and ordinary `*.jsonl` data are readable; Euler journals and raw credential files (`.env*`, `*.pem`, `*.key`, `credentials.json`, `client_secret.json`, `tokens.json`, SSH keys) are skipped.
- **Edits:** Euler creates a file (respecting standard permissions) or replaces exact matches in one file. It refuses changed, locked or read-only targets, replacements that change ownership or SELinux security labels, and files with POSIX ACLs or non-system extended attributes (matching SELinux labels and non-xattr filesystems work).
- **Commands run as you, without a sandbox.** Bare program names resolve via your `PATH` (with developer toolchains and `HOME`/`TMPDIR` preserved, while API keys, tokens, and proxy vars are scrubbed). Commands get no interactive input and 180 seconds by default (`EULER_CMD_TIMEOUT` up to 600s). Euler keeps the head and tail of output so test failures at the end are preserved, and treats launch failures or terminated timeouts as normal tool results so the agent can self-correct.
- **Optional add-on sandboxing / review:** Set `EULER_EXEC="bwrap ... --"` to wrap every command in an external sandbox or policy runner, or set `EULER_ASK=1` to confirm each edit and command interactively.

## Ask a follow-up

Continue a completed run from the same project directory using the journal path printed to stderr:

```sh
/path/to/euler resume JOURNAL "Add a regression test for that fix."
```

Euler keeps the same model, reasoning effort, and journal, then prints the new answer.

- Plain `/path/to/euler resume JOURNAL` prints the last completed answer without spending quota, or continues an unfinished turn.
- Adding a new prompt works after a completed turn, after call-budget exhaustion, or after cancelling an approval prompt.
- Use `/path/to/euler -c ["Follow-up"]` to continue the latest journal in `~/.local/share/euler/runs/` for the current directory without copying paths.
- The model sees previous prompts, answers, actions and observations, not tokens or provider traces. Earlier file contents may be stale.

## Choose a model

List supported providers or discover models from a provider's catalog, and override defaults with `--model` (or `EULER_MODEL`):

```sh
/path/to/euler providers
/path/to/euler models
/path/to/euler models llama.cpp
/path/to/euler --model anthropic/claude-sonnet-4-6 --thinking medium "Explain how this project handles retries"
/path/to/euler --model llama.cpp/qwen3-coder --thinking none "Summarize the test layout"
```

| Option | Values | Default | Notes |
| --- | --- | --- | --- |
| `--model` | `PROVIDER/MODEL` or known bare slug (`gpt-*`, `claude-*`, `gemini-*`, `grok-*`, `deepseek-*`, `mistral-*`) | `EULER_MODEL`, else `gpt-6.3-astra` (or first configured provider) | See [Providers](providers.md) for all 16 built-in providers and local servers |
| `--thinking` | `none` (non-OpenAI), `low`, `medium`, `high`, `xhigh` | `high` | Enforced on OpenAI, Anthropic, Google Gemini 2.5+/3+, and OpenRouter; recorded as advisory on other OpenAI-compatible endpoints |

Either flag can be omitted. Resuming keeps the saved selection; start a new journal to change it. Coding and research RPC `start` requests (and research JSON specs) accept the same `model` and `thinking` fields across every worker, synthesis, and retry. For decision models, use [classify](decisions.md).

## Recover interrupted runs

CLI runs save a private journal under `~/.local/share/euler/runs/`. Replace `JOURNAL` with the path Euler printed and use the original project directory.

Resume only journals you trust. The original session settings stay in effect, including [scoped edits](clients.md#allow-edits-to-specific-files) for the first turn. Start a new session to change settings.

```sh
/path/to/euler status JOURNAL
/path/to/euler resume JOURNAL
```

- If a write or command was interrupted, inspect the workspace and any still-running processes, then supply your observation on resume. Euler never repeats an action with an unknown outcome.
- If the model result was lost, retry only if you accept another possible charge: `/path/to/euler resume JOURNAL --retry-uncertain`.
- `/path/to/euler status JOURNAL` reports turn and lifetime call counts plus any recorded stop reason, such as `timeout`, `usage_limit`, `invalid_action` or `cancelled`.

## Limits

| Limit | Value | Behavior |
| --- | --- | --- |
| Model calls per prompt | 20 (up to 100 with `--max-calls`) | Includes retries; hitting the limit is continuable with a follow-up prompt (`status` shows turn and lifetime calls) |
| Model request context | 256 KiB | Full record stays in the journal; larger requests keep the initial goal, current prompt, and newest complete actions with a gap marker |

[Euler](../README.md) · [Integrations](clients.md) · [Research](research.md)
