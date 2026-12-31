#!/usr/bin/env python3
"""
Local-first multi-round Codex code review loop runner.

Subcommands:
  start   Run Round 1 review on local base..HEAD and write local markdown archive.
  reply   Append developer triage / fixes for the current round to the archive.
  next    Run Round 2~3 incremental review via `codex exec resume <session_id>`.
  publish Publish a single sanitized summary comment to GitHub PR or GitLab MR.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

CODEX_MODEL = "gpt-6.3-astra"
CODEX_EFFORT = "medium"
DEFAULT_LOG_ROOT = Path.home() / ".local" / "share" / "codex-reviews"
DEFAULT_KEEP_DAYS = 30
DEFAULT_KEEP_MAX = 30
MAX_ROUNDS = 3
MAX_INLINE_DIFF_BYTES = 120_000

STATE_START = "<!-- codex-review-state"
STATE_END = "-->"

# Use ASCII identifier boundaries so Chinese-adjacent tokens (e.g. "采用medium强度", "由Agent审查")
# are caught while normal English superstrings (e.g. "management") are not false-flagged.
_B_L = r"(?<![A-Za-z0-9_])"
_B_R = r"(?![A-Za-z0-9_])"
SANITIZE_PATTERNS = [
    re.compile(rf"{_B_L}codex{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}astra{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}gpt-[A-Za-z0-9._-]+", re.IGNORECASE),
    re.compile(rf"{_B_L}medium{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}agent{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}antigravity{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}zd-mode{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}session[_ ]?id{_B_R}", re.IGNORECASE),
    re.compile(rf"{_B_L}model_reasoning_effort{_B_R}", re.IGNORECASE),
]


def resolve_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    default_bin = "/Users/zhangdong/.npm-global/bin/codex"
    if Path(default_bin).exists():
        return default_bin
    found = shutil.which("codex")
    if found:
        return found
    raise RuntimeError("codex binary not found; set CODEX_BIN or install codex CLI")


def run_cmd(
    cmd: list[str],
    cwd: str | Path | None = None,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        input=input_text,
        text=True,
        capture_output=True,
        env=merged_env,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = run_cmd(["git", "-C", str(repo), *args], check=check)
    return proc.stdout.strip()


def resolve_repo_root(path_str: str) -> Path:
    p = Path(path_str).expanduser().resolve()
    root = git(p, "rev-parse", "--show-toplevel")
    return Path(root).resolve()


def detect_base_ref(repo: Path, explicit_base: str | None) -> str:
    if explicit_base:
        return explicit_base
    proc = run_cmd(
        ["git", "-C", str(repo), "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    current = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    for candidate in ("poms_feature", "my-custom", "main", "master", "origin/main", "origin/master"):
        if candidate == current:
            continue
        chk = run_cmd(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", candidate], check=False)
        if chk.returncode == 0:
            return candidate
    raise RuntimeError(f"Cannot auto-detect base branch for {repo}; pass --base explicitly.")


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip())
    return s.strip("-") or "default"


def short_sha(sha: str) -> str:
    return sha[:8] if sha else ""


def collect_diff_bundle(repo: Path, base_ref: str, head_ref: str) -> dict[str, Any]:
    # Strictly fail if either commit/ref is unreachable (e.g., after rebase/history rewrite).
    try:
        git(repo, "rev-parse", "--verify", f"{base_ref}^{{commit}}", check=True)
        git(repo, "rev-parse", "--verify", f"{head_ref}^{{commit}}", check=True)
        log_out = git(repo, "log", "--oneline", f"{base_ref}..{head_ref}", check=True)
        stat_out = git(repo, "diff", "--stat", f"{base_ref}..{head_ref}", check=True)
        diff_out = git(repo, "diff", f"{base_ref}..{head_ref}", check=True)
    except RuntimeError as exc:
        raise RuntimeError(
            f"Failed to collect git diff for {repo} ({base_ref}..{head_ref}). "
            f"History may have been rewritten; re-establish review baseline.\n{exc}"
        ) from exc

    truncated = False
    if len(diff_out.encode("utf-8")) > MAX_INLINE_DIFF_BYTES:
        truncated = True
        diff_out = diff_out.encode("utf-8")[:MAX_INLINE_DIFF_BYTES].decode("utf-8", errors="ignore")
        diff_out += "\n... [diff truncated due to size; inspect specific changed files read-only if needed] ..."
    return {
        "log": log_out or "(no commits in range)",
        "stat": stat_out or "(no diff)",
        "diff": diff_out or "(empty diff)",
        "truncated": truncated,
    }


def extract_session_id(combined_output: str) -> str | None:
    patterns = [
        re.compile(r"session\s+id\s*[:=]\s*([0-9a-fA-F-]{8,})", re.IGNORECASE),
        re.compile(r"thread_id[\"']?\s*[:=]\s*[\"']?([0-9a-fA-F-]{8,})", re.IGNORECASE),
    ]
    for pat in patterns:
        m = pat.search(combined_output)
        if m:
            return m.group(1)
    return None


def extract_verdict(review_text: str) -> str:
    """Strictly parse verdict from the last non-empty line only.

    Never auto-approve on missing, malformed, or conflicting verdicts.
    """
    non_empty_lines = [ln.strip() for ln in review_text.splitlines() if ln.strip()]
    if not non_empty_lines:
        return "CHANGES_REQUESTED"

    last_line = non_empty_lines[-1]
    last_match = re.fullmatch(r"VERDICT\s*:\s*(APPROVE|CHANGES_REQUESTED)", last_line)
    if not last_match:
        return "CHANGES_REQUESTED"

    all_verdict_lines = [
        m.group(1)
        for ln in non_empty_lines
        if (m := re.fullmatch(r"VERDICT\s*:\s*(APPROVE|CHANGES_REQUESTED)", ln))
    ]
    if len(set(all_verdict_lines)) > 1:
        return "CHANGES_REQUESTED"

    return last_match.group(1)


def delete_codex_session(session_id: str) -> bool:
    if not session_id:
        return False
    codex_bin = resolve_codex_bin()
    proc = run_cmd([codex_bin, "delete", "--force", session_id], check=False)
    return proc.returncode == 0


def load_record(record_path: Path) -> tuple[dict[str, Any], str]:
    raw = record_path.read_text(encoding="utf-8")
    m = re.search(rf"{re.escape(STATE_START)}\n(.*?)\n{re.escape(STATE_END)}", raw, re.DOTALL)
    if not m:
        raise RuntimeError(f"State header not found in {record_path}")
    state = json.loads(m.group(1))
    return state, raw


def save_record(record_path: Path, state: dict[str, Any], body: str, exclusive: bool = False) -> None:
    state_block = f"{STATE_START}\n{json.dumps(state, ensure_ascii=False)}\n{STATE_END}"
    if STATE_START in body:
        new_text = re.sub(
            rf"{re.escape(STATE_START)}\n.*?\n{re.escape(STATE_END)}",
            lambda _: state_block,
            body,
            count=1,
            flags=re.DOTALL,
        )
    else:
        new_text = f"{state_block}\n\n{body.lstrip()}"
    record_path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with record_path.open("x", encoding="utf-8") as fh:
            fh.write(new_text)
        return

    # Atomic write via same-directory temp file + os.replace so failures never truncate existing archive.
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=record_path.parent,
            prefix=f".{record_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, record_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def find_active_records_for_scope(project_dir: Path, repo_branch_key: list[tuple[str, str]]) -> list[Path]:
    if not project_dir.exists():
        return []
    active: list[Path] = []
    target_key = sorted(repo_branch_key)
    for md in sorted(project_dir.glob("*.md")):
        try:
            state, _ = load_record(md)
        except Exception:
            continue
        if state.get("status") not in ("IN_PROGRESS", "PENDING_DECISION"):
            continue
        rec_key = sorted((str(Path(r["path"]).resolve()), r.get("branch", "")) for r in state.get("repos", []))
        if rec_key == target_key:
            active.append(md)
    return active


def allocate_and_reserve_record_path(project_dir: Path, stem: str) -> Path:
    """Atomically reserve a unique record file path via exclusive create (O_CREAT|O_EXCL)."""
    project_dir.mkdir(parents=True, exist_ok=True)
    idx = 1
    while True:
        name = f"{stem}.md" if idx == 1 else f"{stem}_{idx}.md"
        candidate = project_dir / name
        try:
            with candidate.open("x", encoding="utf-8") as fh:
                fh.write("")
            return candidate
        except FileExistsError:
            idx += 1


def prune_old_records(project_dir: Path, keep_days: int, keep_max: int, exclude: Path | None = None) -> list[Path]:
    if not project_dir.exists():
        return []
    now = dt.datetime.now().timestamp()
    cutoff = now - keep_days * 86400
    approved_files: list[tuple[float, Path]] = []
    for md in project_dir.glob("*.md"):
        if exclude and md.resolve() == exclude.resolve():
            continue
        try:
            state, _ = load_record(md)
        except Exception:
            continue
        if state.get("status") != "APPROVE":
            continue
        approved_files.append((md.stat().st_mtime, md))

    approved_files.sort(key=lambda item: item[0], reverse=True)
    deleted: list[Path] = []
    for idx, (mtime, path) in enumerate(approved_files):
        if idx >= keep_max or mtime < cutoff:
            try:
                path.unlink()
                deleted.append(path)
            except OSError:
                pass
    return deleted


def resolve_base_overrides(unique_repos: list[Path], raw_bases: list[str] | None) -> tuple[dict[str, str], str | None]:
    name_counts: dict[str, int] = {}
    for rp in unique_repos:
        name_counts[rp.name] = name_counts.get(rp.name, 0) + 1

    path_map: dict[str, str] = {}
    default_base: str | None = None
    for b in raw_bases or []:
        if "=" not in b:
            default_base = b
            continue
        k, v = b.split("=", 1)
        k_path = Path(k).expanduser()
        matched_by_path = [rp for rp in unique_repos if k_path.is_absolute() and rp == k_path.resolve()]
        if matched_by_path:
            path_map[str(matched_by_path[0])] = v
            continue
        matched_by_name = [rp for rp in unique_repos if rp.name == k]
        if len(matched_by_name) > 1:
            raise RuntimeError(
                f"Ambiguous --base override '{b}': multiple repos share directory name '{k}'. "
                f"Use absolute repo path as key: '<abs-path>=<base>'."
            )
        if len(matched_by_name) == 1:
            path_map[str(matched_by_name[0])] = v
        else:
            raise RuntimeError(f"--base override key '{k}' does not match any specified --repo.")
    return path_map, default_base


def build_round1_prompt(
    repos_info: list[dict[str, Any]],
    bundles: dict[str, dict[str, Any]],
    context: str,
) -> str:
    sections = []
    for info in repos_info:
        b = bundles[info["path"]]
        sections.append(
            f"### Repo: {info['name']} ({info['path']})\n"
            f"- Range: `{info['base']}..{short_sha(info['head'])}` (branch `{info['branch']}`)\n"
            f"- Commits:\n```\n{b['log']}\n```\n"
            f"- Diff Stat:\n```\n{b['stat']}\n```\n"
            f"- Diff:\n```diff\n{b['diff']}\n```"
        )
    extra_ctx = f"\n## 开发方补充说明与已执行验证\n{context.strip()}\n" if context.strip() else ""
    return f"""你是一名严格、务实的高级代码审查工程师。现在进行 **Round 1/{MAX_ROUNDS}** 首审。

