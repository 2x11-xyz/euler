# Euler

Read the acceptance test in `README.md` first. Keep the runtime in Blood.

## Product criteria

1. **Low friction out of the box.** Euler must be as easy to use headlessly as `pi`: plain-text stdout by default (`--json` when structured output is wanted), stdin prompt support, `-c`/`--continue` follow-ups, `OPENAI_API_KEY` or `./euler login`, and zero unnecessary halts or ceremony. A new user should get a useful result in one command. Test the actual first-run experience.
2. **Highly performant and 100% reliable.** Never strand a run on recoverable errors (missing binaries, killed timeouts, malformed model JSON, or benign provider SSE events). Recover in-budget where the outcome is known; reserve human resolution strictly for genuinely ambiguous workspace or billing states.
3. **Provenance first.** Keep research citation visibility, replay validation, and durable write-ahead journals rock-solid and honest about what they prove.
4. **Security and sandboxing are add-ons.** Do not rebuild sandboxes, permission matrices, guardian models, or pseudo-security handcuffs inside an unsandboxed core. Keep real credential hygiene (scrub secrets from child commands, private token storage) and expose narrow hooks (such as `EULER_EXEC` and RPC) so isolation can be layered on externally.

Prefer subtraction: before adding a primitive or refusal, name the observable guarantee that fails without it.

## Planning and decisions

For planning, investigations and consequential design decisions, get independent assessments from both reviewers below: agy (Gemini Neon, high) and Pi (GPT-6.3 Astra, high). Give each the same goal, constraints, evidence, smallest alternative and proposed test, without the other’s verdict. Ask what to remove, what adds user friction, and what would falsify the choice. Record the decision, tradeoff and any material disagreement in the issue or PR, not a second project log.

## Every code PR

Before opening or updating a code PR, get **two independent, read-only reviews** of the same final diff against its base. Give each reviewer the objectives, diff, relevant context and verification results, not the other review. A planning consultation is not a review. Reviewers do not delegate further.

- Pi: `pi --model openai-codex/gpt-6.3-astra --thinking high --no-session --no-mcp --tools read,grep,find,ls -p '<review task>'`
- agy: `agy --model gemini-4-neon-high --effort high --mode plan --print '<review task>'`

Ask both for concrete defects, **added user friction**, missing failure cases and removable complexity. Reject unnecessary halts, crippled tool environments, and unrecoverable states alongside bugs in evidence integrity, recovery and resource limits. Never include secrets or private run payloads in review material.

Resolve findings, rerun affected checks and have both reviewers assess any changed code. In the PR, identify the reviewed revision, both verdicts, fixes and reasons for declined findings. If either reviewer is unavailable, report the blocker; do not silently substitute a model or claim the gate passed.
