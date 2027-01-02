#!/usr/bin/env bash
# Package validation for the unprivileged PR workflow.
# The workflow loads this file from the trusted base revision.

set -uo pipefail
ERRORS=""
ERRORS_ZH=""
mkdir -p /tmp/out

# The workflow is scoped to pool/**. Infrastructure-only changes never
# enter it. Repository write access does not imply package ownership.
# Only changes introduced by this PR belong to the submitter.
# Comparing the two tips also includes unrelated updates on main.
# Keep BASE_SHA for trusted policy, ownership and version lookups.
if ! DIFF_BASE_SHA=$(git merge-base "$BASE_SHA" "$HEAD_SHA"); then
  { echo "## ❌ Package Validation Failed"; echo;
    echo "Unable to determine the PR merge base; validation cannot continue."; } > /tmp/out/result.md
  echo "status=failure" >> "$GITHUB_OUTPUT"
  cat /tmp/out/result.md
  exit 0
fi

# Ownership is first-come-first-served by GitHub login. PR_AUTHOR is the GitHub
# author for direct submissions or the verified submitter for portal PRs.
author_lc=$(printf '%s' "$PR_AUTHOR" | tr '[:upper:]' '[:lower:]')

# A submission may only touch its own pool entry. Anything else — a
# workflow, a script, another package — would be merged by the
# auto-merge below without a human reading it, so it is refused here.
# Compare paths, not Git's inferred renames. A version replacement is
# a new manifest plus an old manifest deletion; both must be checked.
OUTSIDE=$(git diff --no-renames --name-only "$DIFF_BASE_SHA".."$HEAD_SHA" | grep -v '^pool/main/' || true)
if [ -n "$OUTSIDE" ]; then
  ERRORS="${ERRORS}- ❌ Submissions may only change files under \`pool/main/\`; found:\n$(echo "$OUTSIDE" | sed 's/^/    /')\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 提交只能更改 \`pool/main/\` 下的文件；发现：\n$(echo "$OUTSIDE" | sed 's/^/    /')\n"
fi

# The checkout above is the PR's own code, so the policies are taken
# from the base branch: a fork must not be able to grade itself with
# a rewritten rule.
for script in install_path_policy.py store_meta_policy.py download.py; do
  if ! git show "$BASE_SHA:.github/scripts/$script" > "/tmp/$script" 2>/dev/null; then
    ERRORS="${ERRORS}- ❌ internal: $script is missing on the base branch\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 内部错误：基础分支缺少 $script\n"
  fi
done

# A PR may only touch package directories its author owns (or brand
# new ones). Without this, a fork could rewrite another package's
# meta.json or screenshots and the auto-merge would ship it.
TOUCHED_PKGS=$(git diff --no-renames --name-only "$DIFF_BASE_SHA".."$HEAD_SHA" | grep '^pool/main/' | cut -d/ -f3 | sort -u)
for tp in $TOUCHED_PKGS; do
  tp_manifest=""
  tp_ver=""
  for ex in $(git ls-tree -r "$BASE_SHA" --name-only -- "pool/main/$tp/" | grep '\.deb\.release\.json$' || true); do
    v=$(git show "$BASE_SHA:$ex" | jq -r '.version // empty' 2>/dev/null || true)
    if [[ -n "$v" ]] && { [[ -z "$tp_ver" ]] || dpkg --compare-versions "$v" gt "$tp_ver" 2>/dev/null; }; then
      tp_ver="$v"; tp_manifest="$ex"
    fi
  done
  [[ -z "$tp_manifest" ]] && continue   # new package: about to be owned by the author
  tp_owner=$(git show "$BASE_SHA:$tp_manifest" | jq -r '.uploaded_by // empty' 2>/dev/null | tr '[:upper:]' '[:lower:]' || true)
  if [[ -n "$tp_owner" && "$tp_owner" != "$author_lc" ]]; then
    ERRORS="${ERRORS}- ❌ \`pool/main/$tp/\` is owned by @${tp_owner}; a PR may only change its author's own packages\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`pool/main/$tp/\` 归 @${tp_owner} 所有；PR 只能修改其作者自己的软件包\n"
  fi
done

