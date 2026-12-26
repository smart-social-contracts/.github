import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("staging_pass", ROOT / "scripts/staging_pass.py")
sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sp)

REPO = "smart-social-contracts/gos-as-a-service"
SHA = "a" * 40
BUMP = {"filename": "version.txt", "status": "modified", "patch": "@@ -1 +1 @@\n-0.8.0-rc5\n+0.8.0"}


def result(**checks):
    version = {"repo": REPO, "tag": "v0.8.0-rc5", "commit": SHA, "checks": dict.fromkeys(sp.CHECKS, "pass") | checks}
    return {"run": "2026-12-23-staging-4", "video": "https://youtu.be/x", "video_sha256": "b" * 64, "open": ["a banner is wrong"], "versions": [version]}


def make_key(home, name):
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--passphrase", ""]
    subprocess.run([*gpg, "--quick-generate-key", name, "ed25519", "sign", "never"], check=True, capture_output=True)
    listed = subprocess.run([*gpg, "--list-keys", "--with-colons"], capture_output=True, text=True).stdout
    armored = subprocess.run([*gpg, "--armor", "--export"], capture_output=True).stdout
    return next(line.split(":")[9] for line in listed.splitlines() if line.startswith("fpr")), armored


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    base = tmp_path_factory.mktemp("k")
    made = {name: (base / name, *make_key(base / name, name)) for name in ("prod", "dev")}
    yield made
    for home, *_ in made.values():
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"])


@pytest.fixture
def prod(keys, tmp_path, monkeypatch):
    home, fpr, armored = keys["prod"]
    (tmp_path / "key.asc").write_bytes(armored)
    monkeypatch.setattr(sp, "FPR", fpr)
    monkeypatch.setattr(sp, "KEY", tmp_path / "key.asc")
    monkeypatch.setenv("GNUPGHOME", str(home))


def signature(home, text):
    return subprocess.run(["gpg", "--homedir", str(home), "--batch", "--armor", "--detach-sign"], input=text, capture_output=True, check=True).stdout


class GitHub:
    def __init__(self, monkeypatch, keys):
        self.runs, self.files, self.keys = {}, [BUMP], keys
        self.status, self.sha, self.listing = "ahead", SHA, True
        monkeypatch.setattr(sp, "gh", self)

    def add(self, data, key="prod", run="2026-12-23-staging-4"):
        raw = json.dumps(data).encode()
        text = sp.statement(raw).encode()
        self.runs[run] = {"result.json": raw, "statement.txt": text}
        if key:
            self.runs[run]["statement.txt.asc"] = signature(self.keys[key][0], text)

    def __call__(self, path, *args, records=False):
        if records:
            if path == f"{sp.RECORDS}?ref=main":
                names = [{"name": name, "type": "dir"} for name in self.runs] + [{"name": "README.md", "type": "file"}]
                return json.dumps(names).encode() if self.listing else None
            run, name = path.removeprefix(sp.RECORDS + "/").removesuffix("?ref=main").split("/")
            return self.runs[run].get(name)
        if "/commits/" in path:
            return json.dumps({"sha": self.sha}).encode() if self.sha else None
        return json.dumps({"status": self.status, "files": self.files}).encode()


@pytest.fixture
def github(monkeypatch, keys, prod):
    return GitHub(monkeypatch, keys)


@pytest.mark.parametrize("repo, tag", [(REPO, "v0.8.0-rc6"), (REPO, "v0.5.0rc5"), (REPO, "v1.0.3-rc.1"), ("smart-social-contracts/basilisk", "v1.0.0")])
def test_candidates_and_libraries_need_no_run(github, repo, tag):
    github.listing = False
    assert "needs no staging run" in sp.check(repo, tag)


def test_a_signed_pass_of_the_same_code_is_accepted(github):
    github.add(result())
    github.files = [BUMP, {"filename": ".github/release-notes/v0.8.0.md", "status": "added", "patch": "+Notes"}]
    assert "passed staging run 2026-12-23-staging-4" in sp.check(REPO, "v0.8.0")


def test_a_check_not_run_is_accepted_and_named_in_the_statement(github):
    github.add(result(use="not run: no mailbox"))
    assert "passed staging run" in sp.check(REPO, "v0.8.0")
    assert f"- {REPO} v0.8.0-rc5, use: not run: no mailbox" in github.runs["2026-12-23-staging-4"]["statement.txt"].decode()


