"""Exercise the verified group builder on local Git objects."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import group_commits


class GroupCommitsTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        previous = Path.cwd()
        os.chdir(scratch.name)
        self.addCleanup(os.chdir, previous)
        self.base = Path("base")
        self.req = Path("req")
        self.req.mkdir()
        self.git("init", "-q", "-b", "main", "base", inside=False)
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.test")
        (self.base / "proofs").mkdir()
        (self.base / "tools").mkdir()
        shutil.copy(ROOT / "tools/prooflen.py", self.base / "tools")
        self.write("proofs/existing.lean", "long " * 80)
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.main = self.git("rev-parse", "HEAD")
        self.heads = []
        self.paths = ["proofs/new.lean", "proofs/existing.lean", "proofs/O'Neil.lean", "proofs/last.lean"]
        for i, path in enumerate(self.paths):
            self.git("checkout", "-q", "--detach", self.main)
            self.write(path, f"accepted file {i}\n")
            self.git("add", path)
            self.git("commit", "-qm", f"submission {i}")
            head = self.git("rev-parse", "HEAD")
            self.heads.append(head)
            mode = "replace" if i == 1 else "new"
            title = base64.b64encode(f"Contributor's title #{i}\nsecond line".encode()).decode()
            (self.req / str(i)).write_text(f"{i}\t{head}\t{path}\t{mode}\t1\t{title}\t-\n")

    def git(self, *args, inside=True):
        cmd = ["git", "-C", "base"] if inside else ["git"]
        return subprocess.check_output(cmd + list(args)).decode().strip()

    def write(self, path, content):
        (self.base / path).write_text(content)

    def build(self, main=None):
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools/group_commits.py"),
                               main or self.main, str(self.req), "0", "1", "2", "3"],
                              capture_output=True, text=True)

    def test_filtered_group_push_and_ordinary_fallback(self):
        root = Path.cwd()
        writer = root / "base_1"
        self.base.rename(writer)
        self.base.symlink_to(writer, target_is_directory=True)
        policy = self.base / ".github"
        policy.mkdir()
        (policy / "merger-group-build").write_text("use 1 4102444800\n")
        shutil.copy(ROOT / "tools/group_commits.py", self.base / "tools")
        remote = root / "server.git"
        self.git("init", "-q", "--bare", str(remote), inside=False)
        def server(*args):
            return self.git("-C", str(remote), *args, inside=False)
        server("config", "uploadpack.allowFilter", "true")
        server("config", "uploadpack.allowAnySHA1InWant", "true")
        self.git("remote", "add", "origin", remote.as_uri())
        refs = [head + ":refs/pull/" + str(i) + "/head" for i, head in enumerate(self.heads, 1)]
        self.git("push", "-q", "origin", "main", *refs)
        config = (writer / ".git/config").read_bytes()
        # Run the production leader and its result publication, with only the
        # remote and the spool redirected to this private fixture.
        functions = (ROOT / "tools/git_merge.sh").read_text().split("try_group_build() {", 1)[1]
        functions = "try_group_build() {" + functions.split("\nfor ROUND in ", 1)[0]
        work = root / "work_1"
        work.mkdir()
        (work / "base").symlink_to(writer, target_is_directory=True)
        spool = root / "spool"
        spool.mkdir()
        self.req.rename(spool / "req")
        self.req = spool / "req"
        (spool / "res").mkdir()
        templates = [(self.req / str(i)).read_text().strip().split("\t") for i in range(4)]
        script = functions + '''
# The filtered path requires 4 GiB of headroom in production. This fixture
# generates only a handful of tiny commits, including on low-capacity CI disks.
df() { printf 'heading\\nvolume 1 2 8192 4 /\\n'; }
G="git -C base"; MAXCHAIN=60; RACE="non-fast-forward"; MYREPO=$(git -C base rev-parse --absolute-git-dir)
ID=(-c user.name=fixture -c user.email=fixture@example.test)
lead
'''
        cases = [
            (4, "use", "filtered"),
            (4, "use-slot-objects", "slots"),
            (4, "missing-slot", "group"),
            (4, "other-slot", "filtered"),
            (4, "invalid-slot-limit", "group"),
            (3, "use-slot-objects", "index"),
            (4, "disabled", "group"),
            (4, "incomplete-pack", "group pack-retry"),
            (4, "missing-source", "group"),
            (3, "use", "index"),
            (3, "use-triples", "filtered"),
            (2, "use-triples", "index"),
            (3, "expired", "index"),
            (3, "missing-source", "index"),
        ]
        for count, case, builder in cases:
            with self.subTest(count=count, case=case):
                server("update-ref", "refs/heads/main", self.main)
                switch = policy / "merger-filtered-groups"
                mode = "use-triples" if case in ("missing-source", "expired") else case
                if case == "missing-slot":
                    mode = "use-slot-objects"
                expiry = 1000000000 if case == "expired" else 4102444800
                if mode == "use-slot-objects":
                    switch.write_text(f"{mode} 1 {expiry} 1\n")
                elif case == "other-slot":
                    switch.write_text(f"use-slot-objects 2 {expiry} 1\n")
                elif case == "invalid-slot-limit":
                    switch.write_text(f"use-slot-objects 1 {expiry} 2\n")
                else:
                    switch.write_text(f"{mode} 1 {expiry}\n")
                if case == "other-slot":
                    (policy / "merger-group-build").write_text("use 2 4102444800\n")
                    target = root / "work_2"
                    work.rename(target)
                else:
                    target = work
                if case == "incomplete-pack":
                    switch.write_text("use 1 4102444800\n")
                    hook = remote / "hooks/pre-receive"
                    hook.write_text("#!/bin/sh\nrm -f hooks/pre-receive\n"
                                    "echo 'missing object from promisor remote; unpack failed' >&2\nexit 1\n")
                    hook.chmod(0o755)
                if case == "disabled":
                    switch.unlink()
                for i, fields in enumerate(templates[:count]):
                    fields = fields.copy()
                    fields[0] = str(i + 1)
                    fields[4] = str(os.getpid())
                    fields[6] = str(writer / ".git") if case not in ("missing-source", "missing-slot") else "-"
                    (self.req / str(i)).write_text("\t".join(fields) + "\n")
                run = subprocess.run(["bash", "-u", "-c", script], cwd=target, text=True,
                                     env=dict(os.environ, GITHUB_WORKSPACE=str(root), Q=str(spool)), capture_output=True)
                if case == "other-slot":
                    target.rename(work)
                    (policy / "merger-group-build").write_text("use 1 4102444800\n")
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn("builder=" + builder, run.stderr)
                parent = self.main
                for i, (path, head) in enumerate(zip(self.paths[:count], self.heads[:count], strict=True)):
                    receipt = spool / "res" / str(i)
                    result, commit = receipt.read_text().strip().split("\t")
                    self.assertEqual(result, "OK")
                    self.assertEqual(server("show", "-s", "--format=%P", commit), parent + " " + head)
                    self.assertEqual(server("diff", "--name-only", parent, commit), path)
                    self.assertEqual(server("rev-parse", commit + ":" + path), self.git("rev-parse", head + ":" + path))
                    parent = commit
                    receipt.unlink()
                self.assertEqual(server("rev-parse", "refs/heads/main"), parent)
                self.assertEqual((writer / ".git/config").read_bytes(), config)

    def test_chain_and_independent_diff(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        commits = [row.split("\t")[2] for row in result.stdout.splitlines()]
        self.assertEqual(len(commits), len(self.paths))
        before = self.main
        requests = []
        for i, (commit, head, path) in enumerate(zip(commits, self.heads, self.paths, strict=True)):
            self.assertEqual(self.git("show", "-s", "--format=%P", commit), before + " " + head)
            self.assertEqual(self.git("diff", "--name-only", before, commit), path)
            blob = self.git("rev-parse", head + ":" + path)
            self.assertEqual(self.git("rev-parse", commit + ":" + path), blob)
            self.assertEqual(self.git("show", "-s", "--format=%B", commit), f"Contributor's title #{i}\nsecond line")
            mode = b"replace" if i == 1 else b"new"
            requests.append((head.encode(), path.encode(), mode, b"", blob.encode()))
            before = commit
        self.assertEqual(self.git("for-each-ref", "refs/oma"), "")

        # Returning a chain with the wrong checked blob must send the entire group back.
        h, p, mode, msg, _ = requests[-1]
        requests[-1] = h, p, mode, msg, requests[0][-1]
        self.assertFalse(group_commits.verify([c.encode() for c in commits], requests, self.main.encode(), Path.cwd()))

    def test_moved_tip_and_unchanged_shortest_rule(self):
        result = self.build(self.heads[0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "0\tRULE\talready on main")
        self.assertEqual([r.split("\t")[1] for r in result.stdout.splitlines()[1:]], ["OK"] * 3)
        trailing_duplicate = self.build(self.heads[-1])
        self.assertEqual(trailing_duplicate.returncode, 0, trailing_duplicate.stderr)
        self.assertEqual(trailing_duplicate.stdout.splitlines()[-1], "3\tRULE\talready on main")
        unchanged = self.build(self.heads[1])
        self.assertNotEqual(unchanged.returncode, 0)
        self.assertEqual(unchanged.stdout, "")

    def test_conflicting_paths_or_heads(self):
        request = self.req / "3"
        orig = request.read_text()
        for invalid in (orig.replace(self.paths[3], self.paths[0]),
                        orig.replace(self.heads[3], self.heads[2])):
            request.write_text(invalid)
            result = self.build()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
