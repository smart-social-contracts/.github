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
RUN = "2026-12-23-staging-4"
FINAL = {"version.txt": b"0.8.0\n"}


def result(sha="a" * 40, **checks):
    version = {"repo": REPO, "tag": "v0.8.0-rc5", "commit": sha, "checks": dict.fromkeys(sp.CHECKS, "pass") | checks}
    return {"run": RUN, "video": "https://youtu.be/x", "video_sha256": "b" * 64, "open": ["a banner is wrong"], "versions": [version]}


def make_key(home, name):
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--passphrase", ""]
    subprocess.run([*gpg, "--quick-generate-key", name, "ed25519", "sign", "never"], check=True, capture_output=True)
    listed = subprocess.run([*gpg, "--list-keys", "--with-colons"], capture_output=True, text=True).stdout
    fpr = next(line.split(":")[9] for line in listed.splitlines() if line.startswith("fpr"))
    subprocess.run([*gpg, "--quick-add-key", fpr, "ed25519", "sign", "never"], check=True, capture_output=True)
    return fpr, subprocess.run([*gpg, "--armor", "--export"], capture_output=True).stdout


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
    def __init__(self, monkeypatch, keys, folder):
        self.runs, self.keys, self.listing, self.paths = {}, keys, True, []
        monkeypatch.setattr(sp, "gh", self)
        monkeypatch.setattr(sp, "GITHUB", str(folder))
        self.work = folder / f"{REPO}.git"
        self.work.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "uploadpack.allowFilter", "true")
        code = {"version.txt": b"0.8.0-rc5\n", "src/main.py": b"check()\nuse()\n", "package.json": b'{"version": "0.8.0rc5", "dep": "10.8.0-rc5"}'}
        self.sha = self.commit(code, "v0.8.0-rc5")

    def git(self, *args):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", "-C", str(self.work), *who, *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, tag=None):
        for name, body in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink() if body is None else path.write_bytes(body)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        if tag:
            self.git("tag", tag)
        return self.git("rev-parse", "HEAD")

    def add(self, data=None, key="prod", run=RUN):
        raw = json.dumps((data or result(self.sha)) | {"run": run}).encode()
        text = sp.statement(raw).encode()
        self.runs[run] = {"result.json": raw, "statement.txt": text}
        if key:
            self.runs[run]["statement.txt.asc"] = signature(self.keys[key][0], text)

    def __call__(self, api, path, *args, records=False):
        self.paths.append(path)
        assert records and path.endswith("?ref=main")
        if path == f"{sp.RECORDS}?ref=main":
            names = [{"name": name, "type": "dir"} for name in self.runs] + [{"name": "README.md", "type": "file"}]
            return json.dumps(names).encode() if self.listing else None
        run, name = path[len(sp.RECORDS) + 1:].removesuffix("?ref=main").split("/")
        return self.runs[run].get(name)


@pytest.fixture
def github(monkeypatch, keys, prod, tmp_path):
    return GitHub(monkeypatch, keys, tmp_path / "github")


@pytest.mark.parametrize("repo, tag", [(REPO, "v0.8.0-rc6"), (REPO, "v0.5.0rc5"), (REPO, "v1.0.3-rc.1"), ("smart-social-contracts/basilisk", "v1.0.0")])
def test_candidates_and_libraries_need_no_run(github, repo, tag):
    github.listing = False
    assert sp.check(repo, tag) == ""


def accepted(github):
    assert sp.check(REPO, "v0.8.0") == github.git("rev-parse", "refs/tags/v0.8.0^{commit}")
    return True


@pytest.mark.parametrize("tag", ["v0.8.0-rc5-final", "v0.8.0-RC5", "v0.8.0-rc5.1", "v0.8.0-beta1", "v0.8.0+rc5"])
def test_odd_tags_need_a_run(github, tag):
    assert "no signed staging pass" in refusal(tag)


def test_a_library_of_someone_else_needs_a_run(github):
    assert "no signed staging pass" in refusal("v1.0.0", "someone/ggg")


