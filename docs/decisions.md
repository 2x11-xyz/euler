# Decisions

Use `evaluate` to compare actions offline, or [classify](#classify-with-a-decision-model) to ask a model structured questions.

## Evaluate a policy offline

Should you switch from B to A? From the extracted folder or a built checkout, run:

```sh
./euler evaluate examples/visits.jsonl examples/visits-policy.json
```

Look for `"action":"abstain"`. A leads after adjusting for time of day, but the [visits study](research.md#verify-a-run-offline) didn’t assign visitors at random.
The policy sets `"identified": false`. That is the author’s judgment, not a causal inference by Euler.

`evaluate` reads the journal without changing it or calling a model. Its JSON receipt includes the assumptions, utility model, outcome ID, action and available utilities. `journal_sha256` fingerprints the replayed entries in canonical JSON, not the raw file. Matching fingerprints let you compare policies on the same history; they don’t prove authenticity.

## Compare actions

To see how costs affect the choice, save this as `what-if.json`. It cites the same two findings but **assumes** a causal effect for illustration. The study does not establish these probabilities or payoffs.

```json
{
  "target": "Roll out A for one quarter",
  "refs": [10, 12],
  "identified": true,
  "rationale": "Hypothetical effect for a sensitivity analysis only",
  "ship_cost": 10,
  "experiment_cost": 5,
  "states": [
    {"probability_bp": 6000, "payoff": 100, "positive_bp": 8000},
    {"probability_bp": 4000, "payoff": -50, "positive_bp": 2000}
  ]
}
```

```sh
./euler evaluate examples/visits.jsonl what-if.json
```

| Action | Rule | Value in example |
| --- | --- | --- |
| `hold` | Baseline value of zero | `0` |
| `ship` | Expected incremental payoff minus `ship_cost` | `30` |
| `experiment` | Buys one binary signal (`positive_bp` per state), then chooses the better of `ship` and `hold` | `33.4` (30 + 8.4 information value − 5 cost) |

Here **experiment** wins at `33.4`. Raise `experiment_cost` to `20` and `ship` wins; then raise `ship_cost` to `110` and `hold` wins. An experiment must strictly beat both alternatives, and a tie between `ship` and `hold` favors `hold`. Omit `experiment_cost` and every `positive_bp` to compare only `ship` and `hold`.

### Policy rules and limits

- **Probabilities:** Positive `probability_bp` integers summing to `10000` basis points.
- **Payoffs and costs:** Integers in one shared unit and horizon (magnitude up to 10,000,000; nonnegative costs). Comparisons use exact integers and assume risk neutrality.
- **Unidentified effects:** When `identified` is `false`, omit `states` and costs.
- **Scope of checks:** Euler checks that `refs` cite distinct terminal findings in the journal, **not** your identification, posterior, or business assumptions.

## Classify with a decision model

`classify` sends your entire `state` object and `questions` in one **paid API request**. Redact them first. ChatGPT sign-in doesn’t cover this call.

The bundled `examples/triage.json` targets `openai/gpt-6-luna` and asks three questions about visits versus unique buyers: `bool` `supported`, `choice` `route`, and `score` `risk`. With `OPENAI_API_KEY` set in the environment:

```sh
./euler classify examples/triage.json
```

The response contains `answers` named `supported`, `route` and `risk`. Read them by name, not array position.

### Supported models and keys

| `model` | Environment variable | Provider docs |
| --- | --- | --- |
| `openai/gpt-6-luna` | `OPENAI_API_KEY` (not ChatGPT sign-in) | [OpenAI](https://developers.openai.com/api/docs/guides/decisions) |
| `typesafe/jev-1.16.0` | `TYPESAFE_API_KEY` (direct, pinned version) | [TypeSafe](https://docs.typesafe.ai/api/system-one) |
| `opencode/gemini-decision-1`, `opencode/gpt-6-luna-decision`, `opencode/jev-1.14` | `OPENCODE_API_KEY` (Console) | [OpenCode](https://opencode.ai/docs/console/models) |

For direct Jev with 1Password, copy `examples/triage.json` to `triage.json`, set `model` to `typesafe/jev-1.16.0`, and inject the secret for that command only (no global export or `.env` file):

```sh
TYPESAFE_API_KEY='op://VAULT/TypeSafe/credential' op run -- ./euler classify triage.json
```

### Question types

Supply 1–32 uniquely named questions, each with `instructions`. Use 1–64 ASCII letters, digits, `_` or `-` for each name.

| Type | Options | Output |
| --- | --- | --- |
| `bool` | None | Probability of `true` |
| `choice` | 2–32 distinct `options` | Selected label, probability per option, confidence |
| `score` | 2–10 ordered `options` (lowest level first) | Fractional zero-based score, confidence |

### Security, limits, and offline replay

- **Transport and privacy:** Requests use native HTTPS without redirects or inherited proxies. Keep credentials in the environment, never in the spec.
- **Interpretation:** Outputs are model estimates, not calibrated scientific priors or permission to act. The caller decides how to use them.
- **Validation and size:** The compact spec is capped at 256 KiB (the provider-specific request may be larger). `model` names the requested classifier; a conflicting model ID in the response fails the batch.
- **Journal and tokens:** The CLI writes JSON to stdout and saves a private journal. Running `./euler verify` on that printed journal path replays the same predictions offline without credentials or network access. Results include `input_tokens` when the provider reports an unsigned count; an omitted count means unknown, not free.

### Classify over RPC

Over `./euler rpc JOURNAL.jsonl --live`, send `classify` with the same spec as `params` instead of `start`, using a new journal per batch. Entry `1` reserves the single attempt and pins the request before launch. Poll `status` until running stops, then call `results` if `outcome` is `2` (entry `2` holds the validated answers). `cancel` stops local work. A failed, refused, or interrupted batch has no usable result, may have consumed quota, and is never retried or resumed—inspect `status` before choosing to start a new batch.

[Euler](../README.md) · [Research](research.md) · [Integrations](clients.md)
