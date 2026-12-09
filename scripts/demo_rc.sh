#!/bin/sh
# demo_rc.sh — Full TTY ceremony driving the REAL CLI.
#
# This script runs the complete RunSpecimen lifecycle:
#   approve → preflight → run → postflight → verify
#
# It is adversarial: after approval, it deliberately modifies source to prove
# that preflight blocks drifted provenance. It then restores the source and
# continues to verify the receipt.
#
# Requirements:
#   - runspecimen must be installed (pip install runspecimen)
#   - Must run on a real TTY (you will type APPROVE interactively)
#   - Git checkout with examples/demo_contract.json and work/compute.py
#
# This is NOT a fake demo. It drives the same CLI ceremony as production.
# See docs/QUICKSTART.md for step-by-step instructions.
#
# Typical time: Under 1 minute (including interactive approval).
set -eu

repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
demo_dir=$(mktemp -d "${TMPDIR:-/tmp}/runspecimen-demo.XXXXXX")
mkdir -p "$demo_dir/work" "$demo_dir/outputs"
cp "$repo_dir/examples/demo_contract.json" "$demo_dir/contract.json"
cp "$repo_dir/work/compute.py" "$demo_dir/work/compute.py"

echo ""
echo "=== RunSpecimen RC Demo ==="
echo "Workspace: $demo_dir"
echo "This runs the REAL CLI ceremony (not a simulation)."
echo ""

echo "--- Step 1: doctor + validate ---"
runspecimen doctor --workspace "$demo_dir"
runspecimen validate --workspace "$demo_dir" --contract "$demo_dir/contract.json"

echo ""
echo "--- Step 2: approve (TTY required; type APPROVE) ---"
runspecimen approve --workspace "$demo_dir" --contract "$demo_dir/contract.json"

echo ""
echo "--- Step 3: adversarial source-drift test ---"
cp "$demo_dir/work/compute.py" "$demo_dir/work/compute.original.py"
printf '\n# deliberate provenance drift\n' >> "$demo_dir/work/compute.py"
echo "Modified source after approval; preflight should refuse:"
if runspecimen preflight --workspace "$demo_dir" --contract "$demo_dir/contract.json"; then
  echo "ERROR: source drift was not refused" >&2
  exit 1
else
  echo "✓ Expected refusal: source drift was blocked."
fi
mv "$demo_dir/work/compute.original.py" "$demo_dir/work/compute.py"

echo ""
echo "--- Step 4: preflight (source restored) ---"
runspecimen preflight --workspace "$demo_dir" --contract "$demo_dir/contract.json"

echo ""
echo "--- Step 5: run (execute the approved command) ---"
runspecimen run --workspace "$demo_dir" --contract "$demo_dir/contract.json"

echo ""
echo "--- Step 6: postflight (assert outcomes, issue certificate) ---"
runspecimen postflight --workspace "$demo_dir" --contract "$demo_dir/contract.json"

echo ""
echo "--- Step 7: verify (recalculate hashes, compare receipt) ---"
runspecimen verify --workspace "$demo_dir" --contract "$demo_dir/contract.json" \
  --campaign-id demo-campaign --run-id run-001

echo ""
echo "--- Step 8: adversarial second-launch test ---"
echo "Attempting to run again (should be refused — run ID not reusable):"
if runspecimen run --workspace "$demo_dir" --contract "$demo_dir/contract.json"; then
  echo "ERROR: second launch was not refused" >&2
  exit 1
else
  echo "✓ Expected refusal: second launch was blocked."
fi

echo ""
echo "=== Demo passed ==="
echo "Evidence remains in: $demo_dir/.runspecimen"
echo "Certificate: $demo_dir/.runspecimen/runs/demo-campaign/run-001/certificate.json"
echo ""
echo "This demo proved:"
echo "  1. TTY approval works (you typed APPROVE)"
echo "  2. Provenance binding works (source drift was blocked)"
echo "  3. Receipt verification works (verify passed)"
echo "  4. Run ID reuse is blocked (second launch was refused)"