def test_a_signed_pass_of_the_same_code_is_accepted(github):
    github.add()
    github.commit(FINAL | {".github/release-notes/v0.8.0.md": b"Notes", "package.json": b'{"version": "0.8.0", "dep": "10.8.0-rc5"}'}, "v0.8.0")
    assert accepted(github)


def test_the_candidate_commit_itself_may_be_the_final(github):
    github.add()
    github.git("tag", "v0.8.0")
    assert accepted(github)


def test_a_check_not_run_is_accepted_and_named_in_the_statement(github):
    github.add(result(github.sha, use="not run: no mailbox"))
    github.commit(FINAL, "v0.8.0")
    assert accepted(github)
    assert f"- {REPO} v0.8.0-rc5, use: not run: no mailbox" in github.runs[RUN]["statement.txt"].decode()


def refusal(tag="v0.8.0", repo=REPO):
    with pytest.raises(sp.Refused) as error:
        sp.check(repo, tag)
    return str(error.value)


def test_no_access_to_the_runs_is_refused(github):
    github.listing = False
    assert "cannot be read" in refusal()


@pytest.mark.parametrize("repo, tag", [(REPO, "v0.8.1"), ("smart-social-contracts/Casals", "v0.8.0")])
def test_another_version_or_product_is_refused(github, repo, tag):
    github.add()
    assert "no signed staging pass" in refusal(tag, repo)


@pytest.mark.parametrize("checks", [{"data": "fail: balances read as 0"}, {"upgrade": "not run: no time"}, {"files": "not run: no time"}])
def test_a_version_that_did_not_pass_is_refused_even_when_signed(github, checks):
    github.add(result(github.sha, **checks))
    github.commit(FINAL, "v0.8.0")
    assert "v0.8.0-rc5 did not pass" in refusal()


@pytest.mark.parametrize("older, newer", [("2026-12-22-staging-2", RUN), ("2026-12-27-staging-9", "2026-12-27-staging-10"), ("2026-12-27-staging-5", "2026-12-27-demo-6")])
@pytest.mark.parametrize("key", ["prod", None])
def test_a_later_failure_beats_an_earlier_pass(github, key, older, newer):
    github.add(run=older)
    github.add(result(github.sha, data="fail: balances read as 0"), key=key, run=newer)
    github.commit(FINAL, "v0.8.0")
    assert f"did not pass staging run {newer}" in refusal()


def test_a_later_unsigned_run_stops_an_earlier_pass(github):
    github.add(run="2026-12-22-staging-2")
    github.add(key=None)
    github.commit(FINAL, "v0.8.0")
    assert f"staging run {RUN}, the newest that tested this code, is not signed" in refusal()


@pytest.mark.parametrize("folder", ["2026-12-26-staging-7", "old-copy"])
def test_a_result_copied_into_another_folder_is_refused(github, folder):
    github.add()
    github.runs[folder] = github.runs[RUN]
    github.commit(FINAL, "v0.8.0")
    assert f"staging run {folder}: result.json is of run {RUN}" in refusal()


def test_two_runs_with_the_same_date_and_number_are_refused(github):
    github.add(run="2026-12-27-demo-5")
    github.add(result(github.sha, data="fail: balances read as 0"), run="2026-12-27-staging-5")
    github.commit(FINAL, "v0.8.0")
    assert "have the same date and number" in refusal()


def test_a_malformed_newer_run_is_refused(github):
    github.add()
    github.runs["2026-12-26-staging-7"] = {"result.json": b"{}"}
    github.commit(FINAL, "v0.8.0")
    assert "2026-12-26-staging-7: result.json is not valid" in refusal()


def test_a_folder_without_a_result_is_skipped(github):
    github.add()
    github.runs |= {"2026-12-26-staging-7": {}, "notes": {}}
    github.commit(FINAL, "v0.8.0")
    assert accepted(github)


