#!/usr/bin/env bash
# Language- and IDE-neutral Git patch handoff from a remote Codex working tree.
# Does not apply patches, run tests, contact GitHub, or transfer credentials.
set -euo pipefail
umask 077

prog=${0##*/}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'HELP'
Usage:
  codex-review [OPTIONS] configure
  codex-review [OPTIONS] status
  codex-review [OPTIONS] fetch  BATCH-NAME FILE [OTHER-FILE ...]
  codex-review [OPTIONS] accept BATCH-NAME

Options (GNU getopt; options can appear before or after the command):
  -h, --help               Show help.
      --remote-repo PATH   Codex-side Git repo root (absolute path or ~/path).
      --remote-host HOST   SSH alias / host for Codex (default: codex).
      --branch NAME        Required local review branch.

Configure once FROM THE LOCAL GIT PROJECT ROOT:
  codex-review configure --remote-repo '~/projects/typing-retrofit' \
    --branch typing/annotations-only --remote-host codex

Per-repository defaults are stored under codexReview.* in local .git/config.
Options override those defaults for a single invocation; `configure` saves them.

Typical use:
  codex-review status
  codex-review fetch 01-common-helpers stats/common.py
  # Preview the patch in your Git client or IDE,
  # apply after review, run your project's checks, and only then:
  codex-review accept 01-common-helpers

'fetch' does not apply changes; 'accept' commits only the approved batch
on the REMOTE local Git repository after verifying identical source files.
Only modifications to existing tracked regular files are supported; no adds,
deletions or renames. The workflow is language- and IDE-independent.
HELP
}

# Use GNU getopt; its shell-escaped output is designed for eval set --.
command -v getopt >/dev/null || die 'GNU getopt (util-linux) is required; none found in PATH.'
# GNU getopt -T/--test must exit with status 4, not zero. BSD getopt differs.
# Do not use `if getopt -T` or `! getopt -T` because exit code 4 is success here.
getopt_test_status=0
getopt -T >/dev/null 2>&1 || getopt_test_status=$?
(( getopt_test_status == 4 )) || die "GNU getopt (util-linux) required; getopt -T returned $getopt_test_status instead of 4."
parsed=$(getopt -o h --long help,remote-repo:,remote-host:,branch: --name "$prog" -- "$@") || exit 2
eval set -- "$parsed"
CLI_REPO='' CLI_HOST='' CLI_BRANCH=''
while :; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --remote-repo) CLI_REPO=$2; shift 2 ;;
    --remote-host) CLI_HOST=$2; shift 2 ;;
    --branch) CLI_BRANCH=$2; shift 2 ;;
    --) shift; break ;;
    *) die "Unexpected option: $1" ;;
  esac
done
(($#)) || { usage; exit 2; }
action=$1; shift
case "$action" in configure|status|fetch|accept) ;; *) usage >&2; die "Unknown command: $action" ;; esac

[[ $(git rev-parse --is-inside-work-tree 2>/dev/null || :) == true ]] ||
  die 'Not inside a Git working tree. cd to your project repository root.'
root=$(git rev-parse --show-toplevel 2>/dev/null) || die 'Cannot identify repository root.'
[[ $(pwd -P) == $(cd -- "$root" && pwd -P) ]] ||
  die "Run from the project repository root: $root"
local_branch=$(git symbolic-ref -q --short HEAD || true)
[[ -n $local_branch ]] || die 'Detached HEAD is not supported; switch to your review branch.'

config() { git config --local --get "$1" 2>/dev/null || :; }
REMOTE_REPO=${CLI_REPO:-$(config codexReview.remoteRepo)}
REMOTE_HOST=${CLI_HOST:-$(config codexReview.remoteHost)}
REVIEW_BRANCH=${CLI_BRANCH:-$(config codexReview.reviewBranch)}
REMOTE_HOST=${REMOTE_HOST:-codex}

[[ $REMOTE_HOST =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$ ]] ||
  die 'Unsafe SSH host/alias. Use letters, digits, underscore, dot, @, or hyphen.'
