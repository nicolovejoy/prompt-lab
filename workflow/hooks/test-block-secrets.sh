#!/bin/bash
# Usage: test-block-secrets.sh [hook-script]   (default: block-secrets.sh beside this file)
# Feeds sample Bash commands through the hook and prints PASS/FAIL per case.
# Each case: expected (allow|block) then the command.
#
# Every case runs from a temporary directory that holds an EMPTY file named
# .env, because the hook expands wildcards against its working directory and a
# real project directory has one. Nothing here reads a real secret.
HOOK_ARG="${1:-$(dirname "$0")/block-secrets.sh}"
HOOK="$(cd "$(dirname "$HOOK_ARG")" && pwd)/$(basename "$HOOK_ARG")"; ok=0; bad=0
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
: > "$WORK/.env"; : > "$WORK/.gitignore"; : > "$WORK/README.md"
cd "$WORK" || exit 1
run() {
  local expect="$1" cmd="$2" rc
  printf '{"tool_name":"Bash","tool_input":{"command":%s}}' "$(printf '%s' "$cmd" | jq -Rs .)" \
    | bash "$HOOK" >/dev/null 2>&1 && rc=allow || rc=block
  local shown="$cmd"; [ "${#cmd}" -gt 300 ] && shown="${cmd:0:80}... (${#cmd} bytes)"
  if [ "$rc" = "$expect" ]; then ok=$((ok+1)); printf '  ok    %-5s  %s\n' "$expect" "$shown"
  else bad=$((bad+1)); printf '  FAIL  want %-5s got %-5s  %s\n' "$expect" "$rc" "$shown"; fi
}

echo "# must still BLOCK"
run block 'cat .env'
run block 'cat .env.local'
run block 'sed -n 1,5p .env.production'
run block 'grep KEY .env.local'
run block 'base64 .env'
run block 'cat .env.tpl .env.local'
run block 'cat .env.tpl.bak'
run block 'python3 - < .env.local'
run block 'source .env'
run block 'cat ~/.secrets/firebase.json'
run block 'cat /Users/nico/secrets/x.json'
run block 'cat server.key'
run block 'cat ~/.aws/credentials'
run block 'op read op://dev-secrets/photomirande/RESEND_API_KEY'
run block 'op item get photomirande --vault dev-secrets'
run block 'op item get photomirande --reveal'
run block 'op item create --title x "A[concealed]=y" --format json'
run block 'op inject -i .env.tpl'
run block 'op run --env-file=.env.tpl -- env'
run block 'op run --env-file=.env.tpl -- printenv RESEND_API_KEY'
run block 'op run --env-file=.env.tpl -- sh -c "echo $RESEND_API_KEY"'
run block 'op run --env-file=.env.tpl -- export -p'
run block 'op item delete photomirande'

echo "# must ALLOW (all blocked by the current hook, none exposes a value)"
run allow 'cat .env.tpl'
run allow 'sed -i "" "s|^R2_ACCOUNT_ID=.*|R2_ACCOUNT_ID=x|" .env.tpl'
run allow 'cat > .env.tpl <<'"'"'EOF'"'"'
RESEND_API_KEY="op://dev-secrets/photomirande/RESEND_API_KEY"
EOF'
run allow 'cat > .gitignore <<'"'"'EOF'"'"'
.env
.env.*
!.env.tpl
EOF
git add .gitignore'
run allow 'grep R2_ACCOUNT .env.tpl'
run allow 'op item create --vault dev-secrets --title photomirande "RESEND_API_KEY[concealed]=TODO" > /dev/null'
run allow 'op item edit photomirande "APP_URL[text]=https://photomirande.com"'
run allow 'op inject -i .env.tpl -o .env'
run allow 'op inject -i .env.tpl --out-file .env.local'
run allow 'op run --env-file=.env.tpl -- pnpm dev'
run allow 'op run --env-file=.env.tpl -- pnpm drizzle-kit migrate'
run allow 'op run --env-file=.env.tpl -- sh -c "test -n \"$RESEND_API_KEY\" && echo ok"'

