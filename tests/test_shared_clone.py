"""The local clone is shared: people edit on Overleaf, and agents work in the clone with Git."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import git

from overleaf_mcp.client import OverleafClient

PROJECT_ID = "a" * 24
IDENTITY = ("-c", "user.name=Someone", "-c", "user.email=someone@example.com")


def run_git(folder: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *IDENTITY, *args],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


class SharedCloneTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(
            patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        )
        self.overleaf = self.root / "remote" / PROJECT_ID
        self.overleaf.mkdir(parents=True)
        run_git(self.overleaf, "init", "--bare", "-b", "main")
        run_git(self.root, "clone", str(self.overleaf), "web")
        self.web = self.root / "web"
        run_git(self.web, "switch", "-C", "main")
        self.edit_on_the_web("main.tex", "first\n")
        self.client = self.new_session()

    def new_session(self) -> OverleafClient:
        return OverleafClient(
            repo_dir=self.root / "clones",
            token="",
            default_project_id=PROJECT_ID,
            remote_base=(self.root / "remote").as_uri(),
            sync_ttl=0,
        )

    def edit_on_the_web(self, name: str, text: str | None) -> None:
        if run_git(self.web, "ls-remote", "origin", "main"):
            run_git(self.web, "pull", "origin", "main")
        if text is None:
            run_git(self.web, "rm", name)
        else:
            (self.web / name).write_text(text)
            run_git(self.web, "add", name)
        run_git(self.web, "commit", "-m", f"web: {name}")
        run_git(self.web, "push", "origin", "main")

    def on_overleaf(self, name: str) -> str:
        return run_git(self.overleaf, "show", f"main:{name}")

    @property
    def clone(self) -> Path:
        return self.root / "clones" / PROJECT_ID


class TestSyncKeepsLocalWork(SharedCloneTest):
    def test_files_and_commits_that_are_not_on_overleaf_survive_a_sync(self):
        self.client.read_file("main.tex")
        (self.clone / "figure.pdf").write_bytes(b"new figure")
        (self.clone / "main.aux").write_text("build output")
        (self.clone / "notes.tex").write_text("committed, not pushed")
        run_git(self.clone, "add", "notes.tex")
        run_git(self.clone, "commit", "-m", "by hand")

        self.client.ensure_repo()

        self.assertEqual((self.clone / "figure.pdf").read_bytes(), b"new figure")
        self.assertEqual((self.clone / "main.aux").read_text(), "build output")
        self.assertEqual((self.clone / "notes.tex").read_text(), "committed, not pushed")

    def test_sync_stops_at_a_clash_and_changes_nothing(self):
        self.client.read_file("main.tex")
        (self.clone / "main.tex").write_text("edited by hand\n")
        self.edit_on_the_web("main.tex", "edited on the web\n")

        with self.assertRaisesRegex(RuntimeError, "clashes with Overleaf's version") as raised:
            self.client.read_file("main.tex")

        self.assertIn(str(self.clone), str(raised.exception))
        self.assertEqual((self.clone / "main.tex").read_text(), "edited by hand\n")

    def test_a_failed_fetch_leaves_the_clone_alone(self):
        self.client.read_file("main.tex")
        (self.clone / "figure.pdf").write_bytes(b"new figure")
        self.overleaf.rename(self.root / "offline")

        with self.assertRaises(RuntimeError):
            self.client.ensure_repo()

        self.assertEqual((self.clone / "figure.pdf").read_bytes(), b"new figure")
        self.assertEqual((self.clone / "main.tex").read_text(), "first\n")

    def test_clones_that_fetch_over_their_own_branch_are_put_right(self):
        self.client.read_file("main.tex")
        run_git(self.clone, "config", "--add", "remote.origin.fetch", "+refs/heads/*:refs/heads/*")
        self.edit_on_the_web("main.tex", "second\n")

        self.assertEqual(self.client.read_file("main.tex"), "second\n")
        self.assertEqual(
            run_git(self.clone, "config", "--get-all", "remote.origin.fetch"),
            "+refs/heads/*:refs/remotes/origin/*",
        )


class TestWritesKeepOthersEdits(SharedCloneTest):
    def test_write_file_refuses_what_changed_since_the_read(self):
        self.client.read_file("main.tex")
        self.edit_on_the_web("main.tex", "a co-author's edit\n")

        for _ in range(2):  # trying again without reading doesn't help
            with self.assertRaisesRegex(RuntimeError, "changed on Overleaf since you last read"):
                self.client.write_file("main.tex", "mine\n")
        self.assertEqual(self.on_overleaf("main.tex"), "a co-author's edit")

        self.client.read_file("main.tex")
        self.client.write_file("main.tex", "both\n")
        self.assertEqual(self.on_overleaf("main.tex"), "both")

    def test_write_file_refuses_an_existing_file_that_was_never_read(self):
        with self.assertRaisesRegex(RuntimeError, "you haven't read it"):
            self.client.write_file("main.tex", "mine\n")
        self.assertEqual(self.on_overleaf("main.tex"), "first")

    def test_write_file_creates_new_files_and_rewrites_its_own(self):
        self.client.write_file("sections/intro.tex", "one\n")
        self.client.write_file("sections/intro.tex", "two\n")
        self.assertEqual(self.on_overleaf("sections/intro.tex"), "two")

    def test_write_file_asks_once_before_it_brings_back_a_deleted_file(self):
        self.client.read_file("main.tex")
        self.edit_on_the_web("main.tex", None)

        with self.assertRaisesRegex(RuntimeError, "deleted or renamed"):
            self.client.write_file("main.tex", "again\n")
        self.client.write_file("main.tex", "again\n")
        self.assertEqual(self.on_overleaf("main.tex"), "again")

    def test_edit_file_keeps_an_edit_it_has_not_seen(self):
        self.edit_on_the_web("main.tex", "alpha\nbeta\n")
        self.client.read_file("main.tex")
        self.edit_on_the_web("main.tex", "alpha\nbeta\na co-author's line\n")

        self.client.edit_file("main.tex", "alpha", "ALPHA")
        self.assertEqual(self.on_overleaf("main.tex"), "ALPHA\nbeta\na co-author's line")

        # The co-author's line is still unseen, so a whole-file write has to wait for a read.
        with self.assertRaisesRegex(RuntimeError, "changed on Overleaf since you last read"):
            self.client.write_file("main.tex", "ALPHA\nbeta\n")

    def test_write_file_follows_edit_file_without_another_read(self):
        self.client.read_file("main.tex")
        self.client.edit_file("main.tex", "first", "second")
        self.client.write_file("main.tex", "third\n")
        self.assertEqual(self.on_overleaf("main.tex"), "third")

    def test_another_session_counts_as_someone_else(self):
        other = self.new_session()
        self.client.read_file("main.tex")
        other.read_file("main.tex")
        other.write_file("main.tex", "from the other session\n")
        with self.assertRaisesRegex(RuntimeError, "changed on Overleaf since you last read"):
            self.client.write_file("main.tex", "mine\n")


class TestWhatAWritePushes(SharedCloneTest):
    def test_only_its_own_file(self):
        self.client.read_file("main.tex")
        (self.clone / "figure.pdf").write_bytes(b"new figure")
        run_git(self.clone, "add", "figure.pdf")

        self.client.write_file("main.tex", "second\n")

        self.assertEqual(run_git(self.overleaf, "ls-tree", "--name-only", "main"), "main.tex")
        self.assertEqual(run_git(self.clone, "status", "--porcelain"), "A  figure.pdf")

    def test_a_file_that_gitignore_covers(self):
        self.edit_on_the_web(".gitignore", "*.bbl\n")
        self.assertIn("pushed to Overleaf", self.client.write_file("main.bbl", "references\n"))
        self.assertEqual(self.on_overleaf("main.bbl"), "references")

    def test_a_write_that_never_arrived_is_not_called_unchanged_later(self):
        self.client.read_file("main.tex")
        away = self.root / "offline"
        real_execute = git.cmd.Git.execute

        def go_offline_at_the_push(self_git, command, *args, **kwargs):
            if "push" in command:
                self.overleaf.rename(away)
            return real_execute(self_git, command, *args, **kwargs)

        with (
            patch.object(git.cmd.Git, "execute", new=go_offline_at_the_push),
            self.assertRaisesRegex(RuntimeError, "Push result unknown"),
        ):
            self.client.write_file("main.tex", "second\n")
        self.assertEqual((self.clone / "main.tex").read_text(), "first\n")

        away.rename(self.overleaf)
        self.assertIn("pushed to Overleaf", self.client.write_file("main.tex", "second\n"))
        self.assertEqual(self.on_overleaf("main.tex"), "second")

    def test_a_commit_left_behind_is_pushed_and_not_called_unchanged(self):
        self.client.read_file("main.tex")
        (self.clone / "main.tex").write_text("second\n")
        run_git(self.clone, "commit", "-am", "never pushed")

        self.assertIn("pushed to Overleaf", self.client.write_file("main.tex", "second\n"))
        self.assertEqual(self.on_overleaf("main.tex"), "second")

    def test_a_write_that_git_refuses_leaves_the_clone_as_it_was(self):
        self.client.read_file("main.tex")
        lock = self.clone / ".git" / "index.lock"
        real_sync = self.client._sync_unlocked

        def then_another_git_command_starts(project_id: str, force: bool) -> str:
            path = real_sync(project_id, force)
            lock.touch()
            return path

        with (
            patch.object(
                self.client, "_sync_unlocked", side_effect=then_another_git_command_starts
            ),
            self.assertRaisesRegex(RuntimeError, "index.lock"),
        ):
            self.client.write_file("main.tex", "second\n")
        lock.unlink()
        self.assertEqual(run_git(self.clone, "status", "--porcelain"), "")
        self.assertEqual(self.client.read_file("main.tex"), "first\n")


class TestScrub(SharedCloneTest):
    def test_hides_credentials_in_a_clones_old_remote_url(self):
        text = self.client.scrub("unable to access 'https://git:olp_old@git.overleaf.com/x/'")
        self.assertEqual(text, "unable to access 'https://***@git.overleaf.com/x/'")


del SharedCloneTest  # only its subclasses hold tests

if __name__ == "__main__":
    unittest.main()
