#!/usr/bin/env bash
# agy-bypass self-test — proves the region-eligibility bypass works end to end.
# Usage: bash ~/.hermes/scripts/agy-bypass-selftest.sh
set -uo pipefail

TMP=$(mktemp -d /tmp/agyselftest.XXXXXX)
pass=0; fail=0
ck() { # ck <label> <expected-substring> <output>
    if [[ "$3" == *"$2"* ]]; then echo "PASS $1"; pass=$((pass+1));
    else echo "FAIL $1 (got: ${3:0:160})"; fail=$((fail+1)); fi
}

echo "== 0. proxy =="
if (exec 3<>/dev/tcp/127.0.0.1/8085) 2>/dev/null; then echo "PASS proxy listening :8085"; pass=$((pass+1));
else echo "FAIL proxy not listening"; fail=$((fail+1)); fi
"$HOME/.local/bin/agy.real" --version | sed 's/^/   agy version: /'

echo "== 1. plain prompt =="
out=$(timeout 240 agy -p "Reply with exactly: AGYSELFTEST_OK" 2>&1); ck "plain prompt" "AGYSELFTEST_OK" "$out"

echo "== 2. relative <FILE:> marker =="
printf 'def mul(a,b):\n    return a+b\n' > "$TMP/calc.py"
out=$(cd "$TMP" && timeout 240 agy -p "In <FILE:calc.py>, one short line: what is wrong?" 2>&1)
ck "file marker" "instead of" "$out"

echo "== 3. multi-turn -c =="
timeout 240 agy -p "Remember 4242. Reply OK." >/dev/null 2>&1
out=$(timeout 240 agy -c -p "What number did I ask you to remember?" 2>&1); ck "continue" "4242" "$out"

echo "== 4. image marker =="
python3 - "$TMP/red.png" <<'PY'
import sys
try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit(9)
im = Image.new("RGB", (160, 160), "white")
ImageDraw.Draw(im).ellipse((30, 30, 130, 130), fill="red")
im.save(sys.argv[1])
PY
if [[ -f "$TMP/red.png" ]]; then
    out=$(timeout 240 agy -p "What colour is this shape: <IMG:$TMP/red.png>? one word" 2>&1)
    ck "image marker" "red" "${out,,}"
else
    echo "SKIP image marker (PIL missing)"
fi

echo "== 5. agentic tool call (write_file) =="
out=$( (cd "$TMP" && timeout 300 agy --dangerously-skip-permissions -p "Create agentic.txt here containing the single line: HELLO TOOLS") 2>&1 )
if [[ -f "$TMP/agentic.txt" ]]; then echo "PASS agentic write_file ($(tr -d '\n' < "$TMP/agentic.txt"))"; pass=$((pass+1));
else echo "FAIL agentic write_file (got: ${out:0:160})"; fail=$((fail+1)); fi

echo
echo "RESULT: $pass passed, $fail failed"
rm -rf "$TMP"
[[ $fail -eq 0 ]]
