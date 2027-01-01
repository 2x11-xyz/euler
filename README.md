# Euler

**Euler is a tiny agent harness for research and coding, built around provenance.**

Run one agent on a codebase or split an investigation across several.
You can trace each research finding back to its evidence and see which
explanations the agents ruled out along the way.

> **Using Rust Euler?** This alpha is a breaking replacement.
> [Keep your existing installation and try the two side by side](docs/development.md#coming-from-rust-euler).

## Getting started

**Build from source (`v0.1.0-alpha.3`, recommended for the workflow below):** with Blood 0.0.26 and Clang 16+ on Linux,
run `blood build -o ./euler` in the checkout ([build instructions](docs/development.md#build-from-source)).
Linux ARM64 is tested; Linux x86-64 builds are experimental.

> **Prebuilt binary notice:** The latest published GitHub release archive is currently
> [v0.1.0-alpha.2](https://github.com/2x11-xyz/euler/releases/tag/v0.1.0-alpha.2) (Linux ARM64, glibc 2.36+), which
> **predates** `OPENAI_API_KEY` coding auth, `-c`/`--continue`, plain-text redirected stdout, and the `EULER_EXEC`
> sandbox wrapper hook. Do **not** rely on `EULER_EXEC` with `v0.1.0-alpha.2`; build from this checkout until
> `v0.1.0-alpha.3` is published.

From the checkout, sign in with ChatGPT, export any supported provider API key (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `OPENCODE_API_KEY`, etc.), or point at local `llama.cpp` / Ollama (`./euler providers`):

```sh
./euler login
```

From a trusted project directory, run a headless task or start an interactive session:

```sh
/path/to/euler "Find out why the build is failing, fix it, and show me how you verified the fix."
/path/to/euler -c "Add a regression test for that fix."
/path/to/euler -m anthropic/claude-sonnet-4-6 "Explain the retry logic"
/path/to/euler -m llama.cpp/qwen3-coder --thinking none "Summarize this repo"
```

Euler prints plain text to stdout (`--json` for JSON), reads piped stdin prompts, edits files and runs commands as you without a sandbox (set `EULER_EXEC="..."` to wrap commands in a sandbox like `bwrap`, or `EULER_ASK=1` to confirm each action).
Prompts and selected context go only to the chosen provider ([supported providers and local inference](docs/providers.md)).

## Documentation

[Providers](docs/providers.md) · [Research](docs/research.md) · [Coding](docs/coding.md) · [Decisions](docs/decisions.md) · [Integrations](docs/clients.md) · [Development](docs/development.md)

Written in [Blood](https://github.com/anomalyco/blood). [MIT license](LICENSE).
