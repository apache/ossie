#!/usr/bin/env bash
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

# Verifies an Apache Ossie source release candidate: checksum, signature,
# archive layout, LICENSE/NOTICE/DISCLAIMER, binary files and license headers,
# and optionally the test suites and a comparison with the git tag.
# See dev/release/README.md.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
DEFAULT_KEYS="https://downloads.apache.org/incubator/ossie/KEYS"

usage() {
  cat <<EOF
Usage: $(basename "$0") [-k <keys>] [-g <git-ref>] [-n] [-t] <dir> <release>

Verifies apache-ossie-<release>-src.tar.gz and its .asc and .sha512 files in
<dir>.

  <dir>      Directory holding the downloaded release candidate files.
  <release>  Release version as named in ATR, e.g. 0.3.0-incubating.
  -k <keys>  KEYS file path or URL to verify the signature against
             (default: $DEFAULT_KEYS).
  -g <ref>   Also check that the archive holds exactly the files of <ref>
             (e.g. the RC tag) in this git clone, less export-ignore paths.
  -n         Skip the signature check, for unsigned dry-run archives. Only
             these may carry a development version such as 0.3.0.dev0.
  -t         Also run the test suites from the extracted archive (needs uv).
             They run only if the checksum and signature checks passed.
EOF
}

KEYS="$DEFAULT_KEYS"
GIT_REF=""
CHECK_SIGNATURE=true
RUN_TESTS=false

while getopts "k:g:nth" opt; do
  case "$opt" in
    k) KEYS="$OPTARG" ;;
    g) GIT_REF="$OPTARG" ;;
    n) CHECK_SIGNATURE=false ;;
    t) RUN_TESTS=true ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 1 ;;
  esac
done
shift $((OPTIND - 1))

