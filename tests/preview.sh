#!/usr/bin/env bash
# Build and qualify a local preview without touching installed binaries or journals.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -sm) != 'Linux aarch64' ]]; then
    echo 'Build this preview on Linux ARM64.' >&2
    exit 1
fi

name=euler-v0.1.0-alpha.3-linux-arm64
out=$PWD/target
mkdir -p "$out"
work=$(mktemp -d "$out/preview.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{examples,integrations,tests,target}
cp integrations/*.py "$work/integrations/"
cp package.blood workspace.blood package.lock "$work/"
cp -R src packages "$work/"
cp examples/{visits.json,visits.jsonl,visits-policy.json,triage.json} "$work/examples/"
cp tests/*.blood tests/*.py "$work/tests/"
cd "$work"

blood check
blood lint
blood test
blood build -o ./euler
blood build fixture.main -o target/test-host
for test in visits durability rpc coding turns inline_finish work stops stream classify delegation context replacements batch acp_agent acp_history low_friction multi_provider; do
    python3 "tests/$test.py"
done

# Exercise the extracted archive, not the build tree.
mkdir -p "$name/examples"
cp euler "$name/"
cp examples/{visits.jsonl,visits-policy.json,triage.json} "$name/examples/"
tar --sort=name --owner=0 --group=0 --mtime=@0 -cf - "$name" | gzip -n > "$name.tar.gz"
sha256sum "$name.tar.gz" > "$name.tar.gz.sha256"
mkdir unpack
tar -xzf "$name.tar.gz" -C unpack
cd "unpack/$name"
test "$(env -i PATH='' ./euler --version)" = 'Euler v0.1.0-alpha.3'
welcome=$(env -i PATH='' ./euler)
printf '%s\n' "$welcome"
grep -Fq './euler verify examples/visits.jsonl' <<< "$welcome"
env -i PATH='' ./euler verify examples/visits.jsonl
env -i PATH='' ./euler evaluate examples/visits.jsonl examples/visits-policy.json |
    python3 -c 'import json, sys; sys.exit(json.load(sys.stdin)["action"] != "abstain")'
env -i PATH='' ./euler -h > short-help
env -i PATH='' ./euler --help | cmp short-help -
mkdir "$work/home"
if env -i HOME="$work/home" PATH='' ./euler 'Explain this project' 2> login-error; then
    echo 'Unexpected success without signing in' >&2
    exit 1
fi
grep -Fq 'euler login' login-error
test ! -e "$work/home/.local/share/euler/runs"
cd "$work"
mv "$name.tar.gz" "$name.tar.gz.sha256" "$out/"
echo "Preview: $out/$name.tar.gz"