def two_candidates(github, failing):
    second = github.commit({"version.txt": b"0.8.0-rc6\n", "src/main.py": b"check()\nuse()\nmore()\n"}, "v0.8.0-rc6")
    versions = [result(github.sha)["versions"][0], result(second)["versions"][0] | {"tag": "v0.8.0-rc6"}]
    versions[failing]["checks"]["data"] = "fail: balances read as 0"
    return versions


@pytest.mark.parametrize("order", [1, -1])
def test_only_the_candidate_with_the_same_code_decides(github, order):
    versions = two_candidates(github, failing=0)
    github.add(result() | {"versions": versions[::order]})
    github.commit(FINAL, "v0.8.0")
    assert accepted(github)


def test_a_final_of_an_older_candidate_is_not_stopped_by_a_newer_one(github):
    versions = two_candidates(github, failing=1)
    github.add(run="2026-12-22-staging-2")
    github.add(result() | {"versions": versions[1:]})
    github.git("checkout", "-q", "v0.8.0-rc5")
    github.commit(FINAL, "v0.8.0")
    assert accepted(github)


@pytest.mark.parametrize("cut_from", ["v0.8.0-rc5", "v0.8.0-rc6"])
def test_the_same_code_under_a_new_candidate_name_cannot_hide_a_failure(github, cut_from):
    second = github.commit({"version.txt": b"0.8.0-rc6\n"}, "v0.8.0-rc6")
    github.add(run="2026-12-22-staging-2")
    version = result(second, data="fail: balances read as 0")["versions"][0] | {"tag": "v0.8.0-rc6"}
    github.add(result() | {"versions": [version]})
    github.git("checkout", "-q", cut_from)
    github.commit(FINAL, "v0.8.0")
    assert "v0.8.0-rc6 did not pass" in refusal()


def test_an_unsigned_statement_is_refused(github):
    github.add(key=None)
    github.git("tag", "v0.8.0")
    assert "not signed" in refusal()


def test_the_wrong_key_is_refused(github):
    github.add(key="dev")
    github.git("tag", "v0.8.0")
    assert "is not signed by" in refusal()


def test_a_second_signature_is_refused(github):
    github.add()
    github.git("tag", "v0.8.0")
    files = github.runs[RUN]
    both = subprocess.run(["gpg", "--batch", "--dearmor"], input=files["statement.txt.asc"], capture_output=True).stdout * 2
    files["statement.txt.asc"] = both
    assert "is not signed by" in refusal()


def test_a_revoked_key_is_refused(github, keys):
    github.add()
    github.git("tag", "v0.8.0")
    home, fpr, armored = keys["prod"]
    revocation = (home / "openpgp-revocs.d" / f"{fpr}.rev").read_text().replace(":-----BEGIN", "-----BEGIN")
    sp.KEY.write_bytes(armored + b"\n" + revocation[revocation.index("-----BEGIN"):].encode())
    assert "revoked" in refusal()


@pytest.mark.parametrize("change", [
    lambda files: files.update({"result.json": files["result.json"] + b" "}),
    lambda files: files.update({"statement.txt": files["statement.txt"] + b"\xff"}),
])
def test_a_file_changed_after_signing_is_refused(github, change):
    github.add()
    github.git("tag", "v0.8.0")
    change(github.runs[RUN])
    assert "does not match result.json" in refusal()


def test_a_new_statement_under_an_old_signature_is_refused(github):
    github.add(result(github.sha, use="not run: no mailbox"))
    github.git("tag", "v0.8.0")
    files = github.runs[RUN]
    files["result.json"] = json.dumps(result(github.sha)).encode()
    files["statement.txt"] = sp.statement(files["result.json"]).encode()
    assert "is not signed by" in refusal()


def test_a_tag_on_another_commit_is_refused(github):
    github.add(result("c" * 40))
    github.git("tag", "v0.8.0")
    assert "is not commit" in refusal()


def test_a_final_without_a_tag_is_refused(github):
    github.add()
    assert "has no tag v0.8.0" in refusal()