## 审查硬规则
1. 只将 **P0/P1 真实阻断项** 列入「阻断项清单」：明确 Bug、跨仓契约不匹配、并发/锁/事务/数据安全、破坏性回归、核心测试缺失。
2. 代码风格、命名偏好、无关历史债**不得作为阻断项**（如有价值可放「非阻断备注」）。
3. 每条阻断项必须包含：`file:line` + 触发路径 + 实际影响 + 最小修复方向。
4. 禁止重复执行耗时的构建或单测命令（以开发方提供的验证结果为准；仅在必要时只读查看相关源码上下文）。
5. 输出正文严禁出现任何工具名、模型名、思考强度或会话编号。
6. 在输出末尾**单独一行**给出最终裁决：`VERDICT: APPROVE` 或 `VERDICT: CHANGES_REQUESTED`。
{extra_ctx}
## 本次变更内容
{chr(10).join(sections)}
"""


def build_next_round_prompt(
    round_num: int,
    repos_info: list[dict[str, Any]],
    inc_bundles: dict[str, dict[str, Any]],
    last_reply: str,
    context: str,
) -> str:
    sections = []
    for info in repos_info:
        b = inc_bundles[info["path"]]
        sections.append(
            f"### Repo: {info['name']} ({info['path']})\n"
            f"- Incremental Range: `{short_sha(info['prev_head'])}..{short_sha(info['head'])}`\n"
            f"- New Commits:\n```\n{b['log']}\n```\n"
            f"- Incremental Diff:\n```diff\n{b['diff']}\n```"
        )
    extra_ctx = f"\n## 补充验证说明\n{context.strip()}\n" if context.strip() else ""
    return f"""现在进行 **Round {round_num}/{MAX_ROUNDS}** 复审。