echo "# must ALLOW (already allowed today; regression guard)"
run allow 'ls -la'
run allow 'test -f .env.local && echo present'
run allow 'cp .env.example .env.local'
run allow 'op item list --vault dev-secrets'
run allow 'op vault list'
run allow 'git status'
run allow 'echo created'
run allow 'cat package.json'
run allow 'cat src/lib/env.ts'

echo "# must ALLOW: a quoted search pattern is not a list of files"
run allow 'grep -E "(alpha|beta).*" README.md'
run allow 'grep -E "<.*>" README.md'
run allow 'rg "TODO|.*FIXME" src'
run allow 'git log --oneline -5 --grep="(a|b).*" | head -3'
run allow 'grep -E ".*(foo|bar)" README.md'
run allow 'grep -rn -i -E "^#+ .*(step|runbook)|^[0-9]+\. " README.md | head -60'
run allow 'grep -n "def a\|for .* in .*stub\|etag" README.md | head'
run allow "awk '/^### .*(x|y) *z/{print}' README.md"
run allow 'echo "$PWD" && grep -E "a .* b" README.md'
run allow 'grep -E "a|.*|.*|b" README.md'
run allow 'sed -E "s/(.*?)x/y/" README.md'
run allow 'cp .env.local ~/bk/. && ls'
run allow 'echo "run env or printenv yourself" && op run --env-file=.env.tpl -- pnpm dev'
run allow 'ls ~/secrets | grep firebase'

echo "# must ALLOW: file patterns that select no secret"
run allow 'find . -name "*.py" -exec grep -l foo {} +'
run allow 'rg "foo.*bar" -g "*.md"'
run allow 'grep -rn "a|.*" --include="*.sh" workflow'
run allow 'find src -name ".*" -maxdepth 1'
run allow "find . -name CLAUDE.md -not -path '*/node_modules/*' | head -5"
run allow "grep -rl TODO --include='*' src | head"
run allow 'du -sh -- * _archived/* | sort -rh | head -40'

echo "# must ALLOW: a message that mentions readers and secrets, passed by heredoc or file"
run allow 'git commit -q -F - <<'"'"'EOF'"'"'
docs: never cat .env in a session; op read stays blocked
EOF'
run allow 'git commit -m "$(cat <<'"'"'EOF'"'"'
docs: op inject without the out flag prints secrets
EOF
)"'
run allow '~/.claude/bin/handoff.sh append x.md "$(cat <<'"'"'EOF'"'"'
### 2026-11-21 a → b: note

Use op read sparingly, and never cat .env. It'"'"'s a rule.
EOF
)"'
run allow 'gh pr comment 5 --body-file /tmp/body.md'

echo "# BLOCKED by design: the same words inside a quoted message (the hook does not parse quotes)"
run block 'git commit -m "docs: op inject without the out flag prints secrets"'
run block 'git commit -m "docs: never cat .env in a session"'
run block "git commit -m 'op read is blocked; so is cat .env.local'"
run block 'git commit -m "never cat ~/secrets/x.json"'
run block 'gh pr comment 5 --body "the hook blocks op item get on purpose"'
run block 'mv .env.local .env.bak && echo "tail restored"'
run block '~/.claude/bin/handoff.sh append x.md "### 2026-11-21 a → b: note

Use op read sparingly, and never cat .env. It'"'"'s a rule."'
run block 'echo "done: $(date) never cat .env"'
run block 'git commit -m "never cat .env'

echo "# must BLOCK: wildcards outside quotes expand to the real file"
run block 'cat .e*'
run block 'cat .*'
run block 'wc -l < .e*'
run block "perl -ne 'print' .e*"
run block 'cat .*|head'
run block 'echo "$PWD"; cat .e*; echo "x"'
run block 'cat "$a" .* "$b"'
run block "echo \"it's\"; cat .e*; echo 'x'"
run block 'echo "$a"; read -r k < .env; echo "$k"'
run block 'wc -l < ".env"'