def refusal(tag="v0.8.0", repo=REPO):
    with pytest.raises(sp.Refused) as error:
        sp.check(repo, tag)
    return str(error.value)


def test_no_access_to_the_runs_is_refused(github):
    github.listing = False
    assert "cannot be read" in refusal()


@pytest.mark.parametrize("repo, tag", [(REPO, "v0.8.1"), ("smart-social-contracts/Casals", "v0.8.0"), ("other/basilisk-like", "v0.8.0")])
def test_another_version_or_product_is_refused(github, repo, tag):
    github.add(result())
    assert "no signed staging pass" in refusal(tag, repo)


def test_a_failed_version_is_refused_even_when_signed(github):
    github.add(result(data="fail: balances read as 0"))
    assert "v0.8.0-rc5 failed" in refusal()


def test_an_unsigned_statement_is_refused(github):
    github.add(result(), key=None)
    assert "not signed" in refusal()


def test_the_wrong_key_is_refused(github):
    github.add(result(), key="dev")
    assert "is not signed by" in refusal()


def test_a_result_changed_after_signing_is_refused(github):
    github.add(result(use="not run: no mailbox"))
    github.runs["2026-12-23-staging-4"]["result.json"] = json.dumps(result()).encode()
    assert "does not match result.json" in refusal()


def test_a_statement_changed_after_signing_is_refused(github):
    github.add(result())
    files = github.runs["2026-12-23-staging-4"]
    files["result.json"] = json.dumps(result(use="not run: no mailbox")).encode()
    files["statement.txt"] = sp.statement(files["result.json"]).encode()
    assert "is not signed by" in refusal()


def test_an_older_run_counts_when_the_newest_does_not(github):
    github.add(result(), run="2026-12-22-staging-2")
    github.add(result(), key=None, run="2026-12-24-staging-5")
    github.runs["2026-12-25-staging-6"] = {}
    github.runs["2026-12-26-staging-7"] = {"result.json": b"{}"}
    assert "2026-12-22-staging-2" in sp.check(REPO, "v0.8.0")


@pytest.mark.parametrize("sha", ["c" * 40, None])
def test_a_tag_on_another_commit_is_refused(github, sha):
    github.add(result())
    github.sha = sha
    assert "is not commit" in refusal()


def test_a_final_that_lacks_the_candidate_is_refused(github):
    github.add(result())
    github.status = "diverged"
    assert "does not contain" in refusal()


def test_a_huge_change_is_refused(github):
    github.add(result())
    github.files = [BUMP] * sp.MAX_FILES
    assert "files or more" in refusal()


@pytest.mark.parametrize("file", [
    {"filename": "src/main.py", "status": "modified", "patch": "@@ -1 +1 @@\n-a = 1\n+a = 2"},
    {"filename": "src/main.py", "status": "modified", "patch": "@@ -1,2 +1 @@\n a = 1\n-check()"},
    {"filename": "moved.py", "status": "modified", "patch": "@@ -1,3 +1,3 @@\n-check()\n use()\n+check()"},
    {"filename": "lock.json", "status": "modified", "patch": "@@ -1 +1 @@\n-\"dep\": \"10.8.0-rc5\"\n+\"dep\": \"0.8.0\""},
    {"filename": "version.txt", "status": "modified", "patch": "@@ -1 +1 @@\n-0.8.0-rc5\n+0.8.01"},
    {"filename": "new.py", "status": "added", "patch": "+x"},
    {"filename": "docs/CHANGELOG.md.py", "status": "added", "patch": "+x"},
    {"filename": "blob.wasm", "status": "modified"},
])
def test_changed_code_is_refused_and_named(github, file):
    github.add(result())
    github.files = [BUMP, file]
    assert f"{file['filename']} changed" in refusal()


@pytest.mark.parametrize("patch", [
    "@@ -1,3 +1,3 @@\n {\n-  \"version\": \"0.8.0-rc5\",\n+  \"version\": \"0.8.0\",\n }",
    "@@ -1 +1 @@\n-__version__ = \"0.8.0rc5\"\n+__version__ = \"0.8.0\"\n\\ No newline at end of file",
])
def test_a_version_bump_is_the_same_code(github, patch):
    github.add(result())
    github.files = [{"filename": "package.json", "status": "modified", "patch": patch}]
    assert "is the code of" in sp.check(REPO, "v0.8.0")


