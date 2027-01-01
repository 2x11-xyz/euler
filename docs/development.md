# Development

Build the alpha on Linux with Git, Clang 18+ on ARM64 (16+ on x86-64) and [Blood](https://github.com/anomalyco/blood#get-started).
Blood fetches and links the AWS-LC TLS backend at build time. Its TLS integration is [unaudited](https://github.com/anomalyco/blood/releases/tag/v0.0.30); use this preview for evaluation, not production.

## Build from source

Linux ARM64 is the only tested platform and the only one with a
[prebuilt binary](https://github.com/2x11-xyz/euler/releases) (glibc 2.36+).
Linux x86-64 builds are experimental. Euler relies on Linux’s `/proc`, so it
doesn’t run natively on macOS or Windows.

Euler pins Blood **0.0.30**. If you already use Blood, run `blood toolchain install 0.0.30`
to add that version alongside your current one. Otherwise, install it for your user:

```sh
curl -fsSL https://blood-lang.org/install.sh | sh -s -- --version 0.0.30
export PATH="$HOME/.blood/bin:$PATH"
```

Clone the current source, build `./euler`, and check the binary:

```sh
git clone --depth 1 https://github.com/2x11-xyz/euler.git euler-alpha
cd euler-alpha
blood build -o ./euler
./euler --version
```

The version comes from your checkout and may be newer than the published binary.
You can now [start coding](coding.md) with the absolute path to `./euler`, or
[inspect the sample investigation offline](research.md#verify-a-run-offline).
Neither requires installing Euler on your `PATH`.

## Embedding Euler

The workspace builds one executable. No daemon or separate package installation is needed.

- [`packages/euler-ai`](../packages/euler-ai) (`euler_ai`) depends only on Blood's `http` package. Use `selected_model`, `provider_info` and `catalog` for discovery. `generate` takes a `TextRequest` with a plain model ID, a token and a caller-provided `Output` service for [stream events](clients.md#stream-one-text-reply). `Stdout` is one implementation. It does not load a ChatGPT session, run tools or access a journal.
- [`packages/euler-core`](../packages/euler-core) (`euler_core`) adds agent runs, tool execution, authentication, replay and recovery. `Session.new()` supports in-memory manual JSON-RPC requests, `entry(id)` and replay without host services. The embedding application owns durability. See [the consumer test](../tests/embedded.blood).
- The root `euler` application parses arguments, handles terminal input and supplies native services. Both `euler.main` and the separate `fixture.main` test host use the same parser and `Interaction` implementation. `euler_core.run_command` takes a typed `Command` instead of raw arguments; the core retains journal locks, approval tokens and recovery. Offline replay needs no network services.

To consume a package in another Blood 0.0.30 workspace, include its directory as a member (include both siblings for core) and use the corresponding `Dep` in [package.blood](../package.blood). Copy the HTTP grants from [workspace.blood](../workspace.blood). For AI alone, with no direct `tls` dependency, add `Grant { via: ["http", "tls"], source: .Blood, caps: [.Fs] }`. Run `blood pkg lock`. The capability ceilings include `http`'s transitive requirements; a pure call does not require providing those services.

The Chat Completions, Anthropic and Gemini adapters live in `completions.blood`, `anthropic.blood` and `gemini.blood` in `packages/euler-ai/src/`. They emit Responses-shaped events across the worker pipe. Keeping this boundary lets the supervisor retain usage before a late failure and validate output independently of the worker. Direct text streaming bypasses that translation.

## Offline process tests

With Python 3.10+ and the `./euler` you just built, run the visits test:

```sh
python3 tests/visits.py
```

It recalculates the conversion rates, replays the experiment with one and two
workers at a time, and checks that Euler rejects invalid citations.

For the other process tests, build the test host from `src/test_host.blood`.
Only this executable looks for a local test provider.

```sh
mkdir -p target
blood build fixture.main -o target/test-host
```

| To test | Run |
| --- | --- |
| Approvals and interrupted commands | `python3 tests/coding.py` |
| Follow-ups and reconnects | `python3 tests/turns.py` |
| Context limits | `python3 tests/context.py` |
| Crash recovery with a local provider | `python3 tests/durability.py` |
| Optional MCP resources (requires `mcp>=1.24,<2`) | `python3 tests/acp_resources.py` |

### Live crash test (spends quota)

Sign in with `./euler login` first. This version of the test strips `OPENAI_API_KEY` by default so it only spends your ChatGPT quota (pass `--api-key` to opt into API-key billing instead):

```sh
python3 tests/durability.py --live
```

This sends the synthetic visits to OpenAI and authorizes up to seven launches, including two potentially charged retries. It kills Euler halfway through, stops its local children, checks the retry gate, and compares the recovered report with offline replay. Stopping a local process cannot guarantee the provider stopped or refunded a call. The temporary journal is deleted on exit.

## Build the preview

To package the release on Linux ARM64, you also need Python 3.10+, Bash, GNU `tar`, `gzip` and `sha256sum`.

```sh
bash tests/preview.sh
(cd target && sha256sum -c euler-v0.1.0-alpha.3-linux-arm64.tar.gz.sha256)
```

The script builds in a temporary directory, runs the Blood and offline process
tests, then checks the extracted archive. It skips the optional MCP test.
It writes the archive and checksum to `target/` without installing Euler.

The download includes `euler`, `examples/visits.jsonl`, `examples/visits-policy.json`
and `examples/triage.json`. The live visits input, integrations and tests are in the source checkout.

## v0.1 success criteria

A new user can inspect a real trace in one command without setup beyond the binary and example. Every new option must justify the extra step it asks of them.

### One experiment

A client submits four tasks over local JSON-RPC, allows two workers at a time, then disconnects. Each worker gets the same 200 synthetic visits (one unique ID per visit), its own assignment, and no sibling context. The parent receives their findings and must reconcile them.

| Conversions / visits | A | B |
| --- | ---: | ---: |
| Morning | 9 / 10 | 72 / 90 |
| Evening | 18 / 90 | 1 / 10 |

1. Pool the visits. B leads, 73% to 27%.
2. Split by time. A leads in the morning (90% vs 80%) and evening (20% vs 10%).
3. Investigate duplicate visits. Reject that explanation: 200 distinct IDs.
4. Give morning and evening equal weight. A leads, 55% to 45%.

The parent must cite all four results, explain the reversal by the different traffic mixes, and avoid claiming a causal effect. The rejected duplicate hypothesis is as much a part of the result as the winning explanation.

### What must pass

- **Program the work.** The caller supplies N distinct tasks and a concurrency limit, not a prompt asking a model to delegate. Run the fixture serially and with two slots. No cross-worker context leaks. Each task has one terminal outcome. Retrying the same submission after a lost reply creates no new run.
- **Trace the decisions.** Before dispatch, persist the agent, causal links, and exact version of the redacted inputs, including which evidence was visible. For each conclusion, rejection, or revision, record the actor's stated choice, concise basis, and evidence references. Keep prior decisions. Reject a citation to a future result, an unseen sibling result, or content omitted from that call, even if its ID exists. A citation proves visibility, not that the evidence supports the claim.
- **Preserve what was actually exposed.** Keep provider-authorized reasoning artifacts at their available fidelity, separate from stated decisions. Test readable summaries, opaque items, and no reasoning. Never invent missing thoughts, render opaque items as text, or persist a seeded secret. One append-only history supplies the transcript and bounded working context; neither can rewrite it.
- **Bound the whole run.** Parent and children share one budget. The alpha enforces an attempt limit. The following monetary guarantee remains a **v0.1 requirement**, not a preview feature: reserve a worst-case charge before each priced call. At every step, settled plus reserved cost stays within the cap, including after restart. Under a cost cap, reject unpriceable calls. Exhaustion stops new work with a recorded reason. Cancellation reaches every child.
- **Survive interruption.** Reconnect from a durable cursor without gaps in the reconstructed history. Stop Euler after a tool changes a file but before its result is recorded. Recovery must flag the outcome as unknown and never silently repeat the write. A client can inspect and resolve the interruption without restarting the experiment.

**Release test:** Replay fixed provider responses offline, including the failure cases. Give a fresh verifier only the event log and referenced artifacts. It must reproduce the numbers, trace each conclusion to the inputs the deciding agent saw, recover the dead end, and reject a tampered citation. No model calls or tool execution during audit. Separately, exercise one real streaming provider on Linux ARM64. Report live answer quality separately from runtime correctness.

## The subtraction rule

Before adding a feature, name the acceptance test that fails without it. If nothing fails, leave it out. Apply the same test to what already exists.

Start with one machine, one RPC protocol, one provider, and flat fan-out. Blood owns the runtime; the [Rust implementation](https://github.com/2x11-xyz/euler/tree/rust-final) is a behavioral reference, not a dependency. A TUI, provider catalog, hierarchical swarms, and separate orchestration framework are not required to pass this test.

## Coming from Rust Euler

> [!WARNING]
> **Breaking change: this replaces Rust Euler.** Versioning starts over at **v0.1.0-alpha.1**. The name and repository are the same; the runtime is new. The old CLI, configuration, login, sessions, extension SDK, and sandbox profiles do **not** carry over. There is no automatic migration. Commands run as your user **without a sandbox**. Use trusted projects only.

Keep your existing Rust binary installed. The [original documentation and source](https://github.com/2x11-xyz/euler/tree/rust-final) and [Rust v0.1.7 downloads](https://github.com/2x11-xyz/euler/releases/tag/v0.1.7) remain available.

To try this alpha side by side, extract it into a separate folder and run `./euler` there (or invoke it by absolute path). Do not replace `euler` on your `PATH` or point existing automation at the new executable.

[Euler](../README.md) · [Research](research.md) · [Integrations](clients.md)
