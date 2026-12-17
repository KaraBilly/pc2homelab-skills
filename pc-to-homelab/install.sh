#!/usr/bin/env bash
# install.sh — install PC-to-Homelab for one or more agent runtimes.
#
# The skill directory is self-contained (SKILL.md + scripts + configs +
# references + playbooks + templates). Installation is a directory copy or
# symlink; runtime state is never installed.
#
# Supported targets:
#   claude      ~/.claude/skills/pc-to-homelab      (Claude Code)
#   workbuddy   ~/.workbuddy/skills/pc-to-homelab   (WorkBuddy / CodeBuddy desktop)
#   codebuddy   ~/.codebuddy/skills/pc-to-homelab   (CodeBuddy CLI)
#   agents      ~/.agents/skills/pc-to-homelab      (shared standard Agent Skills dir)
#   codex       ~/.codex/skills/pc-to-homelab       (Codex, if the dir is used)
#   all         every target whose skills directory already exists
#
# Usage:
#   ./install.sh                       # dry run, lists targets
#   ./install.sh --target workbuddy    # dry run for one target
#   ./install.sh --target workbuddy --copy
#   ./install.sh --target all --link
#   ./install.sh --target workbuddy --uninstall
#   ./install.sh --target workbuddy --verify
#
# Compatible with bash 3.2 (macOS default).
# Exit codes: 0 ok, 1 error, 2 usage, 3 verification failed.

set -eu

SKILL_NAME="pc-to-homelab"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
MODE="dry-run"
DRY_RUN_EXPLICIT=0
TARGET_LIST=""
UNINSTALL=0
VERIFY_ONLY=0

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
}

die() { echo "error: $*" >&2; exit 1; }

# Destination root for a target key. Empty means unknown target.
dest_root() {
  case "$1" in
    claude)    echo "$HOME/.claude/skills" ;;
    workbuddy) echo "$HOME/.workbuddy/skills" ;;
    codebuddy) echo "$HOME/.codebuddy/skills" ;;
    agents)    echo "$HOME/.agents/skills" ;;
    codex)     echo "$HOME/.codex/skills" ;;
    *)         echo "" ;;
  esac
}

ALL_TARGETS="claude workbuddy codebuddy agents codex"

while [ $# -gt 0 ]; do
  case "$1" in
    --target)
      [ $# -ge 2 ] || die "--target needs a value"
      TARGET_LIST="$2"
      shift 2 ;;
    --copy) MODE="copy"; shift ;;
    --link) MODE="link"; shift ;;
    --dry-run) MODE="dry-run"; DRY_RUN_EXPLICIT=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --verify) VERIFY_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
done

# --uninstall is an explicit request to remove something. Under the default
# dry-run mode it used to print "remove ..." and exit 0 without removing
# anything, which reads as success. Do the removal unless --dry-run was asked
# for by name.
if [ "$UNINSTALL" -eq 1 ] && [ "$MODE" = "dry-run" ] && [ "$DRY_RUN_EXPLICIT" -eq 0 ]; then
  MODE="copy"
fi

[ -n "$TARGET_LIST" ] || TARGET_LIST="all"

# Emit the resolved target keys, one per line, deduplicated.
expand_targets() {
  if [ "$TARGET_LIST" = "all" ]; then
    found=0
    for key in $ALL_TARGETS; do
      root="$(dest_root "$key")"
      if [ -d "$root" ]; then
        echo "$key"
        found=1
      fi
    done
    if [ "$found" -eq 0 ]; then
      # A clean machine (or a CI runner) has no skills directory yet. Treat
      # "all" as "claude" there so the default target is predictable instead
      # of failing with an empty target list.
      echo "claude"
    fi
    return 0
  fi
  old_ifs="$IFS"
  IFS=','
  for key in $TARGET_LIST; do
    IFS="$old_ifs"
    if [ -z "$(dest_root "$key")" ]; then
      die "unknown target '$key' (claude|workbuddy|codebuddy|agents|codex|all)"
    fi
    echo "$key"
  done
  IFS="$old_ifs"
}