## 复审硬规则（严禁发散）
1. **只核验**上一轮阻断项是否已修复干净，或开发方的驳回依据是否成立。
2. **只检查**本轮增量提交（`prev_HEAD..HEAD`）直接引入且影响原目标的回归。
3. **禁止**对未改动的老代码发散新的阻断项（其他发现仅可放「非阻断备注」）。
4. 禁止重复执行耗时的构建或单测命令；输出严禁包含任何工具名、模型名或会话编号。
5. 在输出末尾**单独一行**给出最终裁决：`VERDICT: APPROVE` 或 `VERDICT: CHANGES_REQUESTED`。

## 上一轮开发方修改回复
{last_reply or "(未记录修改回复)"}
{extra_ctx}
## 本轮增量变更
{chr(10).join(sections)}
"""


def run_codex_review(
    mode: str,
    cwd: Path,
    add_dirs: list[Path],
    prompt: str,
    session_id: str | None = None,
) -> tuple[str, str | None, str]:
    codex_bin = resolve_codex_bin()
    with tempfile.NamedTemporaryFile(mode="w+", suffix=".md", delete=False) as tmp:
        out_path = Path(tmp.name)
    try:
        if mode == "start":
            cmd = [
                codex_bin,
                "exec",
                "-m",
                CODEX_MODEL,
                "-c",
                f'model_reasoning_effort="{CODEX_EFFORT}"',
                "--sandbox",
                "read-only",
                "-C",
                str(cwd),
                "--output-last-message",
                str(out_path),
            ]
            for d in add_dirs:
                cmd.extend(["--add-dir", str(d)])
            cmd.append("-")
            proc = run_cmd(cmd, input_text=prompt, check=True)
        else:
            if not session_id:
                raise RuntimeError("Missing session_id for resume")
            cmd = [
                codex_bin,
                "exec",
                "resume",
                session_id,
                "-m",
                CODEX_MODEL,
                "-c",
                f'model_reasoning_effort="{CODEX_EFFORT}"',
                "--output-last-message",
                str(out_path),
                "-",
            ]
            proc = run_cmd(cmd, cwd=cwd, input_text=prompt, check=True)

        review_text = out_path.read_text(encoding="utf-8").strip() if out_path.exists() else ""
        combined = f"{proc.stdout}\n{proc.stderr}"
        found_sid = extract_session_id(combined) or session_id
        if not review_text:
            review_text = proc.stdout.strip()
        return review_text, found_sid, combined
    finally:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass


def check_sanitized(text: str) -> list[str]:
    hits: list[str] = []
    for pat in SANITIZE_PATTERNS:
        for m in pat.finditer(text):
            token = m.group(0)
            if token not in hits:
                hits.append(token)
    return hits


def parse_remote_platform(remote_url: str) -> dict[str, str]:
    url = remote_url.strip()
    if url.startswith("git@"):
        host_part, path_part = url.split(":", 1)
        host = host_part.split("@", 1)[1]
        repo_path = re.sub(r"\.git$", "", path_part.lstrip("/"))
        scheme = "https"
    else:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc
        if "@" in host:
            host = host.split("@", 1)[1]
        repo_path = re.sub(r"\.git$", "", parsed.path.lstrip("/"))
        scheme = parsed.scheme if parsed.scheme in ("http", "https") else "https"

    host_no_port = host.split(":")[0].lower()
    if host_no_port == "github.com":
        return {"platform": "github", "host": f"https://{host}", "repo_path": repo_path}
    return {"platform": "gitlab", "host": f"{scheme}://{host}", "repo_path": repo_path}


def generate_summary_from_record(state: dict[str, Any], raw_md: str) -> str:
    repos = state.get("repos", [])
    head_summary = ", ".join(f"{r['name']}@{short_sha(r['head'])}" for r in repos)
    range_summary = ", ".join(f"{r['name']}: `{r['base']}..{short_sha(r['head'])}`" for r in repos)
    status = state.get("status", "IN_PROGRESS")
    if status == "APPROVE":
        verdict_cn = "通过"
    elif status == "PENDING_DECISION":
        verdict_cn = "待人工裁决"
    else:
        verdict_cn = "审查进行中（未通过）"
    rounds = int(state.get("round", 1))

    replies = re.findall(r"(### \[修改回复 · Round \d+/\d+\].*?)(?=\n### \[|\Z)", raw_md, re.DOTALL)
    reviews = re.findall(r"(### \[Code Review · Round \d+/\d+\].*?)(?=\n### \[|\Z)", raw_md, re.DOTALL)

    lines = [
        f"### [Code Review 汇总] ({head_summary} · 共 {rounds} 轮 · 结论：{verdict_cn})",
        "",
        f"- **审查范围**：{range_summary}",
    ]
    if replies:
        lines.append("- **整改与回复记录**：")
        for rep in replies:
            rep_lines = [ln.strip() for ln in rep.splitlines()[1:] if ln.strip()]
            for ln in rep_lines[:8]:
                lines.append(f"  {ln}" if ln.startswith("-") else f"  - {ln}")
    elif status == "APPROVE" and rounds == 1:
        lines.append("- **审查结论**：首轮审查未发现 P0/P1 阻断项。")
    elif status == "APPROVE":
        lines.append("- **审查结论**：已完成多轮审查并通过。")
    else:
        lines.append("- **审查结论**：当前存在待处理阻断项，尚未通过。")

    if status != "APPROVE" and reviews:
        lines.append("")
        lines.append("**待处理项（末轮意见摘录）**：")
        last_rev_lines = [
            ln for ln in reviews[-1].splitlines()[1:] if not re.match(r"^\s*VERDICT\s*:", ln)
        ]
        lines.extend(last_rev_lines[:20])

    return "\n".join(lines).strip() + "\n"


def cmd_start(args: argparse.Namespace) -> int:
    raw_repos = args.repo or ["."]
    repo_paths = [resolve_repo_root(r) for r in raw_repos]
    seen: set[Path] = set()
    unique_repos: list[Path] = []
    for rp in repo_paths:
        if rp not in seen:
            seen.add(rp)
            unique_repos.append(rp)

    base_map, default_base = resolve_base_overrides(unique_repos, args.base)

    repos_info: list[dict[str, Any]] = []
    bundles: dict[str, dict[str, Any]] = {}
    for rp in unique_repos:
        rp_key = str(rp)
        name = rp.name
        base_ref = detect_base_ref(rp, base_map.get(rp_key, default_base))
        branch = git(rp, "rev-parse", "--abbrev-ref", "HEAD")
        head_sha = git(rp, "rev-parse", "HEAD")
        merge_base = git(rp, "merge-base", base_ref, "HEAD")
        bundles[rp_key] = collect_diff_bundle(rp, merge_base, "HEAD")
        repos_info.append(
            {
                "name": name,
                "path": rp_key,
                "branch": branch,
                "base": base_ref,
                "base_sha": merge_base,
                "head": head_sha,
                "prev_head": head_sha,
            }
        )

    if len(unique_repos) == 1:
        cwd = unique_repos[0]
        add_dirs: list[Path] = []
        project_slug = slugify(unique_repos[0].name)
        branch_slug = slugify(repos_info[0]["branch"])
    else:
        common = Path(os.path.commonpath([str(p) for p in unique_repos]))
        cwd = common
        add_dirs = [p for p in unique_repos if not str(p).startswith(str(common))]
        project_slug = slugify(common.name or "multi-repo")
        branch_slug = slugify("+".join(f"{r['name']}-{r['branch']}" for r in repos_info))[:80]

    today = dt.date.today().isoformat()
    log_root = Path(args.log_dir).expanduser().resolve() if args.log_dir else DEFAULT_LOG_ROOT
    project_dir = log_root / project_slug
    scope_key = [(r["path"], r["branch"]) for r in repos_info]

    active_records = find_active_records_for_scope(project_dir, scope_key)
    if active_records and not args.new:
        raise RuntimeError(
            f"Unfinished review archive already exists for this scope: {active_records[0]}\n"
            f"Continue it with `reply` / `next`, or pass --new to create a separate archive without overwriting."
        )

    prompt = build_round1_prompt(repos_info, bundles, args.context or "")
    if args.dry_run:
        print("=== DRY RUN: Round 1 Prompt ===")
        print(prompt)
        return 0

    record_path = allocate_and_reserve_record_path(project_dir, f"{today}_{branch_slug}")
    try:
        review_text, session_id, _ = run_codex_review("start", cwd, add_dirs, prompt)
    except Exception:
        # Remove empty placeholder if review invocation itself failed
        try:
            if record_path.exists() and record_path.stat().st_size == 0:
                record_path.unlink()
        except OSError:
            pass
        raise

    verdict = extract_verdict(review_text)
    status = "APPROVE" if verdict == "APPROVE" else "IN_PROGRESS"

    state = {
        "status": status,
        "round": 1,
        "max_rounds": MAX_ROUNDS,
        "session_id": session_id,
        "session_deleted": False,
        "cwd": str(cwd),
        "repos": repos_info,
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }

    head_tag = ", ".join(f"{r['name']}@{short_sha(r['head'])}" for r in repos_info)
    repo_rows = "\n".join(
        f"- `{r['name']}` ({r['path']}): `{r['base']}..{r['branch']}` (HEAD `{short_sha(r['head'])}`)"
        for r in repos_info
    )
    md_body = (
        f"# Code Review 档案：{project_slug} / `{branch_slug}`\n\n"
        f"- **创建时间**：{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"- **当前状态**：`{status}`（Round 1/{MAX_ROUNDS}）\n"
        f"{repo_rows}\n\n"
        f"---\n\n"
        f"### [Code Review · Round 1/{MAX_ROUNDS}] ({head_tag})\n\n"
        f"{review_text}\n"
    )
    # Persist archive BEFORE deleting session so a write failure never loses session/result.
    save_record(record_path, state, md_body, exclusive=False)

    session_deleted = False
    if verdict == "APPROVE" and session_id:
        session_deleted = delete_codex_session(session_id)
        if session_deleted:
            state["session_id"] = None
            state["session_deleted"] = True
            save_record(record_path, state, md_body, exclusive=False)

    pruned = prune_old_records(project_dir, args.keep_days, args.keep_max, exclude=record_path)

    print(f"RECORD: {record_path}")
    print(f"ROUND: 1/{MAX_ROUNDS}")
    print(f"VERDICT: {verdict}")
    print(f"STATUS: {status}")
    if session_deleted:
        print("SESSION: deleted (APPROVE)")
    else:
        print(f"SESSION_ID: {session_id or '(none)'}")
    if pruned:
        print(f"PRUNED_OLD_RECORDS: {len(pruned)}")
    print("\n--- REVIEW OUTPUT ---")
    print(review_text)
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    record_path = Path(args.record).expanduser().resolve()
    state, raw_md = load_record(record_path)

    if args.body_file:
        if args.body_file == "-":
            reply_body = sys.stdin.read().strip()
        else:
            reply_body = Path(args.body_file).expanduser().read_text(encoding="utf-8").strip()
    elif args.body:
        reply_body = args.body.strip()
    else:
        raise RuntimeError("Provide --body or --body-file")

    heads = []
    for r in state["repos"]:
        cur_head = git(Path(r["path"]), "rev-parse", "HEAD")
        heads.append(f"{r['name']}@{short_sha(cur_head)}")
    head_tag = ", ".join(heads)
    rnum = state["round"]

    tests_block = f"\n\n**验证结果**：\n{args.tests.strip()}" if args.tests else ""
    append_section = (
        f"\n---\n\n"
        f"### [修改回复 · Round {rnum}/{state['max_rounds']}] ({head_tag})\n\n"
        f"{reply_body}{tests_block}\n"
    )
    state["last_reply"] = reply_body + (f"\n\n验证结果：{args.tests.strip()}" if args.tests else "")
    state["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    save_record(record_path, state, raw_md.rstrip() + "\n" + append_section)
    print(f"UPDATED_RECORD: {record_path}")
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    record_path = Path(args.record).expanduser().resolve()
    state, raw_md = load_record(record_path)

    session_id = state.get("session_id")
    if not session_id:
        raise RuntimeError("No active session_id in record (already APPROVE/deleted).")

    next_round = int(state["round"]) + 1
    max_rounds = int(state.get("max_rounds", MAX_ROUNDS))
    if next_round > max_rounds and not args.force:
        raise RuntimeError(
            f"Already reached max rounds ({max_rounds}). "
            f"Pass --force to run an extra targeted verification round after manual decision."
        )

    # Collect incremental diffs before mutating any state so failures keep original archive intact.
    inc_bundles: dict[str, dict[str, Any]] = {}
    updated_repos: list[dict[str, Any]] = []
    for r in state["repos"]:
        rp = Path(r["path"])
        prev_head = r["head"]
        new_head = git(rp, "rev-parse", "HEAD")
        inc_bundles[r["path"]] = collect_diff_bundle(rp, prev_head, new_head)
        nr = dict(r)
        nr["prev_head"] = prev_head
        nr["head"] = new_head
        updated_repos.append(nr)

    prompt = build_next_round_prompt(
        next_round,
        updated_repos,
        inc_bundles,
        state.get("last_reply", ""),
        args.context or "",
    )
    if args.dry_run:
        print(f"=== DRY RUN: Round {next_round}/{max_rounds} Prompt ===")
        print(prompt)
        return 0

    cwd = Path(state["cwd"])
    review_text, new_sid, _ = run_codex_review("next", cwd, [], prompt, session_id=session_id)
    verdict = extract_verdict(review_text)

    if verdict == "APPROVE":
        status = "APPROVE"
    elif next_round >= max_rounds:
        status = "PENDING_DECISION"
    else:
        status = "IN_PROGRESS"

    active_sid = new_sid or session_id
    state["repos"] = updated_repos
    state["round"] = next_round
    state["status"] = status
    state["session_id"] = active_sid
    state["session_deleted"] = False
    state["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")

    head_tag = ", ".join(f"{r['name']}@{short_sha(r['head'])}" for r in updated_repos)
    append_section = (
        f"\n---\n\n"
        f"### [Code Review · Round {next_round}/{max_rounds}] ({head_tag})\n\n"
        f"{review_text}\n"
    )
    if status == "PENDING_DECISION":
        append_section += (
            f"\n### [审查收尾 · 待人工裁决]\n\n"
            f"- 已完成 {next_round} 轮审查，仍有未收敛项。会话已保留，人工裁决修改后可用 `--force` 触发 1 轮定向复核。\n"
        )

    updated_md = re.sub(
        r"(- \*\*当前状态\*\*：)`[^`]+`（Round \d+/\d+）",
        rf"\1`{status}`（Round {next_round}/{max_rounds}）",
        raw_md.rstrip(),
        count=1,
    )
    final_md = updated_md + "\n" + append_section
    # Persist archive BEFORE deleting session so write failure never loses session/result.
    save_record(record_path, state, final_md)

    session_deleted = False
    if verdict == "APPROVE" and active_sid:
        session_deleted = delete_codex_session(active_sid)
        if session_deleted:
            state["session_id"] = None
            state["session_deleted"] = True
            save_record(record_path, state, final_md)

    pruned: list[Path] = []
    if status == "APPROVE":
        pruned = prune_old_records(record_path.parent, args.keep_days, args.keep_max, exclude=record_path)

    print(f"RECORD: {record_path}")
    print(f"ROUND: {next_round}/{max_rounds}")
    print(f"VERDICT: {verdict}")
    print(f"STATUS: {status}")
    if session_deleted:
        print("SESSION: deleted (APPROVE)")
    else:
        print(f"SESSION_ID: {state['session_id'] or '(none)'}")
    if pruned:
        print(f"PRUNED_OLD_RECORDS: {len(pruned)}")
    print("\n--- REVIEW OUTPUT ---")
    print(review_text)
    return 0


def resolve_publish_repo_entry(state: dict[str, Any], explicit_repo: str) -> dict[str, Any]:
    repos = state.get("repos", [])
    if not repos:
        raise RuntimeError("No repositories recorded in archive.")
    if explicit_repo:
        target_root = str(resolve_repo_root(explicit_repo))
        for entry in repos:
            if str(Path(entry["path"]).resolve()) == target_root:
                return entry
        raise RuntimeError(
            f"Repository '{target_root}' does not belong to this review archive. "
            f"Recorded repos: {[r['path'] for r in repos]}"
        )
    if len(repos) == 1:
        return repos[0]
    raise RuntimeError("Multi-repo record: pass --repo <path> to specify which repository PR/MR to comment on.")


def cmd_publish(args: argparse.Namespace) -> int:
    record_path = Path(args.record).expanduser().resolve()
    state, raw_md = load_record(record_path)

    status = state.get("status", "IN_PROGRESS")
    if status == "IN_PROGRESS" and not args.allow_in_progress:
        raise RuntimeError(
            "Review is still IN_PROGRESS (unfinished). Finish the loop first, "
            "or pass --allow-in-progress to explicitly publish an interim summary."
        )

    repo_entry = resolve_publish_repo_entry(state, args.repo or "")
    repo_path = Path(repo_entry["path"]).resolve()
    recorded_branch = repo_entry["branch"]
    current_branch = git(repo_path, "rev-parse", "--abbrev-ref", "HEAD")
    if current_branch != recorded_branch and not args.target:
        raise RuntimeError(
            f"Current checkout branch '{current_branch}' differs from archived branch '{recorded_branch}'. "
            f"Switch back to '{recorded_branch}' or explicitly pass --target <pr-or-mr-number>."
        )

    remote_url = git(repo_path, "remote", "get-url", "origin")
    platform_info = parse_remote_platform(remote_url)

    if args.body_file:
        summary = Path(args.body_file).expanduser().read_text(encoding="utf-8").strip()
    else:
        summary = generate_summary_from_record(state, raw_md)

    hits = check_sanitized(summary)
    if hits:
        print(f"ERROR: Sanitization check failed! Disallowed tokens found: {', '.join(hits)}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"PLATFORM: {platform_info['platform']}")
        print(f"HOST: {platform_info['host']}")
        print(f"REPO: {platform_info['repo_path']}")
        print(f"BRANCH: {recorded_branch}")
        print(f"TARGET: {args.target or '(auto-detect unique open PR/MR for archived branch)'}")
        print("SANITIZATION: PASS")
        print("\n--- SUMMARY PREVIEW ---")
        print(summary)
        return 0

    if platform_info["platform"] == "github":
        pr_number = args.target
        if pr_number:
            # Verify explicit PR belongs to both the archived source repo and source branch before commenting.
            verify = run_cmd(
                ["gh", "pr", "view", str(pr_number), "--json", "number,headRefName,headRepository,headRepositoryOwner"],
                cwd=repo_path,
                check=True,
            )
            pr_meta = json.loads(verify.stdout or "{}")
            pr_head = pr_meta.get("headRefName", "")
            head_owner = (pr_meta.get("headRepositoryOwner") or {}).get("login", "")
            head_repo = (pr_meta.get("headRepository") or {}).get("name", "")
            pr_source_repo = f"{head_owner}/{head_repo}".strip("/").lower()
            expected_repo = platform_info["repo_path"].lower()
            if pr_head != recorded_branch:
                raise RuntimeError(
                    f"Explicit GitHub PR #{pr_number} head branch '{pr_head}' does not match "
                    f"archived branch '{recorded_branch}'. Refusing to publish."
                )
            if not pr_source_repo or pr_source_repo != expected_repo:
                raise RuntimeError(
                    f"Explicit GitHub PR #{pr_number} source repository '{pr_source_repo}' does not match "
                    f"archived repository '{expected_repo}'. Refusing to publish."
                )
        else:
            lookup = run_cmd(
                ["gh", "pr", "list", "--head", recorded_branch, "--state", "open", "--json", "number,url"],
                cwd=repo_path,
                check=True,
            )
            prs = json.loads(lookup.stdout or "[]")
            if not prs:
                raise RuntimeError(f"No open GitHub PR found for archived branch '{recorded_branch}'.")
            if len(prs) > 1:
                candidates = ", ".join(f"#{p['number']}" for p in prs)
                raise RuntimeError(
                    f"Multiple open GitHub PRs found for branch '{recorded_branch}' ({candidates}); "
                    f"pass --target <number> explicitly."
                )
            pr_number = str(prs[0]["number"])
        proc = run_cmd(
            ["gh", "pr", "comment", str(pr_number), "--body-file", "-"],
            cwd=repo_path,
            input_text=summary,
            check=True,
        )
        print(f"PUBLISHED: github PR #{pr_number}")
        print(proc.stdout.strip())
        return 0

    # GitLab via glab api
    gl_env = {"GITLAB_HOST": platform_info["host"]}
    encoded_repo = urllib.parse.quote(platform_info["repo_path"], safe="")
    mr_iid = args.target
    if mr_iid:
        # Verify explicit MR belongs to this project (source_project_id) and archived source branch before commenting.
        proj_resp = run_cmd(
            ["glab", "api", f"projects/{encoded_repo}"],
            cwd=repo_path,
            env=gl_env,
            check=True,
        )
        proj_id = json.loads(proj_resp.stdout or "{}").get("id")
        verify = run_cmd(
            ["glab", "api", f"projects/{encoded_repo}/merge_requests/{mr_iid}"],
            cwd=repo_path,
            env=gl_env,
            check=True,
        )
        mr_meta = json.loads(verify.stdout or "{}")
        mr_branch = mr_meta.get("source_branch", "")
        mr_source_pid = mr_meta.get("source_project_id")
        if mr_branch != recorded_branch:
            raise RuntimeError(
                f"Explicit GitLab MR !{mr_iid} source_branch '{mr_branch}' does not match "
                f"archived branch '{recorded_branch}'. Refusing to publish."
            )
        if proj_id is None or mr_source_pid != proj_id:
            raise RuntimeError(
                f"Explicit GitLab MR !{mr_iid} source_project_id '{mr_source_pid}' does not match "
                f"archived project id '{proj_id}'. Refusing to publish."
            )
    else:
        lookup = run_cmd(
            [
                "glab",
                "api",
                f"projects/{encoded_repo}/merge_requests?state=opened&source_branch={urllib.parse.quote(recorded_branch, safe='')}",
            ],
            cwd=repo_path,
            env=gl_env,
            check=True,
        )
        mrs = json.loads(lookup.stdout or "[]")
        if not mrs:
            raise RuntimeError(f"No open GitLab MR found for archived branch '{recorded_branch}' on {platform_info['host']}")
        if len(mrs) > 1:
            candidates = ", ".join(f"!{m['iid']}" for m in mrs)
            raise RuntimeError(
                f"Multiple open GitLab MRs found for branch '{recorded_branch}' ({candidates}); "
                f"pass --target <iid> explicitly."
            )
        mr_iid = str(mrs[0]["iid"])

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tf:
        json.dump({"body": summary}, tf, ensure_ascii=False)
        payload_path = Path(tf.name)
    try:
        proc = run_cmd(
            [
                "glab",
                "api",
                "-X",
                "POST",
                f"projects/{encoded_repo}/merge_requests/{mr_iid}/notes",
                "--input",
                str(payload_path),
                "-H",
                "Content-Type: application/json",
            ],
            cwd=repo_path,
            env=gl_env,
            check=True,
        )
        note = json.loads(proc.stdout or "{}")
        note_id = note.get("id")
        print(f"PUBLISHED: gitlab MR !{mr_iid} (note_id={note_id})")
        print(f"URL: {platform_info['host']}/{platform_info['repo_path']}/-/merge_requests/{mr_iid}#note_{note_id}")
        return 0
    finally:
        payload_path.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Local-first multi-round Codex review loop")
    sub = p.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Run Round 1 review")
    p_start.add_argument("--repo", action="append", help="Repository path (repeatable for cross-repo)")
    p_start.add_argument("--base", action="append", help="Base ref (or repo_name=ref / abs_path=ref)")
    p_start.add_argument("--context", default="", help="Runtime env / verification notes")
    p_start.add_argument("--log-dir", default="", help="Override local review archive root dir")
    p_start.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    p_start.add_argument("--keep-max", type=int, default=DEFAULT_KEEP_MAX)
    p_start.add_argument("--new", action="store_true", help="Allow starting a separate archive if an unfinished one exists")
    p_start.add_argument("--dry-run", action="store_true")
    p_start.set_defaults(func=cmd_start)

    p_reply = sub.add_parser("reply", help="Append developer triage reply")
    p_reply.add_argument("--record", required=True, help="Path to local review .md file")
    p_reply.add_argument("--body", default="", help="Reply text")
    p_reply.add_argument("--body-file", default="", help="Reply markdown file (or '-' for stdin)")
    p_reply.add_argument("--tests", default="", help="Verification commands and results")
    p_reply.set_defaults(func=cmd_reply)

    p_next = sub.add_parser("next", help="Run Round 2~3 incremental review")
    p_next.add_argument("--record", required=True, help="Path to local review .md file")
    p_next.add_argument("--context", default="", help="Additional verification notes")
    p_next.add_argument("--force", action="store_true", help="Allow extra round after max_rounds")
    p_next.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    p_next.add_argument("--keep-max", type=int, default=DEFAULT_KEEP_MAX)
    p_next.add_argument("--dry-run", action="store_true")
    p_next.set_defaults(func=cmd_next)

    p_pub = sub.add_parser("publish", help="Publish sanitized summary to GitHub PR or GitLab MR")
    p_pub.add_argument("--record", required=True, help="Path to local review .md file")
    p_pub.add_argument("--repo", default="", help="Repository path (required for multi-repo)")
    p_pub.add_argument("--target", default="", help="PR/MR number (optional; auto-detected by archived branch)")
    p_pub.add_argument("--body-file", default="", help="Custom summary markdown file")
    p_pub.add_argument("--allow-in-progress", action="store_true", help="Explicitly allow publishing an unfinished review")
    p_pub.add_argument("--dry-run", action="store_true")
    p_pub.set_defaults(func=cmd_publish)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