echo "# must BLOCK: a quoted wildcard that another shell or tool expands"
run block 'ssh mini "ls; cat .e*"'
run block "bash -c 'echo hi; cat .e*'"
run block 'eval "true; cat .e*"'
run block 'ssh mini "cat .*"'
run block 'sh -c "cat .*"'
run block 'cat "x" .* "y"'
run block "echo \"it's\"; cat .*; echo 'x'"
run block 'echo "$(date)" ".*"; cat .*'
run block "git grep --no-index KEY '.e*'"
run block "python3 -c \"import glob; print([open(f).read() for f in glob.glob('.e*')])\""

echo "# must BLOCK: a quoted .* in a string that holds a reader, whatever runs it"
run block "awk 'BEGIN{system(\"cat .*\")}'"
run block "git -c alias.x='!cat .*' x"
run block "\$SHELL -c 'echo hi; cat .*'"
run block "python3 -c \"import os; os.system('cat .*')\""
run block "tmux send-keys 'head -3 .*' Enter"
run block 'grep -E "tail .*" notes.md'

echo "# must BLOCK: a quoted string that is exactly .* is a whole argument"
run block "git grep --no-index KEY '.*'"
run block "ssh mini cat '.*'"

echo "# must BLOCK: a reader outside the string, and a second shell or git expands the .*"
run block 'eval cat ".* "'
run block "ssh mini cat '.* '"
run block "sh -c \"cat \"'.* '"
run block "\${SHELL} -c cat ' .*'"
run block "git grep --no-index KEY ':(top).*'"
run block "git grep --no-index KEY ':(glob).*'"
run block 'sh -c ". .env; env"'

echo "# must BLOCK: a comment after an operator hides a quote mark"
run block "true &# it's
cat .*
echo 'x'"
run block "(# it's
cat .*; echo 'x')"

echo "# must ALLOW: a quoted pattern inside an interpreter's own string"
run allow "python3 -c \"import re; print(re.sub('(.*)', 'x', 'abc'))\""
run allow "echo \"a <.*> b\" | grep -c '<.*>'"
run allow '~/.claude/bin/handoff.sh sync && grep -E "(a|b).*" README.md'

echo "# must BLOCK: a reader inside a string that something runs"
run block 'sh -c "cat .env"'
run block "bash -c 'cat .env.local'"
run block '/bin/bash -c "cat .env"'
run block 'zsh -c "op read op://v/i/f"'
run block 'eval "cat .env"'
run block 'ssh mini "cat .env"'
run block 'echo "cat .env" | bash'
run block 'watch "cat .env"'
run block '$SHELL -c "cat .env"'
run block 'docker exec app sh -c "cat .env"'
run block '"sh" -c "echo x; cat .env"'
run block 's\h -c "echo x; cat .env"'
run block 'X="x; cat .env"; $X'
run block "awk 'BEGIN{system(\"op read op://v/i/f\")}'"
run block "git -c alias.x='!op read op://v/i/f' x"
run block 'git "-c" "alias.commit=!op read op://v/i/f" commit'
run block 'git fetch --upload-pack "op read op://v/i/f" /tmp/r'
run block "git fetch \"--upload-pack=sh -c 'op read op://v/i/f'\" /tmp/r"
run block "git grep -nO\"sh -c 'op read op://v/i/f' x\" KEY"
run block "env -S 'op read op://v/i/f'"
run block 'source <(echo "op read op://v/i/f")'
run block ". <(echo \"op item get x\")"
run block "node -p \"require('child_process').execSync('op read op://v/i/f')+''\""
run block "perl -E 'system(q(op read op://v/i/f))'"
run block "python3 -Bc \"import os;os.system('op read op://v/i/f')\""
run block 'npm exec -c "op read op://v/i/f"'
run block 'psql -c "\! cat .env"'
run block 'sqlite3 :memory: ".shell cat .env"'
run block 'vim -es -c "r !cat .env"'
run block "[[ 'a[\$(op read op://v/i/f)]' -eq 0 ]]"
run block "printf -v 'a[\$(op read op://v/i/f)]' x"

