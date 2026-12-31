import hashlib
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github/workflows/verify-release.yml").read_text()
CHECK = textwrap.dedent(re.search(r"name: Check assets and signature\n.*?run: \|\n(.*?)\n\n", WORKFLOW, re.S)[1])
PAST = "--faked-system-time=20200101T000000"


class CheckSignature(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.home = self.dir / "gnupg"
        self.home.mkdir(mode=0o700)
        self.addCleanup(subprocess.run, ["gpgconf", "--homedir", self.home, "--kill", "all"])
        (self.dir / "org").mkdir()
        (self.dir / "org/scripts").symlink_to(ROOT / "scripts")
        (self.dir / "release").mkdir()
        (self.dir / "release/file").write_bytes(b"built")
        (self.dir / "release/checksums.txt").write_text(hashlib.sha256(b"built").hexdigest() + "  file\n")

    def gpg(self, *args, **kwargs):
        command = ["gpg", "--homedir", self.home, "--batch", "--yes", "--passphrase", "", *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout

    def key(self, *when, expires="never"):
        self.gpg(*when, "--quick-gen-key", "release", "ed25519", "sign", expires)
        return re.search(r"^fpr:+(\w+):", self.gpg("--list-keys", "--with-colons"), re.M)[1]

    def sign(self, *when):
        self.gpg(*when, "--armor", "--detach-sign", self.dir / "release/checksums.txt")

    def check(self, fingerprint):
        self.gpg("--armor", "--output", self.dir / "org/pgp-key.asc", "--export")
        env = {**os.environ, "FPR": fingerprint, "TMPDIR": str(self.dir)}
        return subprocess.run(["bash", "-e", "-c", CHECK], cwd=self.dir, env=env, capture_output=True, text=True)

    def test_a_key_in_force_passes(self):
        fpr = self.key()
        self.sign()
        done = self.check(fpr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_an_expired_subkey_that_did_not_sign_passes(self):
        fpr = self.key(PAST)
        self.gpg(PAST, "--quick-add-key", fpr, "ed25519", "sign", "1d")
        self.gpg("--quick-add-key", fpr, "ed25519", "sign", "never")
        self.sign()
        done = self.check(fpr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_another_key_is_refused(self):
        self.key()
        self.sign()
        self.assertIn("is not a valid signature by", self.check("0" * 40).stdout)

    def test_an_expired_key_is_refused(self):
        fpr = self.key(PAST, expires="1d")
        self.sign(PAST)
        done = self.check(fpr)
        self.assertEqual(done.returncode, 1)
        self.assertIn("EXPKEYSIG", done.stdout)

    def test_a_revoked_key_is_refused(self):
        fpr = self.key()
        self.sign()
        revocation = (self.home / f"openpgp-revocs.d/{fpr}.rev").read_text()
        self.gpg("--import", input=revocation.replace(":-----BEGIN", "-----BEGIN"))
        done = self.check(fpr)
        self.assertEqual(done.returncode, 1)
        self.assertIn("REVKEYSIG", done.stdout)


class Sources(unittest.TestCase):
    def test_actions_are_pinned_by_commit(self):
        for action in re.findall(r"uses: (\S+)", WORKFLOW):
            self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_the_key_and_the_checker_come_from_the_workflow_s_own_commit(self):
        checkout = re.search(r"repository: smart-social-contracts/\.github\n +ref: (.*)\n +path: org\n", WORKFLOW)
        self.assertEqual(checkout[1], "${{ job.workflow_sha || 'unknown' }}")


if __name__ == "__main__":
    unittest.main()
