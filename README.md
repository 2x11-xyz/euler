# Euler

**Euler is a tiny agent harness for research and coding, built around provenance.**

Run one agent on a codebase or split an investigation across several.
You can trace each research finding back to its evidence and see which
explanations the agents ruled out along the way.

> **Using Rust Euler?** This alpha is a breaking replacement.
> [Keep your existing installation and try the two side by side](docs/development.md#coming-from-rust-euler).

## Getting started

This alpha ships one prebuilt binary, for **Linux ARM64** (glibc 2.36+).
[Download Euler v0.1.0-alpha.2](https://github.com/2x11-xyz/euler/releases/tag/v0.1.0-alpha.2) and extract the archive.

Prefer to [build from source](docs/development.md#build-from-source)? With Blood 0.0.26 and Clang 16+ on Linux,
run `blood build -o ./euler` in the checkout. Linux x86-64 builds are experimental.

From the extracted folder or the checkout, sign in with ChatGPT:

```sh
./euler login
```

From a trusted project directory, start Euler using the path to the binary:

```sh
/path/to/euler
```

Euler can edit files and run commands as you, without a sandbox.
Prompts and selected context go to OpenAI and use your ChatGPT quota.

Give it a task, for example:

> Find out why the build is failing, fix it, and show me how you verified the fix.

## Documentation

[Research](docs/research.md) · [Coding](docs/coding.md) · [Decisions](docs/decisions.md) · [Integrations](docs/clients.md) · [Development](docs/development.md)

Written in [Blood](https://github.com/anomalyco/blood). [MIT license](LICENSE).