verify_install() {
  dest="$1"
  ok=0
  [ -f "$dest/SKILL.md" ] || { echo "  missing SKILL.md"; ok=1; }
  [ -f "$dest/scripts/collect_system_info.py" ] || { echo "  missing scripts"; ok=1; }
  [ -f "$dest/configs/services.yaml" ] || { echo "  missing configs"; ok=1; }
  [ -f "$dest/references/storage_safety.md" ] || { echo "  missing references"; ok=1; }
  [ -f "$dest/requirements.yml" ] || { echo "  missing ansible collection requirements"; ok=1; }
  [ -f "$dest/scripts/confirm_targets.py" ] || { echo "  missing confirm_targets"; ok=1; }
  if [ -f "$dest/SKILL.md" ]; then
    head -1 "$dest/SKILL.md" | grep -q -- '^---$' || { echo "  frontmatter not at top"; ok=1; }
    grep -q "^name: $SKILL_NAME\$" "$dest/SKILL.md" || { echo "  frontmatter name mismatch"; ok=1; }
    grep -q "^description:" "$dest/SKILL.md" || { echo "  missing description"; ok=1; }
    grep -q "^agent_created: true\$" "$dest/SKILL.md" || { echo "  missing agent_created"; ok=1; }
  fi
  if command -v python3 >/dev/null 2>&1 && [ -f "$dest/scripts/collect_system_info.py" ]; then
    if ! python3 -m py_compile "$dest/scripts/collect_system_info.py" 2>/dev/null; then
      echo "  scripts do not compile"
      ok=1
    fi
  fi
  return $ok
}

copy_tree() {
  dest="$1"
  mkdir -p "$dest"
  # Copy skill content only; never runtime state or caches.
  ( cd "$SRC_DIR" && tar -cf - \
      SKILL.md README.md install.sh requirements.yml \
      scripts configs references playbooks templates tests ) | ( cd "$dest" && tar -xf - )
  rm -rf "$dest/state"
  mkdir -p "$dest/state"
  printf '# Runtime state written by PC-to-Homelab. Never commit real state.\n*\n!.gitignore\n' \
    > "$dest/state/.gitignore"
}

install_one() {
  key="$1"
  root="$(dest_root "$key")"
  dest="$root/$SKILL_NAME"

  if [ "$UNINSTALL" -eq 1 ]; then
    if [ -L "$dest" ]; then
      echo "[$key] remove symlink $dest"
      [ "$MODE" != "dry-run" ] && rm "$dest" && echo "[$key] removed"
    elif [ -d "$dest" ]; then
      echo "[$key] remove $dest (state inside it is deleted)"
      [ "$MODE" != "dry-run" ] && rm -rf "$dest" && echo "[$key] removed"
    else
      echo "[$key] not installed"
    fi
    return 0
  fi

  if [ "$VERIFY_ONLY" -eq 1 ]; then
    if [ -e "$dest" ]; then
      echo "[$key] verifying $dest"
      if verify_install "$dest"; then
        echo "[$key] ok"
        return 0
      fi
      return 3
    fi
    echo "[$key] not installed"
    return 3
  fi

  echo "[$key] source: $SRC_DIR"
  echo "[$key] dest:   $dest ($MODE)"
  if [ "$MODE" = "dry-run" ]; then
    return 0
  fi

  mkdir -p "$root"
  if [ -L "$dest" ]; then
    rm "$dest"
  elif [ -d "$dest" ]; then
    backup="$dest.bak-$(date +%Y%m%d-%H%M%S)"
    mv "$dest" "$backup"
    echo "[$key] existing install moved to $backup"
  fi

  case "$MODE" in
    copy) copy_tree "$dest" ;;
    link) ln -s "$SRC_DIR" "$dest" ;;
    *) die "internal: bad mode $MODE" ;;
  esac

  if verify_install "$dest"; then
    echo "[$key] installed and verified: $dest"
  else
    echo "[$key] installed but verification failed" >&2
    return 3
  fi
}

echo "PC-to-Homelab installer"
echo "mode: $MODE"
echo

KEYS="$(expand_targets)"
[ -n "$KEYS" ] || die "no matching install target directories found under \$HOME"

rc=0
for key in $KEYS; do
  install_one "$key" || rc=$?
done

if [ "$MODE" = "dry-run" ] && [ "$UNINSTALL" -eq 0 ] && [ "$VERIFY_ONLY" -eq 0 ]; then
  echo
  echo "Dry run only. Re-run with --copy (snapshot) or --link (live source)."
fi
exit $rc
