# Euler

Read the acceptance test in `README.md` first. Keep the runtime in Blood.

Ease of use is a release criterion. A new user should get a useful result in one command with no account or configuration. Keep the common path short, make errors actionable and test the actual first-run experience. Prefer subtraction: before adding a primitive, name the observable guarantee that fails without it.

## Planning and decisions

For planning, investigations and consequential design decisions, get independent assessments from both reviewers below: agy (Gemini Neon, high) and Pi (GPT-6.3 Astra, high). Give each the same goal, constraints, evidence, smallest alternative and proposed test, without the other’s verdict. Ask what to remove and what would falsify the choice. Record the decision, tradeoff and any material disagreement in the issue or PR, not a second project log.

## Every code PR

Before opening or updating a code PR, get **two independent, read-only reviews** of the same final diff against its base. Give each reviewer the objectives, diff, relevant context and verification results, not the other review. A planning consultation is not a review. Reviewers do not delegate further.

- Pi: `pi --model openai-codex/gpt-6.3-astra --thinking high --no-session --no-mcp --tools read,grep,find,ls -p '<review task>'`
- agy: `agy --model gemini-4-neon-high --effort high --mode plan --print '<review task>'`

Ask both for concrete defects, missing failure cases and removable complexity. Focus on evidence integrity, recovery, permission boundaries and resource limits. Never include secrets or private run payloads in review material.

Resolve findings, rerun affected checks and have both reviewers assess any changed code. In the PR, identify the reviewed revision, both verdicts, fixes and reasons for declined findings. If either reviewer is unavailable, report the blocker; do not silently substitute a model or claim the gate passed.