if [ $# -ne 2 ]; then
  usage >&2
  exit 1
fi

DIR="$(cd "$1" && pwd)"
RELEASE="$2"
if [[ "$RELEASE" != *-incubating ]]; then
  echo "ERROR: '$RELEASE' is not a podling release version such as 0.3.0-incubating." >&2
  exit 1
fi
VERSION="${RELEASE%-incubating}"
NAME="apache-ossie-${RELEASE}-src"
ARCHIVE="${NAME}.tar.gz"

WORK_DIR="$(mktemp -d)"
cleanup() {
  # gpg starts a gpg-agent and an scdaemon for the throwaway keyring, and they
  # outlive the deletion of their home directory.
  if [ -d "$WORK_DIR/gnupg" ]; then
    gpgconf --homedir "$WORK_DIR/gnupg" --kill all 2> /dev/null || true
  fi
  rm -rf "$WORK_DIR"
}
trap cleanup EXIT

failures=0
# Cleared when the checksum or the signature does not verify. The archive is
# then untrusted, and no code from it is run.
verified=true
pass() { echo "  OK    $*"; }
fail() { echo "  FAIL  $*"; failures=$((failures + 1)); }
fail_integrity() { fail "$@"; verified=false; }
warn() { echo "  WARN  $*"; }

echo "Verifying $ARCHIVE in $DIR"

echo "Release version"
if [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  pass "$RELEASE is a final version"
elif [ "$CHECK_SIGNATURE" = false ]; then
  warn "$RELEASE is not a final version, accepted for an unsigned dry run"
else
  fail "$RELEASE is a development or pre-release version, not a release"
fi

echo "Files"
for f in "$ARCHIVE" "$ARCHIVE.sha512" "$ARCHIVE.asc"; do
  if [ "$f" = "$ARCHIVE.asc" ] && [ "$CHECK_SIGNATURE" = false ]; then
    continue
  fi
  if [ -f "$DIR/$f" ]; then pass "$f"; else fail "$f is missing"; fi
done
if [ ! -f "$DIR/$ARCHIVE" ]; then
  echo "Cannot continue without $ARCHIVE."
  exit 1
fi

echo "Checksum"
expected="$(awk '{print $1; exit}' "$DIR/$ARCHIVE.sha512" 2>/dev/null || true)"
if command -v sha512sum &> /dev/null; then
  actual="$(sha512sum "$DIR/$ARCHIVE" | awk '{print $1}')"
else
  actual="$(shasum -a 512 "$DIR/$ARCHIVE" | awk '{print $1}')"
fi
if [ -n "$expected" ] && [ "$expected" = "$actual" ]; then
  pass "SHA-512 matches"
else
  fail_integrity "SHA-512 does not match $ARCHIVE.sha512"
fi

if [ "$CHECK_SIGNATURE" = true ]; then
  echo "Signature"
  # Use a throwaway keyring so only the project's published KEYS are trusted
  # and the voter's own keyring is left untouched.
  export GNUPGHOME="$WORK_DIR/gnupg"
  mkdir -m 700 "$GNUPGHOME"
  if [[ "$KEYS" =~ ^https?:// ]]; then
    curl -sSfL -o "$WORK_DIR/KEYS" "$KEYS" || {
      fail_integrity "could not download $KEYS (pass -k with the KEYS file from ATR)"
      KEYS=""
    }
  elif [ -f "$KEYS" ]; then
    cp "$KEYS" "$WORK_DIR/KEYS"
  else
    fail_integrity "KEYS file $KEYS does not exist"
    KEYS=""
  fi
  if [ -n "$KEYS" ]; then
    gpg --batch --quiet --import "$WORK_DIR/KEYS" 2> /dev/null || true
    if gpg --batch --status-fd 3 --verify "$DIR/$ARCHIVE.asc" "$DIR/$ARCHIVE" \
        2> "$WORK_DIR/gpg.log" 3> "$WORK_DIR/gpg.status"; then
      pass "$(grep -m1 'Good signature' "$WORK_DIR/gpg.log" | sed 's/^gpg: //')"
      # Any key in KEYS verifies, so print the primary key's fingerprint for the
      # voter to match against the release manager's key named in the vote.
      fingerprint="$(awk '$2 == "VALIDSIG" { print (NF >= 12 ? $12 : $3); exit }' "$WORK_DIR/gpg.status")"
      echo "        Primary key fingerprint: ${fingerprint:-<unknown>}"
    else
      sed 's/^/        /' "$WORK_DIR/gpg.log"
      fail_integrity "signature does not verify against $KEYS"
    fi
  fi
fi

echo "Archive layout"
mkdir "$WORK_DIR/src"
tar -xzf "$DIR/$ARCHIVE" -C "$WORK_DIR/src"
roots="$(ls -A "$WORK_DIR/src")"
if [ "$roots" = "$NAME" ]; then
  pass "single top-level directory $NAME/"
else
  fail "expected only $NAME/ at the top level, found: $(echo "$roots" | tr '\n' ' ')"
fi
SRC="$WORK_DIR/src/$NAME"
if [ ! -d "$SRC" ]; then
  echo "Cannot continue without $NAME/."
  exit 1
fi
links="$(find "$SRC" -type l)"
if [ -z "$links" ]; then pass "no symbolic links"; else fail "symbolic links: $links"; fi

echo "Legal files"
for f in LICENSE NOTICE DISCLAIMER; do
  if [ -f "$SRC/$f" ]; then pass "$f"; else fail "$f is missing from $NAME/"; fi
done
# The Python packages ship copies, as their builds cannot reach the root files.
for dir in python ost; do
  for f in LICENSE NOTICE DISCLAIMER; do
    if [ ! -f "$SRC/$dir/$f" ]; then
      fail "$dir/$f is missing"
    elif [ ! -f "$SRC/$f" ] || ! cmp -s "$SRC/$f" "$SRC/$dir/$f"; then
      fail "$dir/$f differs from $f"
    else
      pass "$dir/$f matches $f"
    fi
  done
done
if [ -f "$SRC/NOTICE" ]; then
  notice="$(tr -s '[:space:]' ' ' < "$SRC/NOTICE")"
  for line in \
    "Apache Ossie (incubating)" \
    "The Apache Software Foundation" \
    "This product includes software developed at The Apache Software Foundation"; do
    if [[ "$notice" == *"$line"* ]]; then pass "NOTICE: $line"; else fail "NOTICE lacks: $line"; fi
  done
  year="$(date +%Y)"
  if [[ ! "$notice" =~ Copyright\ ([0-9]{4}-)?$year\  ]]; then
    warn "NOTICE copyright does not include $year"
  fi
fi

echo "Binary files"
# Source releases must not contain compiled code; images are expected.
binaries=""
while IFS= read -r -d '' f; do
  case "$f" in
    *.png|*.jpg|*.jpeg|*.gif|*.ico|*.svg) continue ;;
  esac
  # An empty pattern matches blank lines too; -I makes a binary file not match.
  if ! grep -Iq '' "$f"; then
    binaries="$binaries ${f#"$SRC/"}"
  fi
done < <(find "$SRC" -type f -size +0 -print0)
if [ -z "$binaries" ]; then pass "no binary files other than images"; else fail "binary files:$binaries"; fi

if [ -n "$GIT_REF" ]; then
  echo "Git comparison"
  mkdir "$WORK_DIR/git"
  if git -C "$REPO_DIR" -c core.autocrlf=false -c core.eol=lf archive --format=tar "$GIT_REF" \
      | tar -xf - -C "$WORK_DIR/git"; then
    # Compared before the tests run, as they write into the extracted tree.
    if diff -r "$WORK_DIR/git" "$SRC" > "$WORK_DIR/diff.log"; then
      pass "archive matches $GIT_REF ($(git -C "$REPO_DIR" rev-parse "$GIT_REF^{commit}"))"
    else
      head -40 "$WORK_DIR/diff.log" | sed 's/^/        /'
      fail "archive differs from $GIT_REF"
    fi
  else
    fail "could not read $GIT_REF from $REPO_DIR"
  fi
fi

echo "License headers (Apache RAT)"
# RAT runs from this clone's dev/check-license rather than the archive's, so the
# archive does not check itself and no code from it runs. It reads the archive's
# own .rat-excludes, as ATR does.
rat_status=0
"$REPO_DIR/dev/check-license" "$SRC" > "$WORK_DIR/rat.log" 2>&1 || rat_status=$?
if [ "$rat_status" -eq 0 ]; then
  pass "all files have license headers"
else
  # Drop JVM and logging noise that newer JDKs print around RAT's report.
  grep -v -e 'three-letter time zone ID' -e '^SLF4J' "$WORK_DIR/rat.log" | sed 's/^/        /'
  if [ "$rat_status" -eq 2 ]; then
    fail "Apache RAT did not run"
  else
    fail "Apache RAT reported files without license headers"
  fi
fi

if [ "$RUN_TESTS" = true ]; then
  echo "Tests"
  if [ "$verified" = false ]; then
    fail "not run: the tests would run code from an archive that failed checksum or signature verification"
  else
    run() {
      if (cd "$SRC" && "$@") > "$WORK_DIR/test.log" 2>&1; then
        pass "$*"
      else
        tail -20 "$WORK_DIR/test.log" | sed 's/^/        /'
        fail "$*"
      fi
    }
    # Mirrors the steps of .github/workflows/validation-ci.yml, except the run
    # on the declared sqlglot minimum. Keep the two lists in sync.
    run uv run validation/test_validate.py
    run uv run --with pytest --with pyyaml --with jsonschema --with sqlglot -m pytest validation/tests/
    run uv run --with pytest --with pytest-snapshot --with jsonschema --with ./python -m pytest python/tests/
    run uv run --with pytest -m pytest scripts/tests/
    run uv run scripts/generate-spec-types.py --check
    run uv run validation/validate.py examples/tpcds_semantic_model.yaml
    run uv run validation/validate.py examples/flights.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/flights.ontology.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/flights.semantic_model.yaml
    run uv run validation/validate.py examples/flights.mapping.yaml --schema ontology/mapping.json
    run uv run validation/validate.py examples/renamed_fields.yaml
    run uv run validation/validate.py examples/dataset_sources.yaml
    run uv run validation/validate.py examples/minimal.yaml
    run uv run validation/validate.py examples/minimal.json
    run uv run validation/validate.py examples/foaf_owl_import.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/sap_business_partner.ontology.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/sap_business_partner.semantic_model.yaml
    run uv run validation/validate.py examples/sap_business_partner.mapping.yaml --schema ontology/mapping.json
    run uv run validation/validate.py examples/security_operations.ontology.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/security_operations.semantic_model.yaml
    run uv run validation/validate.py examples/security_operations.mapping.yaml --schema ontology/mapping.json
    run uv run validation/validate.py examples/people.ontology.yaml --schema ontology/ontology.json
    run uv run validation/validate.py examples/people.semantic_model.yaml
    run uv run validation/validate.py examples/people.mapping.yaml --schema ontology/mapping.json
  fi
fi

echo
if [ "$failures" -eq 0 ]; then
  echo "All checks passed for $ARCHIVE."
else
  echo "$failures check(s) failed for $ARCHIVE."
  exit 1
fi