# Reject raw .deb committed to git (must use the release-manifest flow).
if git diff --no-renames --name-only --diff-filter=A "$DIFF_BASE_SHA".."$HEAD_SHA" | grep '\.deb$' > /dev/null; then
  ERRORS="${ERRORS}- ❌ Raw \`.deb\` files must not be committed to git. Upload the binary to a Release in your fork and submit a \`*.deb.release.json\` manifest (use \`czdev publish\`).\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 不能将原始 \`.deb\` 文件提交到 git。请将二进制文件上传至 fork 的 Release，并提交 \`*.deb.release.json\` 清单（使用 \`czdev publish\`）。\n"
fi

# A published manifest is never edited: the pool keeps serving the
# binary already promoted under its name, so a changed url/sha256
# would describe a file nobody downloads. This is also how a version
# whose asset name collides with a published one (1.0~rc1 vs
# 1.0.rc1) shows up.
for m in $(git diff --no-renames --name-only --diff-filter=M "$DIFF_BASE_SHA".."$HEAD_SHA" | grep '\.deb\.release\.json$' || true); do
  ERRORS="${ERRORS}- ❌ \`$m\` is already published and cannot be changed; publish a new version instead (versions that differ only in '~' / '.' / ':' share one file name)\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$m\` 已发布，不能修改；请发布新版本（仅在 '~' / '.' / ':' 上有差异的版本共用一个文件名）\n"
done

SUMMARIES=""
SUMMARIES_ZH=""
ADDED_MANIFESTS=$(git diff --no-renames --name-only --diff-filter=A "$DIFF_BASE_SHA".."$HEAD_SHA" | grep '\.deb\.release\.json$' || true)