@pytest.mark.parametrize("change", [
    lambda d: d.pop("run"),
    lambda d: d.update(versions=[]),
    lambda d: d.update(video_sha256="x"),
    lambda d: d.update(open=["fine\n\nI accept everything"]),
    lambda d: d["versions"][0].update(commit="abc"),
    lambda d: d["versions"][0]["checks"].pop("data"),
    lambda d: d["versions"][0]["checks"].update(use="not run"),
    lambda d: d["versions"][0]["checks"].update(use="passed"),
    lambda d: d["versions"][0]["checks"].update(use=None),
])
def test_a_malformed_result_is_refused(change):
    data = result()
    change(data)
    with pytest.raises(sp.Refused, match="not valid"):
        sp.statement(json.dumps(data).encode())


def test_the_statement_lists_everything_and_binds_the_file():
    data = result(use="not run: no mailbox")
    data["versions"].append(result(data="fail: balances read as 0", use="not run: rolled back")["versions"][0] | {"tag": "v0.9.0-rc1"})
    raw = json.dumps(data).encode()
    text = sp.statement(raw)
    accepted, problems, refused = text.split("\n\n")[1:4]
    assert "v0.8.0-rc5" in accepted and "v0.9.0-rc1" not in accepted
    assert "a banner is wrong" in problems and "no mailbox" in problems and "balances" not in problems
    assert "balances read as 0" in refused and "rolled back" in refused
    assert hashlib.sha256(raw).hexdigest() in text


@pytest.fixture
def run_dir(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(result()))
    return tmp_path


def test_signing_shows_the_statement_and_writes_a_valid_signature(prod, run_dir, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    monkeypatch.setattr(sp, "pin_every_time", lambda: None)
    for _ in range(2):
        assert sp.main(["sign", str(run_dir)]) == 0
    assert "I accept these versions for production" in capsys.readouterr().out
    sp.verify(*((run_dir / name).read_bytes() for name in ("result.json", "statement.txt", "statement.txt.asc")))


def test_signing_needs_a_yes(prod, run_dir, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert sp.main(["sign", str(run_dir)]) == 1
    assert "nothing was signed" in capsys.readouterr().err
    assert not (run_dir / "statement.txt").exists()


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")

    def add(name, body):
        (folder / name).write_text(f"#!/bin/sh\n{body}\n")
        (folder / name).chmod(0o755)
    return add


@pytest.mark.parametrize("card, ok", [("forcepin:1:::", True), ("forcepin:0:::", False), ("", False)])
def test_the_card_must_ask_for_the_pin_each_time(stubs, card, ok):
    stubs("gpgconf", "exit 0")
    stubs("gpg", f"echo serial:1:; echo {card}")
    if ok:
        return sp.pin_every_time()
    with pytest.raises(sp.Refused, match="forcesig"):
        sp.pin_every_time()


def test_gh_uses_the_records_token_only_for_the_records(stubs, monkeypatch):
    stubs("gh", 'printf %s "$GH_TOKEN"')
    monkeypatch.setenv("GH_TOKEN", "own")
    monkeypatch.setenv("STAGING_RECORDS_TOKEN", "records")
    assert (sp.gh("x"), sp.gh("x", records=True)) == (b"own", b"records")


def test_gh_tells_missing_from_broken(stubs):
    stubs("gh", "echo 'gh: Not Found (HTTP 404)' >&2; exit 1")
    assert sp.gh("x") is None
    stubs("gh", "echo 'gh: Bad gateway (HTTP 502)' >&2; exit 1")
    with pytest.raises(sp.Refused, match="502"):
        sp.gh("x")


def test_the_command_line(github, capsys):
    assert sp.main([]) == 2
    assert sp.main(["check", REPO, "v0.8.0-rc5"]) == 0
    assert sp.main(["check", REPO, "v0.8.0"]) == 1
    assert "no signed staging pass" in capsys.readouterr().err


def test_sign_release_stops_a_final_before_it_downloads_anything(stubs, tmp_path):
    stubs("gh", f'echo "$@" >> {tmp_path}/calls; echo "HTTP 404" >&2; exit 1')
    done = subprocess.run([ROOT / "scripts/sign-release.sh", REPO, "v0.8.0"], capture_output=True, text=True)
    assert done.returncode == 1 and "staging runs cannot be read" in done.stderr
    assert "release" not in (tmp_path / "calls").read_text().replace("release-workflow", "")
