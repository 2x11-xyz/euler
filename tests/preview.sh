#!/usr/bin/env bash
# Build and qualify a local preview without touching installed binaries or journals.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -sm) != 'Linux aarch64' ]]; then
    echo 'Build this preview on Linux ARM64.' >&2
    exit 1
fi

name=euler-v0.1.0-alpha.1-linux-arm64
out=$PWD/target
mkdir -p "$out"
work=$(mktemp -d "$out/preview.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{benchmark,examples,tests,target}
cp ./*.blood package.lock "$work/"
cp benchmark/runner.blood "$work/benchmark/"
cp examples/visits.{json,jsonl} "$work/examples/"
cp tests/*.py "$work/tests/"
cd "$work"

blood test
blood build -o ./euler
blood build fixture.main -o target/test-host
for test in visits durability rpc coding turns inline_finish work stops stream; do
    python3 "tests/$test.py"
done

# Only these two files ship. Exercise the extracted archive, not the build tree.
mkdir -p "$name/examples"
cp euler "$name/"
cp examples/visits.jsonl "$name/examples/"
tar --owner=0 --group=0 --mtime=@0 -czf "$name.tar.gz" "$name"
sha256sum "$name.tar.gz" > "$name.tar.gz.sha256"
mkdir unpack
tar -xzf "$name.tar.gz" -C unpack
cd "unpack/$name"
test "$(env -i PATH='' ./euler --version)" = 'Euler v0.1.0-alpha.1'
welcome=$(env -i PATH='' ./euler)
printf '%s\n' "$welcome"
grep -Fq './euler verify examples/visits.jsonl' <<< "$welcome"
env -i PATH='' ./euler verify examples/visits.jsonl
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