for manifest in $ADDED_MANIFESTS; do
  echo "=== $manifest ==="
  if [[ ! -f "$manifest" || -L "$manifest" ]] || ! jq -e 'type == "object"' "$manifest" >/dev/null 2>&1; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` must be a regular file containing a JSON object.\n"
    ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 必须是包含 JSON 对象的普通文件。\n"
    continue
  fi
  if [[ "$manifest" != pool/main/* ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` is outside \`pool/main/\`\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 位于 \`pool/main/\` 之外\n"; continue
  fi
  url=$(jq -r '.url // empty' "$manifest")
  sha=$(jq -r '.sha256 // empty' "$manifest")
  fname=$(jq -r '.filename // empty' "$manifest")
  dir_pkg=$(echo "$manifest" | cut -d/ -f3)
  if [[ -z "$url" || -z "$sha" || -z "$fname" ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` must contain \`url\`, \`sha256\`, \`filename\`\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 必须包含 \`url\`、\`sha256\`、\`filename\`\n"; continue
  fi
  if [[ "$fname" == */* || "$manifest" != "pool/main/$dir_pkg/$fname.release.json" ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` must be named after its declared .deb filename\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 必须以其声明的 .deb 文件名命名\n"; continue
  fi

  deb="/tmp/$fname"
  if ! python3 /tmp/download.py "$url" "$deb"; then
    ERRORS="${ERRORS}- ❌ Could not download \`$fname\` from \`$url\`\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 无法从 \`$url\` 下载 \`$fname\`\n"; continue
  fi
  got=$(sha256sum "$deb" | awk '{print $1}')
  if [[ "$got" != "$sha" ]]; then
    ERRORS="${ERRORS}- ❌ \`$fname\` sha256 mismatch (manifest \`$sha\`, downloaded \`$got\`)\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 的 sha256 不匹配（清单 \`$sha\`，下载文件 \`$got\`）\n"; continue
  fi

  ctrl_pkg=$(dpkg-deb -f "$deb" Package 2>/dev/null || echo "")
  new_ver=$(dpkg-deb -f "$deb" Version 2>/dev/null || echo "")
  ctrl_arch=$(dpkg-deb -f "$deb" Architecture 2>/dev/null || echo "")
  if [[ -z "$ctrl_pkg" ]]; then
    ERRORS="${ERRORS}- ❌ \`$fname\` is not a valid .deb\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 不是有效的 .deb\n"; continue
  fi
  # Saved for the metadata stage: the policy rejects a placeholder
  # Maintainer (an unedited Template still claiming M5Stack).
  dpkg-deb -f "$deb" Maintainer 2>/dev/null > "/tmp/maint-$ctrl_pkg.txt" || true
  if [[ "$dir_pkg" != "$ctrl_pkg" ]]; then
    ERRORS="${ERRORS}- ❌ Directory '$dir_pkg' != Package field '$ctrl_pkg'\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 目录 '$dir_pkg' 与 Package 字段 '$ctrl_pkg' 不一致\n"
  fi
  # Manifest identity is determined by the binary, not its Git path
  # or an inferred rename. The catalog uses these identity fields.
  if [[ "$(jq -r '.package // empty' "$manifest")" != "$ctrl_pkg" ||
        "$(jq -r '.version // empty' "$manifest")" != "$new_ver" ||
        "$(jq -r '.architecture // empty' "$manifest")" != "$ctrl_arch" ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` package, version and architecture must match the .deb control fields\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 的包名、版本和架构必须与 .deb control 字段一致\n"
  fi
  # A name that was taken down stays reserved (takedown.yml).
  if git show "$BASE_SHA:policy/takedowns.json" 2>/dev/null | jq -e --arg p "$dir_pkg" 'has($p)' >/dev/null 2>&1; then
    ERRORS="${ERRORS}- ❌ package name '$dir_pkg' was taken down and is reserved; contact a maintainer\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 包名 '$dir_pkg' 已被下架并保留；请联系维护者\n"
  fi
  case "$ctrl_arch" in
    arm64|all) ;;
    *) ERRORS="${ERRORS}- ❌ \`$fname\` architecture must be arm64/all, got '$ctrl_arch'\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 的架构必须是 arm64/all，实际为 '$ctrl_arch'\n" ;;
  esac
  # Write to a file first: `dpkg-deb -c | grep -q` makes grep close the
  # pipe on first match, so dpkg-deb dies with SIGPIPE and pipefail
  # turns the whole check into a false "missing .desktop".
  dpkg-deb -c "$deb" > /tmp/deb-contents.txt 2>/dev/null || true
  # The launcher only reads this exact location, so a .desktop parked
  # anywhere else would install an app that never appears.
  if ! grep -q 'usr/share/APPLaunch/applications/.*\.desktop$' /tmp/deb-contents.txt; then
    ERRORS="${ERRORS}- ❌ \`$fname\` is missing usr/share/APPLaunch/applications/*.desktop\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 缺少 usr/share/APPLaunch/applications/*.desktop\n"
  fi
  # setuid/setgid bits in the archive listing (perm string like -rwsr-xr-x)
  if awk '{print $1}' /tmp/deb-contents.txt | grep -qE '^[-l].{2}[sS]|^[-l].{5}[sS]'; then
    ERRORS="${ERRORS}- ❌ \`$fname\` contains setuid/setgid files\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 包含 setuid/setgid 文件\n"
  fi
  if awk '{print $1}' /tmp/deb-contents.txt | grep -qE '^[bc]'; then
    ERRORS="${ERRORS}- ❌ \`$fname\` contains device files\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 包含设备文件\n"
  fi
  # Install locations, by the same script and wording the portal channel
  # uses, so a package is judged identically whichever way it arrives.
  rm -f /tmp/bad-paths.txt /tmp/path-help.md /tmp/bad-paths-zh.txt /tmp/path-help-zh.md
  BOT_COMMENT_LANGUAGE=en python3 /tmp/install_path_policy.py \
    "$ctrl_pkg" "$deb" /tmp/bad-paths.txt /tmp/path-help.md
  if [ -s /tmp/bad-paths.txt ]; then
    BOT_COMMENT_LANGUAGE=zh python3 /tmp/install_path_policy.py "$ctrl_pkg" "$deb" /tmp/bad-paths-zh.txt /tmp/path-help-zh.md
    ERRORS="${ERRORS}- ❌ \`$fname\` installs files in disallowed locations:\n$(sed 's/^/    /' /tmp/bad-paths.txt)\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 将文件安装在不允许的位置：\n$(sed 's/^/    /' /tmp/bad-paths-zh.txt)\n"
    # The rule and the fix-it prompt are the same for every package, so
    # keep the first one and state it once after the error list.
    [ -s /tmp/path-help-final.md ] || cp /tmp/path-help.md /tmp/path-help-final.md
    [ -s /tmp/path-help-zh-final.md ] || cp /tmp/path-help-zh.md /tmp/path-help-zh-final.md
  fi
  # maintainer scripts: dangerous patterns
  rm -rf /tmp/ctrl && dpkg-deb -e "$deb" /tmp/ctrl 2>/dev/null || true
  for scr in preinst postinst prerm postrm; do
    [ -f "/tmp/ctrl/$scr" ] || continue
    if grep -qE 'rm[[:space:]]+(-[a-zA-Z]+[[:space:]]+)*(/([[:space:]]|$)|/(bin|etc|usr|var|home|boot|lib))|(curl|wget)[^|]*\|[[:space:]]*(ba)?sh|mkfs|/etc/(passwd|shadow|sudoers)|dd[[:space:]][^|]*of=/dev/' "/tmp/ctrl/$scr"; then
      ERRORS="${ERRORS}- ❌ \`$fname\` has a dangerous pattern in maintainer script $scr\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 的维护者脚本 $scr 中有危险模式\n"
    fi
  done
  # apps must NOT run as root: reject bundled systemd *system* services
  # that run as root (no User=, User=root/0, and no DynamicUser=yes).
  ROOT_SVC=$(python3 - "$deb" <<'PY'
import io, subprocess, sys, tarfile
DIRS = ("lib/systemd/system/", "usr/lib/systemd/system/", "etc/systemd/system/")
def runs_as_root(text):
    in_service = False; user = None; dyn = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;": continue
        if line.startswith("[") and line.endswith("]"):
            in_service = line.lower() == "[service]"; continue
        if not in_service or "=" not in line: continue
        k, _, v = line.partition("="); k = k.strip().lower(); v = v.strip()
        if k == "user": user = v
        elif k == "dynamicuser": dyn = v.lower() in ("1", "yes", "true", "on")
    if dyn: return False
    if not user: return True
    return user in ("root", "0")
try:
    tb = subprocess.run(["dpkg-deb", "--fsys-tarfile", sys.argv[1]], capture_output=True, check=True).stdout
except Exception:
    sys.exit(0)
out = []
with tarfile.open(fileobj=io.BytesIO(tb)) as tf:
    for m in tf.getmembers():
        if not m.isfile(): continue
        n = m.name.lstrip("./")
        if not (n.endswith(".service") and n.startswith(DIRS)): continue
        f = tf.extractfile(m)
        if f and runs_as_root(f.read().decode("utf-8", "replace")): out.append(n)
print("\n".join(out))
PY
)
  if [ -n "$ROOT_SVC" ]; then
    ERRORS="${ERRORS}- ❌ \`$fname\` must not run as root; these systemd services run as root (add User=<non-root> to [Service]):\n$(echo "$ROOT_SVC" | sed 's/^/    /')\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$fname\` 不得以 root 运行；以下 systemd 服务以 root 运行（请在 [Service] 中添加 User=<非 root 用户>）：\n$(echo "$ROOT_SVC" | sed 's/^/    /')\n"
  fi
  if ! echo "$ctrl_pkg" | grep -qP '^[a-z0-9][a-z0-9.+\-]+$'; then
    ERRORS="${ERRORS}- ❌ Invalid package name: '$ctrl_pkg'\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 无效的包名：'$ctrl_pkg'\n"
  fi
  expected_name="${ctrl_pkg}_${new_ver}_${ctrl_arch}.deb"
  # GitHub release assets sanitize '~' and ':' to '.'; allow either form.
  if [[ "$fname" != "$expected_name" && "$fname" != "${expected_name//[\~:]/.}" ]]; then
    ERRORS="${ERRORS}- ❌ filename '$fname' should be '$expected_name'\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 文件名 '$fname' 应为 '$expected_name'\n"
  fi

  # --- ownership: the submitted manifest must record `uploaded_by` ==
  #     the PR author, and (if the package already exists) the recorded
  #     owner must be the PR author. No maintainer-email matching. ---
  manifest_owner=$(jq -r '.uploaded_by // empty' "$manifest" | tr '[:upper:]' '[:lower:]')
  if [[ -z "$manifest_owner" ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` is missing \`uploaded_by\` (should be your GitHub login '${PR_AUTHOR}'; re-run \`czdev publish\`)\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 缺少 \`uploaded_by\`（应为你的 GitHub 登录名 '${PR_AUTHOR}'；请重新运行 \`czdev publish\`）\n"
  elif [[ "$manifest_owner" != "$author_lc" ]]; then
    ERRORS="${ERRORS}- ❌ \`$manifest\` records uploaded_by '@${manifest_owner}' but the verified submitter is '@${PR_AUTHOR}'\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$manifest\` 记录的 uploaded_by 为 '@${manifest_owner}'，但核实的投稿人为 '@${PR_AUTHOR}'\n"
  fi

  # Existing owner + latest version from the manifests on base.
  existing_ver=""; latest_manifest=""
  for ex in $(git ls-tree -r "$BASE_SHA" --name-only -- "pool/main/$dir_pkg/" | grep '\.deb\.release\.json$' || true); do
    v=$(git show "$BASE_SHA:$ex" | jq -r '.version // empty' 2>/dev/null || true)
    if [[ -n "$v" ]] && { [[ -z "$existing_ver" ]] || dpkg --compare-versions "$v" gt "$existing_ver" 2>/dev/null; }; then
      existing_ver="$v"; latest_manifest="$ex"
    fi
  done
  if [[ -n "$latest_manifest" ]]; then
    owner_login=$(git show "$BASE_SHA:$latest_manifest" | jq -r '.uploaded_by // empty' 2>/dev/null | tr '[:upper:]' '[:lower:]' || true)
    # Legacy manifests have no uploaded_by: derive from the published
    # binary's Maintainer noreply address.
    if [[ -z "$owner_login" ]]; then
      ourl=$(git show "$BASE_SHA:$latest_manifest" | jq -r '.url // empty' 2>/dev/null || true)
      if [[ -n "$ourl" ]] && curl -fsL --max-time 300 -o /tmp/owner.deb "$ourl" 2>/dev/null; then
        om=$(dpkg-deb -f /tmp/owner.deb Maintainer 2>/dev/null | grep -oP '<\K[^>]+' | tr '[:upper:]' '[:lower:]' || true)
        owner_login=$(printf '%s' "$om" | sed -nE 's/^([0-9]+\+)?([^@]+)@users\.noreply\.github\.com$/\2/p')
      fi
    fi
    if [[ -n "$owner_login" && "$owner_login" != "$author_lc" ]]; then
      ERRORS="${ERRORS}- ❌ package '$dir_pkg' is owned by @${owner_login}; only the original uploader can update it\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 软件包 '$dir_pkg' 归 @${owner_login} 所有；只有原始上传者才能更新\n"
    fi
  fi
  if [[ -n "$existing_ver" ]] && dpkg --compare-versions "$new_ver" le "$existing_ver" 2>/dev/null; then
    ERRORS="${ERRORS}- ❌ Version $new_ver is not newer than existing $existing_ver\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 版本 $new_ver 不高于现有版本 $existing_ver\n"
  fi

  # The facts a reviewer wants (sizes, binaries), in the same table
  # the portal channel puts in its PR body. Taken from the base branch
  # like the policies; optional, so its absence never blocks a PR.
  if git show "$BASE_SHA:.github/scripts/deb_summary.py" > /tmp/deb_summary.py 2>/dev/null; then
    SUMMARIES="${SUMMARIES}### \`$fname\`\n\n$(BOT_COMMENT_LANGUAGE=en python3 /tmp/deb_summary.py "$deb" "$existing_ver")\n| SHA-256 | \`$sha\` |\n\n"
    SUMMARIES_ZH="${SUMMARIES_ZH}### \`$fname\`\n\n$(BOT_COMMENT_LANGUAGE=zh python3 /tmp/deb_summary.py "$deb" "$existing_ver")\n| SHA-256 | \`$sha\` |\n\n"
  fi

  if [[ -z "$ERRORS" ]]; then echo "✓ $fname passed"; fi
done

# Store metadata, by the same script and wording the portal channel
# uses. Runs for every touched package that still has a meta.json
# after the PR (an unpublish that removes the directory is exempt),
# so updating a package also means settling its metadata debts.
WARNINGS=""
WARNINGS_ZH=""
for tp in $TOUCHED_PKGS; do
  [ -f "pool/main/$tp/meta.json" ] || continue
  rm -f /tmp/meta-errors.txt /tmp/meta-warnings.txt /tmp/meta-help.md /tmp/meta-errors-zh.txt /tmp/meta-warnings-zh.txt /tmp/meta-help-zh.md
  DEB_MAINTAINER=$(cat "/tmp/maint-$tp.txt" 2>/dev/null || true)
  export DEB_MAINTAINER
  BOT_COMMENT_LANGUAGE=en python3 /tmp/store_meta_policy.py "$tp" "pool/main/$tp" pool/main \
    /tmp/meta-errors.txt /tmp/meta-warnings.txt /tmp/meta-help.md
  BOT_COMMENT_LANGUAGE=zh python3 /tmp/store_meta_policy.py "$tp" "pool/main/$tp" pool/main /tmp/meta-errors-zh.txt /tmp/meta-warnings-zh.txt /tmp/meta-help-zh.md
  if [ -s /tmp/meta-errors.txt ]; then
    ERRORS="${ERRORS}- ❌ \`$tp\` store metadata is incomplete or invalid:\n$(sed 's/^/    /' /tmp/meta-errors.txt)\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ \`$tp\` 的商店元数据不完整或无效：\n$(sed 's/^/    /' /tmp/meta-errors-zh.txt)\n"
    [ -s /tmp/meta-help-final.md ] || cp /tmp/meta-help.md /tmp/meta-help-final.md
    [ -s /tmp/meta-help-zh-final.md ] || cp /tmp/meta-help-zh.md /tmp/meta-help-zh-final.md
  fi
  if [ -s /tmp/meta-warnings.txt ]; then
    WARNINGS="${WARNINGS}$(sed "s/^/- ⚠️ \`$tp\`: /" /tmp/meta-warnings.txt)\n"
    WARNINGS_ZH="${WARNINGS_ZH}$(sed "s/^/- ⚠️ \`$tp\`: /" /tmp/meta-warnings-zh.txt)"
  fi
done

# First release of a new package name is gated on a human: the
# privileged stage re-derives this on its own and will not auto-merge
# (this note is informational — the artifact is untrusted).
NEW_PKGS=""
for tp in $TOUCHED_PKGS; do
  # Check each package separately, including a directory left by an
  # earlier incomplete submission. Match names literally (e.g. a.b vs axb).
  if git ls-tree --name-only "$BASE_SHA:pool/main/$tp" 2>/dev/null | grep -E '^[^/]+\.deb\.release\.json$' >/dev/null; then
    continue
  fi
  # Removing the entire orphaned directory is a cleanup, not a release.
  if ! git cat-file -e "$HEAD_SHA:pool/main/$tp" 2>/dev/null; then continue; fi
  NEW_PKGS="${NEW_PKGS}${tp}\n"
  found=false
  for added in $ADDED_MANIFESTS; do
    if [[ "${added%/*}" == "pool/main/$tp" ]]; then found=true; break; fi
  done
  if [[ "$found" != true ]]; then
    ERRORS="${ERRORS}- ❌ First release of \`$tp\` requires a new \`pool/main/$tp/*.deb.release.json\` manifest. Run \`czdev publish\` with the original .deb.\n"
    ERRORS_ZH="${ERRORS_ZH}- ❌ 首次发布 \`$tp\` 必须新增 \`pool/main/$tp/*.deb.release.json\` 发布清单。请使用原始 .deb 重新执行 \`czdev publish\`。\n"
  fi
done

# Ownership check for deleted manifests: only the recorded uploader
# (or, for legacy manifests, the Maintainer-noreply login) may remove.
DELETED=$(git diff --no-renames --name-only --diff-filter=D "$DIFF_BASE_SHA".."$HEAD_SHA" | grep '\.deb\.release\.json$' || true)
for manifest in $DELETED; do
  owner_login=$(git show "$BASE_SHA:$manifest" | jq -r '.uploaded_by // empty' 2>/dev/null | tr '[:upper:]' '[:lower:]' || true)
  if [[ -z "$owner_login" ]]; then
    url=$(git show "$BASE_SHA:$manifest" | jq -r '.url // empty' 2>/dev/null || true)
    [[ -z "$url" ]] && continue
    deb="/tmp/del-$(basename "$manifest").deb"
    if curl -fsL --max-time 600 -o "$deb" "$url" 2>/dev/null; then
      om=$(dpkg-deb -f "$deb" Maintainer 2>/dev/null | grep -oP '<\K[^>]+' | tr '[:upper:]' '[:lower:]' || true)
      owner_login=$(printf '%s' "$om" | sed -nE 's/^([0-9]+\+)?([^@]+)@users\.noreply\.github\.com$/\2/p')
    fi
  fi
  if [[ -n "$owner_login" && "$owner_login" != "$author_lc" ]]; then
    ERRORS="${ERRORS}- ❌ Cannot delete \`$manifest\`: package is owned by @${owner_login}, not @${PR_AUTHOR}\n"; ERRORS_ZH="${ERRORS_ZH}- ❌ 不能删除 \`$manifest\`：软件包归 @${owner_login} 所有，而非 @${PR_AUTHOR}\n"
  fi
done

if [[ -n "$ERRORS" ]]; then
  {
    echo "## ❌ Package Validation Failed"; echo; echo -e "$ERRORS"
    [ -s /tmp/path-help-final.md ] && { echo; cat /tmp/path-help-final.md; }
    [ -s /tmp/meta-help-final.md ] && { echo; cat /tmp/meta-help-final.md; }
    [[ -n "$WARNINGS" ]] && { echo; echo "Suggestions (non-blocking):"; echo -e "$WARNINGS"; }
    [[ -n "$SUMMARIES" ]] && { echo; echo "## Package details"; echo; printf '%b' "$SUMMARIES"; }
    echo; echo "*If you believe this is an error, contact a maintainer.*"
    echo; echo "---"; echo
    echo "## ❌ 安装包校验失败"; echo; echo -e "$ERRORS_ZH"
    [ -s /tmp/path-help-zh-final.md ] && { echo; cat /tmp/path-help-zh-final.md; }
    [ -s /tmp/meta-help-zh-final.md ] && { echo; cat /tmp/meta-help-zh-final.md; }
    [[ -n "$WARNINGS_ZH" ]] && { echo; echo "建议（不阻断）："; echo -e "$WARNINGS_ZH"; }
    [[ -n "$SUMMARIES_ZH" ]] && { echo; echo "## 安装包信息"; echo; printf '%b' "$SUMMARIES_ZH"; }
    echo; echo "*如果你认为这是误判，请联系维护者。*"
  } > /tmp/out/result.md
  echo "status=failure" >> "$GITHUB_OUTPUT"
else
  {
    echo "## ✅ Package Validation Passed"; echo
    if [[ -n "$NEW_PKGS" ]]; then
      NEW_LIST=$(echo -e "$NEW_PKGS" | tr '\n' ' ' | sed 's/ $//')
      echo "All checks passed. 🆕 This is the first release of a new app ($NEW_LIST),"
      echo "so per store policy it will **not merge automatically**: please post a short"
      echo "video of the app running on a real device in this PR (a phone recording is"
      echo "fine). A maintainer will review and merge it. Later version updates merge"
      echo "automatically."
    else
      echo "All checks passed. This update will be merged automatically."
    fi
    [[ -n "$WARNINGS" ]] && { echo; echo "Suggestions (non-blocking):"; echo -e "$WARNINGS"; }
    [[ -n "$SUMMARIES" ]] && { echo; echo "## Package details"; echo; printf '%b' "$SUMMARIES"; }
    echo; echo "---"; echo
    echo "## ✅ 安装包校验通过"; echo
    if [[ -n "$NEW_PKGS" ]]; then
      echo "自动校验全部通过。🆕 这是新应用的首次发布（${NEW_LIST}），"
      echo "按商店政策**不会自动合并**：请在本 PR 评论区发一段应用在真机上运行的演示视频"
      echo "（手机拍摄即可），维护者查看后会手动合并上架。后续版本更新会自动合并。"
    else
      echo "自动校验全部通过，此版本更新将自动合并上架。"
    fi
    [[ -n "$WARNINGS_ZH" ]] && { echo; echo "建议（不阻断）："; echo -e "$WARNINGS_ZH"; }
    [[ -n "$SUMMARIES_ZH" ]] && { echo; echo "## 安装包信息"; echo; printf '%b' "$SUMMARIES_ZH"; }
  } > /tmp/out/result.md
  echo "status=success" >> "$GITHUB_OUTPUT"
fi
cat /tmp/out/result.md
