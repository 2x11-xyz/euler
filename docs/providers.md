# Inference providers

Euler speaks four wire protocols (`openai-responses`, `openai-completions`, `anthropic-messages`, and `google-gemini`) so you can run the same provenance-tracked coding, research, and streaming loops across hosted frontier APIs, open-weight routers, and local servers.

Run `./euler providers` to see every built-in provider, its wire protocol, its environment variables, and whether it is configured in your current shell.

## Built-in providers

| Provider | Protocol | Default base URL | Authentication / endpoint env |
| --- | --- | --- | --- |
| `openai` | `openai-responses` | `https://api.openai.com/v1` | `./euler login` (ChatGPT) or `OPENAI_API_KEY` |
| `anthropic` | `anthropic-messages` | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` |
| `google` | `google-gemini` | `https://generativelanguage.googleapis.com/v1beta` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |
| `groq` | `openai-completions` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` |
| `xai` | `openai-completions` | `https://api.x.ai/v1` | `XAI_API_KEY` |
| `deepseek` | `openai-completions` | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` |
| `mistral` | `openai-completions` | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` |
| `cerebras` | `openai-completions` | `https://api.cerebras.ai/v1` | `CEREBRAS_API_KEY` |
| `fireworks` | `openai-completions` | `https://api.fireworks.ai/inference/v1` | `FIREWORKS_API_KEY` |
| `together` | `openai-completions` | `https://api.together.xyz/v1` | `TOGETHER_API_KEY` |
| `openrouter` | `openai-completions` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` |
| `opencode-go` | `openai-completions` | `https://opencode.ai/zen/go/v1` | `OPENCODE_GO_API_KEY` first, then `OPENCODE_API_KEY` |
| `opencode` | `openai-completions` | `https://opencode.ai/zen/v1` | `OPENCODE_API_KEY` |
| `llama.cpp` | `openai-completions` | `http://127.0.0.1:8080/v1` | `LLAMA_BASE_URL` (optional; use `http://127.0.0.1:9931` for `llama serve`), `LLAMA_API_KEY` (optional) |
| `ollama` | `openai-completions` | `http://127.0.0.1:11434/v1` | `OLLAMA_HOST` (optional), `OLLAMA_API_KEY` (optional) |
| `openai-compatible` | `openai-completions` | *(from `EULER_BASE_URL`)* | `EULER_BASE_URL` (required), `EULER_API_KEY` (optional) |

## Select a provider and model

Pass `-m PROVIDER/MODEL` (or set `EULER_MODEL`):

```sh
ANTHROPIC_API_KEY=... ./euler -m anthropic/claude-sonnet-4-6 "Explain the retry logic"
GEMINI_API_KEY=...    ./euler -m google/gemini-2.5-pro "Audit error handling"
GROQ_API_KEY=...      ./euler -m groq/llama-3.3-70b-versatile --thinking none "Summarize README"
OPENROUTER_API_KEY=... ./euler -m openrouter/deepseek/deepseek-r1 "Check edge cases"
OPENCODE_API_KEY=...  ./euler -m opencode-go/deepseek-v4-pro "Fix the failing test"
```

Known bare slugs auto-infer their provider (`gpt-*` → `openai/`, `claude-*` → `anthropic/`, `gemini-*` → `google/`, `grok-*` → `xai/`, `deepseek-*` → `deepseek/`, `mistral-*`/`codestral-*`/`devstral-*` → `mistral/`). If you omit `-m` / `"model"` and leave `EULER_MODEL` unset, coding CLI, `euler run`, and RPC `start` use OpenAI when ChatGPT or `OPENAI_API_KEY` is configured (or fall back to the first configured hosted provider); `--stream` skips ChatGPT OAuth and uses `OPENAI_API_KEY` or the first configured API-key provider. Explicitly passing `""` / `null` or setting `EULER_MODEL=""` is always rejected without fallback.

For dynamic OpenRouter routing, `openrouter/auto` and `openrouter/free` select the upstream `openrouter/auto` and `openrouter/free` IDs. The journal records the model that answered.

List models directly from any provider's `/models` endpoint:

```sh
./euler models              # ChatGPT models (bare slugs)
./euler models llama.cpp    # Local llama.cpp router models
./euler models ollama       # Local Ollama models
./euler models openrouter   # OpenRouter models
```

## Local inference (`llama.cpp`, Ollama, vLLM, LM Studio)

Start your local server (for example `llama-server` on `127.0.0.1:8080`, `llama serve` on `127.0.0.1:9931` with `LLAMA_BASE_URL=http://127.0.0.1:9931`, or `ollama serve` on `127.0.0.1:11434`), then run Euler with zero API key:

```sh
./euler models llama.cpp
./euler -m llama.cpp/qwen3-coder --thinking none "Fix the failing test"

./euler -m ollama/qwen2.5-coder:7b --thinking none "Explain main.py"

EULER_BASE_URL=http://127.0.0.1:8000/v1 ./euler -m openai-compatible/my-model --thinking none "Summarize"
```

- Cleartext `http://` is permitted only for loopback (`127.0.0.1`, `localhost`, `[::1]`). Euler pins cleartext `localhost` to `127.0.0.1`. Remote custom endpoints must use `https://`.
- Each worker receives only the credential/endpoint environment variables for its selected provider; credentials for other providers are never forwarded.
- Non-OpenAI providers accept `--thinking none` in addition to `low`, `medium`, `high`, and `xhigh`. Reasoning controls are sent on the wire for OpenAI (`reasoning.effort`), Anthropic (`thinking.budget_tokens`), Google Gemini 2.5+ (`thinkingBudget` / `thinkingLevel`, clamping `xhigh` to `HIGH`), and OpenRouter (`reasoning_effort`, including `"none"`); other `openai-completions` endpoints record the setting without sending an unstandardized parameter.
- For local/custom providers (`llama.cpp`, `ollama`, `openai-compatible`), Euler pins the normalized base URL in the journal and refuses live continuation if the endpoint changes or is missing. Data retention and logging depend on the chosen provider (`store:false` is sent on OpenAI Responses).

[Euler](../README.md) · [Coding](coding.md) · [Research](research.md) · [Integrations](clients.md)