def test_a_final_with_another_history_is_judged_by_its_files(github):
    github.add()
    github.git("checkout", "-q", "--orphan", "other")
    github.commit(FINAL | {"package.json": b'{"version": "0.8.0", "dep": "10.8.0-rc5"}'}, "v0.8.0")
    assert accepted(github)


def test_a_branch_named_like_the_tag_does_not_stand_in_for_it(github):
    github.add()
    github.commit(FINAL)
    github.git("branch", "v0.8.0")
    assert "has no tag v0.8.0" in refusal()
    github.commit({"src/main.py": b"use()\n"}, "v0.8.0")
    assert "'src/main.py' changed" in refusal()


@pytest.mark.parametrize("name, body", [
    ("src/main.py", b"use()\n"),
    ("src/main.py", b"use()\ncheck()\n"),
    ("src/main.py", None),
    ("version.txt", b"0.8.0\n\x0c;evil()\n"),
    ("version.txt", b"0.8.01\n"),
    ("version.txt", b"0.8.0-rc4\n"),
    ("package.json", b'{"version": "0.8.0", "dep": "10.8.0"}'),
    ("new.py", b"x"),
    ("CHANGELOG.md.py", b"x"),
])
def test_changed_code_is_refused_and_named(github, name, body):
    github.add()
    github.commit(FINAL | {name: body}, "v0.8.0")
    assert f"'{name}' changed" in refusal()


def test_code_moved_into_the_release_notes_is_refused(github):
    github.add()
    github.commit(FINAL | {"src/main.py": None, ".github/release-notes/x.md": b"check()\nuse()\n"}, "v0.8.0")
    assert "'src/main.py' changed" in refusal()


def test_a_changed_file_mode_is_refused(github):
    github.add()
    (github.work / "version.txt").chmod(0o755)
    github.commit(FINAL, "v0.8.0")
    assert "'version.txt' changed" in refusal()