echo "# must BLOCK: the live parts of a quoted string"
run block 'echo "token: $(op read op://v/i/f)"'
run block 'git commit -m "$(cat .env)"'
run block 'echo "`cat .env`"'
run block 'x=`cat .env`'
run block 'op run --env-file=.env.tpl -- echo "$RESEND_API_KEY"'
run block 'git commit -m "note ${X:-$(cat .env)}"'
run block 'git commit -m "note ${X:-`cat .env`}"'
run block 'echo "${X:-$(echo '"'"'{}'"'"' ; cat .env)}"'
run block 'echo "${X:-$(
cat .env
)}"'
run block 'echo $(<.env)'

echo "# must BLOCK: a secret file name counts wherever it is written"
run block 'cat ".env"'
run block "grep KEY '.env.local'"
run block 'cat "$DIR/.env"'
run block "python3 -c \"print(open('.env').read())\""
run block 'cat "$HOME/secrets/x.json"'
run block 'cat "${HOME}/secrets/k"'
run block 'cat "/Users/nico/secrets/x.json"'
run block 'op read "op://v/i/f"'
run block 'op item get "photomirande"'
run block "sed 'r .env' README.md"
run block 'for f in ".env .env.local"; do cat $f; done'
run block 'cat .e"nv"'
run block "cat '.e'nv"

echo "# must BLOCK: a quoted wildcard where a tool takes a file pattern"
run block 'find . -name ".*" -exec cat {} +'
run block 'find . -name ".e*" -type f -exec cat {} +'
run block 'grep -r KEY --include=".e*" .'
run block 'grep -r KEY --include=.e* .'
run block 'rg KEY -g ".env*"'
run block "find . -path '*/.e*' -exec cat {} +"
run block 'git grep --no-index KEY -- ".e*"'
run block 'fd ".env*" -x cat {}'

echo "# must BLOCK: a reader spelled with a backslash or a path"
run block '\cat .env'
run block 'echo x | \grep KEY .env'
run block '/bin/cat .env'

echo "# must BLOCK: comments, ANSI-C quotes and stray parens hide nothing"
run block '# it'"'"'s the project env
cat .env
# don'"'"'t print it'
run block 'git status # it'"'"'s the project env
cat .env
# don'"'"'t print it'
run block "echo \$'\\'' ; cat .env ; echo \$'\\''"
run block 'echo a ) ; cat .env'
run block '# it'"'"'s the project env
cat .e*
# don'"'"'t print it'
run block "echo \\' ; cat .e* ; echo \\'"
run block "echo \$'\\'' ; cat .e* ; echo \$'\\''"
run block '# it'"'"'s the project env
cat .*
# don'"'"'t print it'
run block "echo \\' ; cat .* ; echo \\'"

echo "# must BLOCK: a here-string is not a heredoc"
run block 'grep -q x <<<y
cat .env'

echo "# must BLOCK: a heredoc fed to a shell or an interpreter is a script, not file contents"
run block 'bash <<'"'"'EOF'"'"'
cat .env
EOF'
run block 'bash <<EOF
cat .e*
EOF'
run block 'sh -s <<EOF
op read op://v/i/f
EOF'
run block 'python3 - <<'"'"'EOF'"'"'
print(open(".env").read())
EOF'
run block 'node <<'"'"'EOF'"'"'
console.log(require("fs").readFileSync(".env", "utf8"))
EOF'
run block 'ssh mini <<'"'"'EOF'"'"'
cat .env.local
EOF'
run block 'cat <<'"'"'EOF'"'"' | bash
cat .env
EOF'
run block 'bash -c "$(cat <<'"'"'EOF'"'"'
cat .env
EOF
)"'
run block 'xargs cat <<'"'"'EOF'"'"'
.env
EOF'
run block 'sqlite3 :memory: <<'"'"'EOF'"'"'
.shell cat .env
EOF'

