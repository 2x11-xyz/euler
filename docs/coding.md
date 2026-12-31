# Coding in the terminal

Give Euler a task in a trusted project. It can read and edit files, run commands and check the result.

## Run your first task

[Sign in with ChatGPT](../README.md#getting-started), then switch to your project directory.
Replace `/path/to/euler` with the absolute path to the binary.
Your prompt, selected file contents and command output go to OpenAI and use your ChatGPT quota.

```sh
/path/to/euler "Find the cause of the failing test, fix it, and verify the fix."
```

Euler prints the journal path and its actions to stderr. The final answer goes to stdout, as a JSON string when redirected.

To work interactively, run `/path/to/euler` without a task. Type a prompt and press Enter.
After the answer, ask a follow-up or press Enter on an empty line to exit. Wait for each prompt; Euler discards queued input.
Without a login or a terminal on all three streams, the bare command prints help instead.

## Work with project files

- **Reads:** Euler searches for literal matches and reads bounded file previews. It skips hidden paths, links and common secret files. These filters can miss sensitive data.
- **Edits:** Euler creates a file or replaces exact matches in one file. It refuses changed, locked or read-only targets, replacements that change ownership, and files with ACLs or extended attributes.
- **Commands run as you, without a sandbox.** Bare program names resolve in `/usr/bin`. Commands get a minimal environment, no interactive input and 60 seconds. Euler keeps a bounded preview of the output and records the exit status even when the preview is truncated.

A successful edit can finish the task immediately. Ask for a test run if you want verification. Euler withholds the edit’s proposed answer if the write fails, is denied or has an unknown outcome.

For optional review on alpha.2, start a new session with `EULER_ASK=1 /path/to/euler`. The alpha.1 download already uses this workflow. Type the displayed code to allow one edit or command, or press Enter to deny. Without a terminal, the run pauses at that step.

## Ask a follow-up

Continue a completed run from the same project directory using the journal path printed to stderr:

```sh
/path/to/euler resume JOURNAL "Add a regression test for that fix."
```

Euler keeps the same model, reasoning effort, and journal, then prints the new answer.

- Plain `/path/to/euler resume JOURNAL` prints the last completed answer without spending quota, or continues an unfinished turn.
- Adding a new prompt requires a completed turn.
- The model sees previous prompts, answers, actions and observations, not tokens or provider traces. Earlier file contents may be stale.

## Choose a model

List GPT models visible to your ChatGPT login and override defaults for one run:

```sh
/path/to/euler models
/path/to/euler --model gpt-6.3-astra --thinking low "Explain how this project handles retries"
```

| Option | Values | Default | Notes |
| --- | --- | --- | --- |
| `--model` | ID from `/path/to/euler models` (optional `openai/` prefix) | `gpt-6.3-astra` | Availability depends on model and account; no fallback |
| `--thinking` | `low`, `medium`, `high`, `xhigh` | `high` | Reasoning effort, not a token cap; no fallback |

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
| Model calls per prompt | 20 | Includes retries; reopening does not renew (`status` shows turn and lifetime calls) |
| Model request context | 256 KiB | Full record stays in the journal; larger requests keep the initial goal, current prompt, and newest complete actions with a gap marker |

[Euler](../README.md) · [Integrations](clients.md) · [Research](research.md)