[[ -n $REVIEW_BRANCH ]] ||
  die "Review branch not configured. Use: $prog configure --branch NAME --remote-repo PATH"
[[ $local_branch == "$REVIEW_BRANCH" ]] ||
  die "Wrong local branch: '$local_branch' (expected '$REVIEW_BRANCH'). Switch branches or reconfigure deliberately."
[[ -n $REMOTE_REPO ]] ||
  die "Remote repo not configured. Use: $prog configure --branch '$REVIEW_BRANCH' --remote-repo PATH"
# Keep the tilde literal on the client; REMOTE_INIT resolves it against the server's HOME.
# shellcheck disable=SC2088
[[ $REMOTE_REPO == /* || $REMOTE_REPO == '~' || $REMOTE_REPO == '~/'* ]] ||
  die "Remote repo must be absolute or start with ~/: $REMOTE_REPO"
[[ $REMOTE_REPO != *$'\n'* && $REMOTE_REPO != *$'\r'* ]] ||
  die 'Remote repo path must not contain line breaks.'

# Shell-quote all parameters before handing a single command string to SSH.
# User-supplied remote paths, file names and labels are ALWAYS positional args
# to bash -c, not interpolated into shell source code.
shquote() {
  local s=$1
  s=${s//\'/\'\\\'\'}
  printf "'%s'" "$s"
}
# This single-quoted shell program runs under remote bash -c; expansion is remote.
# shellcheck disable=SC2016
readonly REMOTE_INIT='set -euo pipefail
repo=$1
if [[ "$repo" == "~" ]]; then
  repo=$HOME
elif [[ "$repo" == "~/"* ]]; then
  repo="$HOME/${repo:2}"
fi
[[ -d "$repo" ]] || { printf "ERROR: Remote directory does not exist: %s\\n" "$repo" >&2; exit 10; }
cd -- "$repo"
root=$(git rev-parse --show-toplevel 2>/dev/null) || { echo "ERROR: Remote directory is not a Git project" >&2; exit 10; }
[[ $(pwd -P) == $(cd -- "$root" && pwd -P) ]] || { echo "ERROR: Remote path must be its Git repository root" >&2; exit 10; }
'
remote() {
  local body=$1; shift
  local command_string arg
  command_string="bash -c $(shquote "${REMOTE_INIT}"$'\n'"${body}") --"
  for arg in "$REMOTE_REPO" "$@"; do
    command_string+=" $(shquote "$arg")"
  done
  ssh -T -o ForwardAgent=no -- "$REMOTE_HOST" "$command_string"
}

valid_label() { [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]]; }
valid_path() {
  [[ -n $1 && $1 != /* && $1 != ./* && $1 != ../* && $1 != */../* && $1 != */.. && $1 != *//* ]] &&
    [[ $1 != *$'\n'* && $1 != *$'\r'* && $1 != *$'\t'* && $1 != *'*'* && $1 != *'?'* && $1 != *'['* && $1 != *']'* ]]
}

check_remote_state() {
  # Expand variables in the remote shell, not in the local one.
  # shellcheck disable=SC2016
  remote '
  git diff --cached --quiet || { echo "ERROR: Remote has staged changes" >&2; exit 11; }
  [[ -z $(git ls-files --others --exclude-standard) ]] || { echo "ERROR: Remote has untracked files" >&2; exit 11; }
  ' || die 'Resolve remote staged/untracked files before continuing.'
}

check_changed_files() {
  local expected_file=$1; shift
  local raw_file=$1; shift
  remote 'git diff --name-only -z HEAD' > "$raw_file" ||
    die 'Cannot read remote changed-file list.'
  local -a changed=()
  mapfile -d '' -t changed < "$raw_file"
  ((${#changed[@]})) || die 'No modified tracked files on remote.'
  local p
  for p in "${changed[@]}"; do
    valid_path "$p" || die "Remote has an unsafe or unsupported changed path: $p"
  done
  printf '%s\n' "${changed[@]}" | LC_ALL=C sort > "$expected_file.actual"
  cmp -s "$expected_file" "$expected_file.actual" || {
    printf 'Expected source files:\n' >&2
    cat "$expected_file" >&2
    printf 'Actual remote changes:\n' >&2
    cat "$expected_file.actual" >&2
    die 'Remote changes are outside the authorized file set.'
  }
}

case "$action" in
  configure)
    (($# == 0)) || die 'configure does not take positional arguments.'
    # Validate the remote root before saving a project-specific mapping.
    remote 'git rev-parse --is-inside-work-tree >/dev/null' ||
      die 'Cannot connect to the Codex Git project; no settings were saved.'
    git config --local codexReview.remoteRepo "$REMOTE_REPO"
    git config --local codexReview.remoteHost "$REMOTE_HOST"
    git config --local codexReview.reviewBranch "$REVIEW_BRANCH"
    printf 'Saved project-local Codex review settings in Git config.\n'
    printf '  Local repo:  %s\n  Branch:      %s\n  Remote:      %s:%s\n' \
      "$root" "$REVIEW_BRANCH" "$REMOTE_HOST" "$REMOTE_REPO"
    ;;
  status)
    (($# == 0)) || die 'status takes no positional arguments.'
    git_dir=$(git rev-parse --absolute-git-dir)
    printf 'Local repo:    %s\nLocal branch:  %s\nPatch store:   %s/codex-review\nRemote repo:   %s:%s\n' \
      "$root" "$local_branch" "$git_dir" "$REMOTE_HOST" "$REMOTE_REPO"
    remote 'git status --short; git log -1 --format="Remote baseline: %h %s"'
    ;;
  fetch|accept)
    git_dir=$(git rev-parse --absolute-git-dir)
    store=$git_dir/codex-review
    # Parent Git metadata directory already exists; only the leaf needs mode 700.
    # chmod below also enforces it on an existing leaf directory.
    # shellcheck disable=SC2174
    mkdir -p -m 700 -- "$store"
    chmod 700 -- "$store"
    if [[ $action == fetch ]]; then
      (($# >= 2)) || die 'fetch requires a batch name followed by one or more tracked file paths.'
    else
      (($# == 1)) || die 'accept requires exactly one batch name.'
    fi
    label=$1; shift
    valid_label "$label" || die 'Batch names must start with a letter/digit and use only letters, digits, _ or -.'
    patch=$store/$label.patch
    manifest=$store/$label.files
    context=$store/$label.context
    if [[ $action == fetch ]]; then
      [[ ! -e $patch && ! -e $manifest && ! -e $context ]] ||
        die "Batch '$label' already exists; choose a new label (no overwrites)."
      declare -a files=("$@")
      local_expected=$(mktemp "$store/.expected.XXXXXXXX")
      local_changed=$(mktemp "$store/.changed.XXXXXXXX")
      local_patch=$(mktemp "$store/.patch.XXXXXXXX")
      local_manifest=$(mktemp "$store/.manifest.XXXXXXXX")
      local_context=$(mktemp "$store/.context.XXXXXXXX")
      trap 'rm -f -- "$local_expected" "$local_expected.actual" "$local_changed" "$local_patch" "$local_manifest" "$local_context"' EXIT
      for p in "${files[@]}"; do
        valid_path "$p" || die "Unsafe or unsupported file path: $p"
        git --literal-pathspecs ls-files --error-unmatch -- "$p" >/dev/null ||
          die "Not an existing tracked file on Mint: $p"
        [[ -f "$p" && ! -L "$p" ]] || die "Missing, non-regular, or symlinked local file: $p"
        # Positional arguments are expanded by the remote bash process.
        # shellcheck disable=SC2016
        remote 'git --literal-pathspecs ls-files --error-unmatch -- "$2" >/dev/null && [[ -f "$2" && ! -L "$2" ]]' "$p" ||
          die "Not an existing tracked regular file on remote: $p"
      done
      printf '%s\n' "${files[@]}" | LC_ALL=C sort > "$local_expected"
      [[ $(wc -l < "$local_expected") -eq ${#files[@]} ]] || die 'Duplicate paths given to fetch.'
      check_remote_state
      check_changed_files "$local_expected" "$local_changed"
      remote 'git diff --check HEAD' || die 'Remote Git diff --check failed.'
      # The positional-parameter expansion belongs to remote bash.
      # shellcheck disable=SC2016
      remote 'git diff --no-ext-diff --no-textconv --binary HEAD -- "${@:2}"' "${files[@]}" > "$local_patch" ||
        die 'Could not fetch remote patch.'
      [[ -s $local_patch ]] || die 'Patch is empty.'
      git apply --check "$local_patch" || die 'Patch does not apply cleanly to local repo; no patch saved or applied.'
      printf '%s\n' "${files[@]}" > "$local_manifest"
      printf '%s\n' "$root" "$REVIEW_BRANCH" "$REMOTE_HOST" "$REMOTE_REPO" > "$local_context"
      mv -- "$local_patch" "$patch"
      mv -- "$local_manifest" "$manifest"
      mv -- "$local_context" "$context"
      printf '\nFetched; NOT applied:\n  %s\n\n' "$patch"
      git apply --stat "$patch"
      printf '\nReview in your Git client/IDE, apply manually, run project checks; then:\n  %s accept %s\n' "$prog" "$label"
    else
      [[ -s $patch && -s $manifest && -s $context ]] ||
        die "No complete fetched batch '$label' in $store"
      mapfile -t files < "$manifest"
      ((${#files[@]})) || die 'Batch manifest has no files.'
      for p in "${files[@]}"; do
        valid_path "$p" || die "Invalid path in batch manifest: $p"
        [[ -f $p && ! -L $p ]] || die "Missing, non-regular, or symlinked local file: $p"
        git --literal-pathspecs ls-files --error-unmatch -- "$p" >/dev/null ||
          die "File is no longer tracked locally: $p"
      done
      expected_context=$(printf '%s\n' "$root" "$REVIEW_BRANCH" "$REMOTE_HOST" "$REMOTE_REPO")
      [[ $(cat -- "$context") == "$expected_context" ]] ||
        die 'Review mapping changed since fetch; refusing to accept the batch.'
      local_expected=$(mktemp "$store/.expected.XXXXXXXX")
      local_changed=$(mktemp "$store/.changed.XXXXXXXX")
      local_patch=$(mktemp "$store/.patch.XXXXXXXX")
      trap 'rm -f -- "$local_expected" "$local_expected.actual" "$local_changed" "$local_patch"' EXIT
      printf '%s\n' "${files[@]}" | LC_ALL=C sort > "$local_expected"
      check_remote_state
      check_changed_files "$local_expected" "$local_changed"
      # The positional-parameter expansion belongs to remote bash.
      # shellcheck disable=SC2016
      remote 'git diff --no-ext-diff --no-textconv --binary HEAD -- "${@:2}"' "${files[@]}" > "$local_patch" ||
        die 'Cannot fetch remote patch for verification.'
      cmp -s "$local_patch" "$patch" || die 'Remote diff changed since fetch: DO NOT ACCEPT.'
      git apply -R --check "$patch" || die 'Fetched patch is not applied to local working tree.'
      for p in "${files[@]}"; do
        local_hash=$(sha256sum -- "$p" | cut -d' ' -f1)
        # Remote bash expands $2 after SSH argument quoting.
        # shellcheck disable=SC2016
        remote_hash=$(remote 'sha256sum -- "$2"' "$p" | cut -d' ' -f1)
        [[ $local_hash == "$remote_hash" ]] ||
          die "Local and remote content differ for $p. Reconcile before acceptance."
      done
      printf 'Verified %s identical tracked file(s); saving the remote LOCAL baseline.\n' "${#files[@]}"
      # Expand $2 and ${@:3} remotely as arguments to bash -c.
      # shellcheck disable=SC2016
      remote 'git add -- "${@:3}"; git -c user.name="Local Codex Review" -c user.email="codex@localhost" commit -m "Accepted Codex review batch: $2"' "$label" "${files[@]}"
      printf 'Remote baseline advanced. No patch was applied locally and no GitHub connection was made.\n'
    fi
    ;;
esac