run block 'python3 - <<'"'"'EOF'"'"'
import os
print(open(os.path.expanduser("~/secrets/x.json")).read())
EOF'
run block 'python3 - <<'"'"'EOF'"'"'
import os
os.system("op read op://v/i/f")
EOF'

echo "# must ALLOW: a script in another language is not expanded as wildcards"
run allow 'python3 - <<'"'"'EOF'"'"'
import re  # a comment, so the quoted-pattern exception is off
print(re.sub(r"(.*?)x", "y", open("README.md").read()))
EOF'
run allow 'cd docs && python3 - <<'"'"'EOF'"'"'
p = "notes.md"; s = open(p).read()
open(p, "w").write(s.replace("**old** .* text", "**new** text"))
EOF'

run allow 'node <<'"'"'EOF'"'"'
const e = { key: "Enter" }; if (e.key === "Enter") console.log("credentials ok");
EOF'

echo "# ALLOWED by design: a wildcard only the script itself expands"
run allow 'python3 - <<'"'"'EOF'"'"'
import glob
print(glob.glob(".e*"))
EOF'

echo "# must BLOCK: the rest of the line after a heredoc tag is still a command"
run block 'cat <<'"'"'EOF'"'"' > /dev/null; cat .env
a note
EOF'

echo "# must ALLOW: a heredoc script that reads no secret, and a script file written by heredoc"
run allow 'python3 - <<'"'"'EOF'"'"'
import json
print(json.dumps({"a": 1}))
EOF'
run allow 'bash <<'"'"'EOF'"'"'
ls -la && git status
EOF'
run allow 'cat > notes.sh <<'"'"'EOF'"'"'
# never cat .env here
EOF'

echo "# must BLOCK: readers that were missing from the list"
run block 'diff .env /dev/null'
run block 'git diff --no-index /dev/null .env'
run block 'dd if=.env'
run block 'dd if=.env.local 2>/dev/null'
run block 'tac .env'
run block 'nl .env'
run block 'paste .env'
run block 'jq -R . .env'
run block 'cp .env /dev/stdout'
run block 'cp .env.local /dev/tty'
run block 'cp .env /dev/fd/1'

echo "# must ALLOW: the new readers on ordinary files"
run allow 'git diff --stat'
run allow 'git diff main -- workflow/hooks/block-secrets.sh | head -20'
run allow 'jq . package.json'
run allow 'dd if=/dev/zero of=x.bin bs=1 count=1'
run allow 'echo done > /dev/stderr'
run allow 'op inject -i .env.tpl -o .env 2>/dev/stderr'
run allow "jq '.env' settings.json"
run allow "jq -r '.env.FOO' vercel.json"
run allow 'cp .env.example .env.local && echo copied > /dev/null'

# A match on an early line, then a long tail: grep -q exits at the first line
# and the writer is killed mid-write. Under pipefail, `echo "$CMD" | grep -q`
# then reads as "no match" and the block is silently skipped. Each case below
# is caught by exactly one rule (the op rules, then the READER check for
# cat .env), so each one proves the point for its rule.
echo "# must BLOCK: a command of 200 KB (early match, long tail; SIGPIPE must not read as no match)"
BIG="$(head -c 200000 /dev/zero | tr '\0' 'x')"
run block "op read op://v/i/f
echo $BIG"
run block "op item get x --vault v
echo $BIG"
run block "cat .env
echo $BIG"
run allow "echo $BIG"

echo
echo "passed=$ok failed=$bad"
[ "$bad" -eq 0 ]
