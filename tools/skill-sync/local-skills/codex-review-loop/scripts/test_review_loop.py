#!/usr/bin/env python3
"""Unit tests for review_loop.py core guardrails and edge cases."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import review_loop as rl  # noqa: E402


def init_git_repo(repo_dir: Path, filename: str = "app.txt", content: str = "v1\n") -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    (repo_dir / filename).write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", filename], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)
    return rl.git(repo_dir, "rev-parse", "HEAD")


class ReviewLoopTests(unittest.TestCase):
    # 1. Verdict strict parsing
    def test_extract_verdict_strict_last_line_only(self) -> None:
        self.assertEqual(rl.extract_verdict("Looks good.\n\nVERDICT: APPROVE\n"), "APPROVE")
        self.assertEqual(rl.extract_verdict("目前不满足 APPROVE 条件，需要修改。"), "CHANGES_REQUESTED")
        self.assertEqual(rl.extract_verdict("VERDICT: APPROVE\n后面还有废话"), "CHANGES_REQUESTED")
        self.assertEqual(
            rl.extract_verdict("VERDICT: CHANGES_REQUESTED\nVERDICT: APPROVE"),
            "CHANGES_REQUESTED",
        )
        self.assertEqual(rl.extract_verdict(""), "CHANGES_REQUESTED")

    # 2. Diff failure raises instead of silent empty diff
    def test_collect_diff_bundle_fails_on_missing_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r1"
            init_git_repo(repo)
            with self.assertRaises(RuntimeError):
                rl.collect_diff_bundle(repo, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef", "HEAD")

    # 3. Same-day same-branch start refuses overwriting unfinished archive & allocates unique name for approved
    def test_start_protects_unfinished_archive_and_unique_naming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "demo"
            init_git_repo(repo)
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/x"], check=True, capture_output=True)
            (repo / "app.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "commit", "-am", "change"], check=True, capture_output=True)

            log_dir = tmp_path / "logs"
            args = argparse.Namespace(
                repo=[str(repo)],
                base=["main"],
                context="",
                log_dir=str(log_dir),
                keep_days=30,
                keep_max=30,
                new=False,
                dry_run=False,
            )

            with mock.patch.object(
                rl, "run_codex_review", return_value=("Found bug\n\nVERDICT: CHANGES_REQUESTED", "sid-1", "")
            ):
                rl.cmd_start(args)

            # Second start without --new must fail and preserve original record
            with self.assertRaises(RuntimeError) as ctx:
                rl.cmd_start(args)
            self.assertIn("Unfinished review archive already exists", str(ctx.exception))

            # With --new, creates a distinct file without overwriting
            args.new = True
            with mock.patch.object(
                rl, "run_codex_review", return_value=("LGTM\n\nVERDICT: APPROVE", "sid-2", "")
            ), mock.patch.object(rl, "delete_codex_session", return_value=True):
                rl.cmd_start(args)

            files = sorted((log_dir / "demo").glob("*.md"))
            self.assertEqual(len(files), 2)

    # 4. Cross-repo duplicate directory names keep separate diffs & detect ambiguous --base
    def test_cross_repo_duplicate_basenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            r1 = tmp_path / "proj-a" / "server"
            r2 = tmp_path / "proj-b" / "server"
            init_git_repo(r1, "a.txt", "a1\n")
            init_git_repo(r2, "b.txt", "b1\n")
            subprocess.run(["git", "-C", str(r1), "checkout", "-b", "f1"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(r2), "checkout", "-b", "f1"], check=True, capture_output=True)
            (r1 / "a.txt").write_text("a2-unique\n", encoding="utf-8")
            (r2 / "b.txt").write_text("b2-unique\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(r1), "commit", "-am", "chg a"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(r2), "commit", "-am", "chg b"], check=True, capture_output=True)

            # Ambiguous name=base should raise
            with self.assertRaises(RuntimeError):
                rl.resolve_base_overrides([r1.resolve(), r2.resolve()], ["server=main"])

            # Path=base works cleanly
            bmap, _ = rl.resolve_base_overrides([r1.resolve(), r2.resolve()], [f"{r1.resolve()}=main"])
            self.assertEqual(bmap[str(r1.resolve())], "main")

            # Prompt contains both distinct diffs
            bundles = {
                str(r1.resolve()): rl.collect_diff_bundle(r1, "main", "HEAD"),
                str(r2.resolve()): rl.collect_diff_bundle(r2, "main", "HEAD"),
            }
            repos_info = [
                {"name": "server", "path": str(r1.resolve()), "branch": "f1", "base": "main", "head": rl.git(r1, "rev-parse", "HEAD")},
                {"name": "server", "path": str(r2.resolve()), "branch": "f1", "base": "main", "head": rl.git(r2, "rev-parse", "HEAD")},
            ]
            prompt = rl.build_round1_prompt(repos_info, bundles, "")
            self.assertIn("a2-unique", prompt)
            self.assertIn("b2-unique", prompt)

    # 5. Sanitization covers all disallowed tokens + Chinese adjacency + avoids false positives
    def test_sanitization_rules(self) -> None:
        bad_samples = [
            "由Codex审查通过",
            "使用astra完成复核",
            "模型为GPT-6.3-astra",
            "采用medium思考强度",
            "由Agent自动回复",
            "使用Antigravity生成",
            "遵循zd-mode规范",
            "保留session_id方便复审",
            "SESSION ID: 1234",
        ]
        for sample in bad_samples:
            hits = rl.check_sanitized(sample)
            self.assertTrue(len(hits) > 0, f"Expected sanitization hit for: {sample}")

        clean_sample = "### [Code Review 汇总]\n- 用户管理模块 user management 已修复边界问题并验证通过。"
        self.assertEqual(rl.check_sanitized(clean_sample), [])

    # 6 & 7. Publish binds repo/branch, blocks IN_PROGRESS, and never contradicts verdict
    def test_publish_binding_and_summary_truthfulness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "myrepo"
            other_repo = tmp_path / "other"
            init_git_repo(repo)
            init_git_repo(other_repo)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:org/myrepo.git"], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/work"], check=True, capture_output=True)
            head = rl.git(repo, "rev-parse", "HEAD")

            rec = tmp_path / "rec.md"
            state = {
                "status": "IN_PROGRESS",
                "round": 1,
                "max_rounds": 3,
                "session_id": "sid-1",
                "repos": [{"name": "myrepo", "path": str(repo.resolve()), "branch": "feat/work", "base": "main", "head": head}],
            }
            body = "# Record\n\n### [Code Review · Round 1/3]\n\n1. [P1] Real bug\n\nVERDICT: CHANGES_REQUESTED\n"
            rl.save_record(rec, state, body)

            # Summary for IN_PROGRESS without replies must NOT claim no P0/P1 blockers
            summary = rl.generate_summary_from_record(state, rec.read_text(encoding="utf-8"))
            self.assertNotIn("未发现 P0/P1 阻断项", summary)
            self.assertIn("尚未通过", summary)

            # Publish blocks IN_PROGRESS by default
            pub_args = argparse.Namespace(
                record=str(rec), repo="", target="", body_file="", allow_in_progress=False, dry_run=True
            )
            with self.assertRaises(RuntimeError):
                rl.cmd_publish(pub_args)

            # Mark APPROVE, test wrong repo rejection
            state["status"] = "APPROVE"
            rl.save_record(rec, state, rec.read_text(encoding="utf-8"))
            pub_args.repo = str(other_repo)
            with self.assertRaises(RuntimeError):
                rl.cmd_publish(pub_args)

            # Switch branch -> auto-publish without --target must be rejected
            subprocess.run(["git", "-C", str(repo), "checkout", "main"], check=True, capture_output=True)
            pub_args.repo = str(repo)
            with self.assertRaises(RuntimeError):
                rl.cmd_publish(pub_args)

    # Retention policy protects PENDING_DECISION while pruning old APPROVE
    def test_prune_protects_pending_decision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            old_ts = time.time() - 40 * 86400
            p_approved = pdir / "2026-01-01_a.md"
            p_pending = pdir / "2026-01-01_p.md"
            rl.save_record(p_approved, {"status": "APPROVE", "repos": []}, "# a\n")
            rl.save_record(p_pending, {"status": "PENDING_DECISION", "repos": []}, "# p\n")
            os.utime(p_approved, (old_ts, old_ts))
            os.utime(p_pending, (old_ts, old_ts))

            deleted = rl.prune_old_records(pdir, keep_days=30, keep_max=30)
            self.assertEqual([p.name for p in deleted], ["2026-01-01_a.md"])
            self.assertFalse(p_approved.exists())
            self.assertTrue(p_pending.exists())

    # Round 2 regression tests: explicit target branch mismatch & concurrent start reservation/session order
    def test_explicit_target_branch_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "myrepo"
            init_git_repo(repo)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:org/myrepo.git"], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/branch-a"], check=True, capture_output=True)
            head = rl.git(repo, "rev-parse", "HEAD")

            rec = tmp_path / "rec.md"
            state = {
                "status": "APPROVE",
                "round": 1,
                "max_rounds": 3,
                "session_id": None,
                "repos": [{"name": "myrepo", "path": str(repo.resolve()), "branch": "feat/branch-a", "base": "main", "head": head}],
            }
            rl.save_record(rec, state, "# Record\n\n### [Code Review · Round 1/3]\n\nLGTM\n\nVERDICT: APPROVE\n")

            pub_args = argparse.Namespace(
                record=str(rec), repo="", target="99", body_file="", allow_in_progress=False, dry_run=False
            )
            orig_run_cmd = rl.run_cmd
            gh_calls: list[list[str]] = []

            def side_effect(cmd: list[str], *a, **kw):
                if cmd and cmd[0] == "gh":
                    gh_calls.append(cmd)
                    return subprocess.CompletedProcess(
                        args=cmd, returncode=0, stdout='{"number": 99, "headRefName": "feat/branch-b"}', stderr=""
                    )
                return orig_run_cmd(cmd, *a, **kw)

            with mock.patch.object(rl, "run_cmd", side_effect=side_effect):
                with self.assertRaises(RuntimeError) as ctx:
                    rl.cmd_publish(pub_args)
                self.assertIn("does not match archived branch", str(ctx.exception))
                # Must only call `gh pr view`, never `gh pr comment`
                self.assertEqual(len(gh_calls), 1)
                self.assertEqual(gh_calls[0][:3], ["gh", "pr", "view"])

    def test_concurrent_reservation_and_delete_after_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdir = tmp_path / "proj"
            p1 = rl.allocate_and_reserve_record_path(pdir, "2026-12-26_feat")
            p2 = rl.allocate_and_reserve_record_path(pdir, "2026-12-26_feat")
            self.assertNotEqual(p1, p2)
            self.assertTrue(p1.exists() and p2.exists())

            # If save_record fails on APPROVE, delete_codex_session must NOT be called
            repo = tmp_path / "demo"
            init_git_repo(repo)
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/c"], check=True, capture_output=True)
            (repo / "app.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "commit", "-am", "chg"], check=True, capture_output=True)
            args = argparse.Namespace(
                repo=[str(repo)],
                base=["main"],
                context="",
                log_dir=str(tmp_path / "logs"),
                keep_days=30,
                keep_max=30,
                new=False,
                dry_run=False,
            )
            with mock.patch.object(
                rl, "run_codex_review", return_value=("LGTM\n\nVERDICT: APPROVE", "sid-keep", "")
            ), mock.patch.object(
                rl, "save_record", side_effect=OSError("disk full")
            ), mock.patch.object(rl, "delete_codex_session") as mock_del:
                with self.assertRaises(OSError):
                    rl.cmd_start(args)
                mock_del.assert_not_called()

    # Round 3 regression tests: cross-fork same-branch rejection & atomic replace preserves original archive
    def test_explicit_target_cross_fork_same_branch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "myrepo"
            init_git_repo(repo)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:org/myrepo.git"], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-b", "feat/same-branch"], check=True, capture_output=True)
            head = rl.git(repo, "rev-parse", "HEAD")

            rec = tmp_path / "rec.md"
            state = {
                "status": "APPROVE",
                "round": 1,
                "max_rounds": 3,
                "session_id": None,
                "repos": [{"name": "myrepo", "path": str(repo.resolve()), "branch": "feat/same-branch", "base": "main", "head": head}],
            }
            rl.save_record(rec, state, "# Record\n\n### [Code Review · Round 1/3]\n\nLGTM\n\nVERDICT: APPROVE\n")

            pub_args = argparse.Namespace(
                record=str(rec), repo="", target="101", body_file="", allow_in_progress=False, dry_run=False
            )
            orig_run_cmd = rl.run_cmd
            gh_calls: list[list[str]] = []

            def side_effect(cmd: list[str], *a, **kw):
                if cmd and cmd[0] == "gh":
                    gh_calls.append(cmd)
                    return subprocess.CompletedProcess(
                        args=cmd,
                        returncode=0,
                        stdout='{"number": 101, "headRefName": "feat/same-branch", "headRepository": {"name": "myrepo"}, "headRepositoryOwner": {"login": "other-fork"}}',
                        stderr="",
                    )
                return orig_run_cmd(cmd, *a, **kw)

            with mock.patch.object(rl, "run_cmd", side_effect=side_effect):
                with self.assertRaises(RuntimeError) as ctx:
                    rl.cmd_publish(pub_args)
                self.assertIn("source repository", str(ctx.exception))
                self.assertEqual(len(gh_calls), 1)
                self.assertEqual(gh_calls[0][:3], ["gh", "pr", "view"])

    def test_atomic_save_record_preserves_original_on_second_write_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp) / "archive.md"
            rl.save_record(rec, {"status": "APPROVE", "session_id": "sid-1", "repos": []}, "# Original Content\n")
            before = rec.read_text(encoding="utf-8")

            with mock.patch.object(rl.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    rl.save_record(rec, {"status": "APPROVE", "session_id": None, "repos": []}, "# New Content\n")

            # Original file must stay completely intact and temp file cleaned up
            self.assertEqual(rec.read_text(encoding="utf-8"), before)
            leftovers = [p for p in Path(tmp).iterdir() if p.suffix == ".tmp"]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