def test_a_moved_submodule_is_refused_whatever_the_git_settings(github, monkeypatch, tmp_path):
    def pin(sha):
        github.git("update-index", "--add", "--cacheinfo", f"160000,{sha},codices")
        github.git("commit", "-q", "-m", "x")
        return github.git("rev-parse", "HEAD")
    first = pin("1" * 40)
    github.git("tag", "-f", "v0.8.0-rc5")
    github.add(result(first))
    pin("2" * 40)
    github.git("tag", "v0.8.0")
    (tmp_path / "gitconfig").write_text("[diff]\n\tignoreSubmodules = all\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    assert "'codices' changed" in refusal()


def test_a_long_list_of_changes_is_cut(github):
    github.add()
    github.commit({f"new{i}.py": b"x" for i in range(30)}, "v0.8.0")
    assert refusal().count(".py") == 10


def test_a_repository_that_cannot_be_read_is_refused(github, monkeypatch):
    github.add()
    monkeypatch.setattr(sp, "GITHUB", "/nowhere")
    assert "cannot be read" in refusal()


@pytest.mark.parametrize("change", [
    lambda d: d.pop("run"),
    lambda d: d.update(run="run 4"),
    lambda d: d.update(versions=[]),
    lambda d: d.update(video_sha256="x"),
    lambda d: d.update(warning="all balances lost"),
    lambda d: d.update(open="none"),
    lambda d: d["versions"][0].update(note="hidden"),
    lambda d: d["versions"].append(dict(d["versions"][0])),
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


def test_the_code_words_follow_the_run_and_the_commits():
    first = sp.code_words(result())
    assert first == sp.code_words(result() | {"video": "other"})
    assert first != sp.code_words(result("c" * 40)) and first != sp.code_words(result() | {"run": "2026-12-24-staging-5"})
    assert len(set(sp.WORDS)) == len(sp.WORDS) == 244
    for number in range(300):
        words = sp.code_words(result() | {"run": str(number)})
        assert len({word["word"] for word in words}) == 3
        assert all(i / 3 < word["at"] < (i + 1) / 3 for i, word in enumerate(words))


def test_the_words_command_needs_only_the_run_and_the_commits(tmp_path, capsys):
    (tmp_path / "part.json").write_text(json.dumps({"run": RUN, "versions": [{"repo": REPO, "commit": "a" * 40}]}))
    assert sp.main(["words", str(tmp_path / "part.json")]) == 0
    assert json.loads(capsys.readouterr().out) == sp.code_words(result())


@pytest.fixture
def run_dir(prod, tmp_path, monkeypatch):
    folder = tmp_path / RUN
    folder.mkdir()
    (folder / "video.mp4").write_bytes(b"video")
    data = result() | {"video_sha256": hashlib.sha256(b"video").hexdigest()}
    (folder / "result.json").write_text(json.dumps(data))
    calls, real = [], sp.subprocess.Popen
    monkeypatch.setattr(sp.subprocess, "Popen", lambda args, **kw: calls.append(args[1]) if args[0] == "xdg-open" else real(args, **kw))
    monkeypatch.setattr(sp, "pin_every_time", lambda: calls.append("pin"))
    return folder, " ".join(word["word"] for word in sp.code_words(data)), calls


def answers(monkeypatch, *given):
    given = list(given)
    monkeypatch.setattr("builtins.input", lambda _: given.pop(0))


def test_signing_opens_the_video_asks_for_its_words_and_signs(run_dir, monkeypatch, capsys, keys):
    folder, words, calls = run_dir
    subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-generate-key", "other", "ed25519", "sign", "never"], capture_output=True)
    (keys["prod"][0] / "gpg.conf").write_text("default-key other\n")
    answers(monkeypatch, words.upper(), "yes")
    assert sp.main(["sign", str(folder), str(folder / "video.mp4")]) == 0
    shown = capsys.readouterr().out
    assert "I accept these versions for production" in shown and not any(word in shown for word in words.split())
    assert calls == [str(folder / "video.mp4"), "pin"]
    sp.verify(*((folder / name).read_bytes() for name in ("result.json", "statement.txt", "statement.txt.asc")))


@pytest.mark.parametrize("video, words, yes, message", [
    (b"another", None, "yes", "is not the video of this run"),
    (b"video", "one two three", "yes", "not the words of this video"),
    (b"video", None, "y", "nothing was signed"),
])
def test_signing_stops(run_dir, monkeypatch, capsys, video, words, yes, message):
    folder, right, calls = run_dir
    (folder / "video.mp4").write_bytes(video)
    answers(monkeypatch, words or right, yes)
    assert sp.main(["sign", str(folder), str(folder / "video.mp4")]) == 1
    assert message in capsys.readouterr().err
    assert "pin" not in calls and not (folder / "statement.txt").exists()


def test_signing_a_result_of_another_run_is_refused(run_dir, capsys):
    folder, _, calls = run_dir
    other = folder.rename(folder.with_name("2026-12-26-staging-7"))
    assert sp.main(["sign", str(other), str(other / "video.mp4")]) == 1
    assert f"is of run {RUN}" in capsys.readouterr().err and not calls


def test_a_signature_by_another_key_is_not_kept(run_dir, monkeypatch, capsys):
    folder, words, _ = run_dir
    answers(monkeypatch, words, "yes")
    monkeypatch.setattr(sp, "verify", lambda *_: (_ for _ in ()).throw(sp.Refused("wrong key")))
    assert sp.main(["sign", str(folder), str(folder / "video.mp4")]) == 1
    assert not (folder / "statement.txt.asc").exists()


COMMIT = "c" * 40
BUILD = {"id": 7, "head_sha": COMMIT, "created_at": "2026-12-26T10:00:00Z"}


class Release:
    def __init__(self, monkeypatch, folder):
        self.folder, self.sha, self.builds, self.end = folder, COMMIT, [BUILD], "2026-12-26T10:30:00Z"
        self.assets = [self.asset("a.wasm"), self.asset("checksums.txt")]
        self.releases = [{"tag_name": "v0.7.0", "assets": []}, {"tag_name": "v0.8.0", "assets": self.assets}]
        monkeypatch.setattr(sp, "gh", self)

    def asset(self, name, body=b"x", at="2026-12-26T10:29:00Z", by="github-actions[bot]"):
        (self.folder / name).write_bytes(body)
        return {"name": name, "digest": "sha256:" + hashlib.sha256(body).hexdigest(), "created_at": at, "uploader": {"login": by}}

    def __call__(self, api, path):
        answers = {
            f"repos/{REPO}/commits/refs/tags/v0.8.0": {"sha": self.sha},
            f"repos/{REPO}/releases?per_page=100": self.releases,
            f"repos/{REPO}/actions/workflows/release.yml/runs?head_sha={COMMIT}&status=success": {"workflow_runs": self.builds},
            f"repos/{REPO}/actions/runs/7/jobs?per_page=100": {"jobs": [{"completed_at": None}, {"completed_at": self.end}, {"completed_at": "2026-12-26T10:05:00Z"}]},
        }
        return json.dumps(answers[path]).encode()


@pytest.fixture
def release(monkeypatch, tmp_path):
    (tmp_path / "files").mkdir()
    return Release(monkeypatch, tmp_path / "files")


def test_files_uploaded_by_a_build_of_the_commit_are_accepted(release):
    assert "were uploaded during a successful build" in sp.built(REPO, "v0.8.0", COMMIT, release.folder)


@pytest.mark.parametrize("change", [
    lambda r: setattr(r, "sha", "d" * 40),
    lambda r: setattr(r, "builds", []),
    lambda r: setattr(r, "end", "2026-12-26T10:28:00Z"),
    lambda r: r.releases.append(r.releases[1]),
    lambda r: r.releases.pop(),
    lambda r: r.assets.append(r.asset("late.wasm", at="2026-12-26T12:00:00Z")),
    lambda r: r.assets.append(r.asset("early.wasm", at="2026-12-26T09:00:00Z")),
    lambda r: r.assets.append(r.asset("hand.wasm", by="someone")),
    lambda r: (r.folder / "a.wasm").write_bytes(b"swapped"),
    lambda r: (r.folder / "extra.wasm").write_bytes(b"x"),
    lambda r: (r.folder / "a.wasm").unlink(),
])
def test_other_files_or_another_commit_are_refused(release, change):
    change(release)
    with pytest.raises(sp.Refused):
        sp.built(REPO, "v0.8.0", COMMIT, release.folder)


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
    assert (sp.gh("api", "x"), sp.gh("api", "x", records=True)) == (b"own", b"records")


def test_gh_tells_missing_from_broken(stubs):
    stubs("gh", "echo 'gh: Not Found (HTTP 404)' >&2; exit 1")
    assert sp.gh("api", "x") is None
    stubs("gh", "echo 'gh: Bad gateway (HTTP 502)' >&2; exit 1")
    with pytest.raises(sp.Refused, match="502"):
        sp.gh("api", "x")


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


@pytest.mark.parametrize("approved, order", [(COMMIT, ["check", "fetch", "assets", f"built {COMMIT} files"]), ("", ["check", "fetch", "assets", "sign"])])
def test_sign_release_checks_the_downloaded_files_against_the_approved_commit(stubs, tmp_path, monkeypatch, approved, order):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    log = tmp_path / "calls"
    stubs("python3", f"""case "$1 $2" in
*staging_pass.py\\ check) echo check >> {log}; echo "{approved}";;
*staging_pass.py\\ built) echo "built $5 $(cat "$6/here")" >> {log}; exit 1;;
*check-release-assets.py*) echo assets >> {log}; echo files > "$2/here"; echo checksums.txt;;
esac""")
    stubs("gh", f"""case "$*" in *isDraft*) echo true;; *assets*) echo fetch >> {log};; esac""")
    stubs("gpgconf", "exit 0")
    stubs("gpg", f"echo sign >> {log}; exit 1")
    done = subprocess.run([ROOT / "scripts/sign-release.sh", REPO, "v0.8.0"], capture_output=True, text=True)
    assert done.returncode == 1 and log.read_text().splitlines() == order
