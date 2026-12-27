#!/usr/bin/env bash
# The diff of a pull request, into the file given as argument.
# GitHub refuses to build a large one (HTTP 406 above 20000 lines or 300 files): then git builds
# it here, between the merge base and the head. It only reads objects, it runs nothing of the PR.
# Env: GH_TOKEN (contents: read), REPO, PR_NUMBER, BASE_SHA, HEAD_SHA. Run in the checkout.
set -euo pipefail
out="$1"

gh pr diff "$PR_NUMBER" --repo "$REPO" > "$out" && exit 0
echo "gh pr diff failed: building the diff with git."

# The checkout has no history: the API names the merge base. Page 2 leaves out the file list.
base=$(gh api "repos/$REPO/compare/$BASE_SHA...$HEAD_SHA?per_page=1&page=2" --jq .merge_base_commit.sha)

# The token stays in this process's environment, neither in argv nor in .git/config. It also
# serves the blobs that git diff fetches by itself in a partial clone.
basic=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')
echo "::add-mask::$basic"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
  GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $basic"

# Only the missing commits: --depth=1 would cut the history of a full clone left on the runner.
for sha in "$base" "$HEAD_SHA"; do
  GIT_NO_LAZY_FETCH=1 git cat-file -e "$sha^{commit}" 2>/dev/null \
    || git fetch -q --depth=1 --no-tags origin "$sha"
done

git diff --no-ext-diff --no-textconv --no-color --find-renames \
  --src-prefix=a/ --dst-prefix=b/ "$base" "$HEAD_SHA" > "$out"
