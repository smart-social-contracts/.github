#!/usr/bin/env python3
"""Tie a final release to a staging run that the holder of the release key watched.

    staging_pass.py check OWNER/REPO TAG   refuse a final version no signed staging run passed
    staging_pass.py built OWNER/REPO TAG   refuse a final whose files another commit's build made
    staging_pass.py words RESULT           the code words to show in a run's video, as JSON
    staging_pass.py sign RUN_DIR VIDEO     sign the statement for RUN_DIR/result.json (YubiKey)

A run is a folder of the records repository with result.json, statement.txt and
statement.txt.asc. result.json holds:

    {"run": "2026-12-23-staging-4", "video": "https://...", "video_sha256": "...",
     "open": ["what is still wrong", ...],
     "versions": [{"repo": "OWNER/REPO", "tag": "v1.2.0-rc3", "commit": "<40 hex>",
                   "checks": {"files": "pass", "data": "pass", "upgrade": "pass",
                              "use": "not run: why"}}]}

A check is "pass", "fail: why" or "not run: why"; files and upgrade must pass.
The statement is made from the file and names its sha256, so any later change to
the file voids the signature. Three code words appear in the video, one in each
third. They come from the run's name and the commits tested, and signing asks
for them.

Candidates (-rcN, rcN, -rc.N) and LIBRARIES need no staging run. A final version
needs one whose candidate has the same code: only that candidate's version may
become the final one, and the release notes may change. The newest run that
tested the candidate decides. realms-extensions tags candidates off its main
branch, so its finals cannot pass.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FPR = "6B7B038DEB77849F1F615E67CA38831314D6AA09"
KEY = Path(__file__).resolve().parent.parent / "pgp-key.asc"
GITHUB = "https://github.com"
RECORDS = "repos/smart-social-contracts/realms-strategy/contents/ops/release-workflow/runs"
LIBRARIES = {f"smart-social-contracts/{name}" for name in ("basilisk", "ggg", "ic-basilisk-toolkit", "ic-python-db", "ic-python-logging")}
CHECKS = ("files", "data", "upgrade", "use")
REQUIRED = ("files", "upgrade")
RESULT_KEYS = {"run", "video", "video_sha256", "open", "versions"}
VERSION_KEYS = {"repo", "tag", "commit", "checks"}
BAD_SIGNATURE = {"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "KEYREVOKED"}
CANDIDATE = re.compile(r"(.*\d)-?rc\.?(\d+)")
NOTES = re.compile(r"(\.github/release-notes/.*|CHANGELOG)\.md")
WORDS = """
acorn actor album amber angel ankle apple apron arrow atlas award bacon badge baker banjo basil basin beach
beard berry birch blade bloom board bonus boots bread brick bride brush cabin cable camel candy canoe cargo
carol chain chair chalk charm chess chest chief choir cider circus clay cliff cloak clock cloud clover coach
cobra comet coral couch crane crown curry daisy dance denim desert diary dingo dough dragon drama dream dress
drill drum eagle easel elbow engine envoy fable fairy falcon feast fence ferry field flame flask fleet flour
flute forest forge fossil frost fruit galaxy garden garlic ghost giant ginger glass globe glove goose grape
grass guitar hammer harbor hazel helmet heron hippo honey horse hotel igloo index island ivory jacket jelly
jewel judge juice jungle kayak kettle kitten koala ladder lemon lever lilac linen lion lizard llama lobster
locket lotus magnet mango maple marble meadow medal melon mirror mitten moose motor mouse museum napkin needle
nest nickel noodle north nurse nylon oasis ocean olive onion orbit orchid organ otter owl oyster paddle palace
panda paper parrot peach pearl pebble pencil pepper piano pickle pigeon pilot pirate pizza planet plum pocket
poem polar pony poppy potato prince pumpkin puzzle quartz queen quilt rabbit radio ranch raven ribbon river
robot rocket saddle sailor salad salmon satin scarf school shark shell silver sketch spoon squid statue stone
sugar summer swan table temple thunder tiger toast tomato tulip tunnel turtle velvet violin wagon walnut window
""".split()


class Refused(Exception):
    pass


def gh(*args, records=False):
    env = dict(os.environ)
    if records and env.get("STAGING_RECORDS_TOKEN"):
        env["GH_TOKEN"] = env["STAGING_RECORDS_TOKEN"]
    done = subprocess.run(["gh", *args], env=env, capture_output=True)
    if done.returncode == 0:
        return done.stdout
    if b"HTTP 404" in done.stderr:
        return None
    raise Refused(f"GitHub did not answer {' '.join(args)}: {done.stderr.decode().strip()}")


def record(run, name):
    return gh("api", f"{RECORDS}/{run}/{name}?ref=main", "-H", "Accept: application/vnd.github.raw", records=True)


def load(raw):
    try:
        data = json.loads(raw)
        if set(data) != RESULT_KEYS or not isinstance(data["open"], list):
            raise ValueError(f"it needs exactly {', '.join(sorted(RESULT_KEYS))}, with a list as open")
        texts = [data["run"], data["video"], *data["open"]]
        hashes = [(data["video_sha256"], 64)]
        for version in data["versions"]:
            checks = version["checks"]
            if set(version) != VERSION_KEYS:
                raise ValueError(f"a version needs exactly {', '.join(sorted(VERSION_KEYS))}")
            texts += [version["repo"], version["tag"], *checks.values()]
            hashes.append((version["commit"], 40))
            if set(checks) != set(CHECKS):
                raise ValueError(f"{version['tag']} needs exactly the checks {', '.join(CHECKS)}")
            for value in checks.values():
                if not re.fullmatch(r"pass|(fail|not run): \S.*", value):
                    raise ValueError(f"{value!r} is not 'pass', 'fail: why' or 'not run: why'")
        if len({(v["repo"], v["tag"]) for v in data["versions"]}) != len(data["versions"]):
            raise ValueError("a version is listed twice")
        if not all(text and text.isprintable() for text in texts):
            raise ValueError("a text is empty or holds a line break or a control character")
        if not data["versions"] or not all(re.fullmatch(f"[0-9a-f]{{{size}}}", h) for h, size in hashes):
            raise ValueError("a version, a commit or the video's sha256 is missing or malformed")
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise Refused(f"result.json is not valid: {exc!r}") from exc
    return data


def failed(version):
    checks = version["checks"]
    return any(value.startswith("fail") for value in checks.values()) or any(checks[name] != "pass" for name in REQUIRED)


def statement(raw):
    data = load(raw)
    named = [(f"{v['repo']} {v['tag']}", v) for v in data["versions"]]
    accepted = [f"{name} (commit {v['commit']})" for name, v in named if not failed(v)]
    refused = [f"{name}, {c}: {v['checks'][c]}" for name, v in named if failed(v) for c in CHECKS if v["checks"][c] != "pass"]
    skipped = [f"{name}, {c}: {v['checks'][c]}" for name, v in named if not failed(v) for c in CHECKS if v["checks"][c] != "pass"]
    parts = [f"I watched the video of staging run {data['run']}: {data['video']}"]
    for title, items in (
        ("I accept these versions for production:", accepted),
        ("I accept these open problems and checks that were not run:", data["open"] + skipped),
        ("These versions failed and must not be released:", refused),
    ):
        parts.append("\n".join([title, *(f"- {item}" for item in items or ["none"])]))
    parts.append(f"sha256 of the video: {data['video_sha256']}\nsha256 of result.json: {hashlib.sha256(raw).hexdigest()}")
    return "\n\n".join(parts) + "\n"


def verify(raw, text, signature):
    if text != statement(raw).encode():
        raise Refused("the signed statement does not match result.json")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / "text").write_bytes(text)
        (home / "text.asc").write_bytes(signature)
        gpg = ["gpg", "--homedir", tmp, "--batch", "--quiet"]
        subprocess.run([*gpg, "--import", str(KEY)], check=True, capture_output=True)
        done = subprocess.run([*gpg, "--status-fd", "1", "--verify", tmp + "/text.asc", tmp + "/text"], capture_output=True)
    status = [line.split()[1:] for line in done.stdout.decode(errors="replace").splitlines() if line.startswith("[GNUPG:] ")]
    signers = [words[-1] for words in status if words[0] == "VALIDSIG"]
    if done.returncode or signers != [FPR] or BAD_SIGNATURE & {words[0] for words in status}:
        raise Refused(f"the statement is not signed by {FPR}, or that key is revoked or expired")


def clone(repo, folder):
    login = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
    done = subprocess.run(["git", "clone", "--bare", "--quiet", "--filter=blob:none", *login, f"{GITHUB}/{repo}.git", folder], capture_output=True)
    if done.returncode:
        raise Refused(f"{repo} cannot be read: {done.stderr.decode(errors='replace').strip()}")


def same_code(repo, version, tag):
    base, number = CANDIDATE.fullmatch(version["tag"]).groups()
    final = base.rpartition("v")[2].encode()
    candidate = re.compile(rb"(?<![\d.])" + re.escape(final) + rb"-?rc\.?" + number.encode() + rb"(?!\d)")
    with tempfile.TemporaryDirectory() as folder:
        clone(repo, folder)

        def git(*args):
            return subprocess.run(["git", "-C", folder, *args], capture_output=True)

        def commit(name):
            return git("rev-parse", "--verify", "--quiet", f"refs/tags/{name}^{{commit}}").stdout.decode().strip()

        old, new = version["commit"], commit(tag)
        if commit(version["tag"]) != old:
            raise Refused(f"{version['tag']} is not commit {old}")
        if not new or git("merge-base", "--is-ancestor", old, new).returncode:
            raise Refused(f"{tag} does not exist or does not contain {version['tag']}")
        listed = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new)
        listed.check_returncode()
        fields = listed.stdout.decode(errors="surrogateescape").split("\0")
        changed = []
        for change, name in zip(fields[::2], fields[1::2]):
            mode, new_mode, blob, new_blob, status = change[1:].split()
            if NOTES.fullmatch(name) and status in "AM":
                continue
            before, after = git("cat-file", "blob", blob), git("cat-file", "blob", new_blob)
            bumped = not before.returncode and not after.returncode and candidate.sub(final, before.stdout) == after.stdout
            if status != "M" or mode != new_mode or not bumped:
                changed.append(name)
    if changed:
        raise Refused(f"{tag} is not the code of {version['tag']}: {', '.join(map(ascii, changed[:10]))} changed")
    return new


def exempt(repo, tag):
    return repo in LIBRARIES or bool(CANDIDATE.fullmatch(tag))


def built(repo, tag):
    if exempt(repo, tag):
        return f"{repo} {tag}: its build is not checked."
    commit = json.loads(gh("api", f"repos/{repo}/commits/refs/tags/{tag}") or "{}").get("sha")
    runs = json.loads(gh("api", f"repos/{repo}/actions/workflows/release.yml/runs?head_sha={commit}&status=success") or "{}")
    spans = [(run["run_started_at"], run["updated_at"]) for run in runs.get("workflow_runs", []) if commit and run["head_sha"] == commit]
    assets = json.loads(gh("release", "view", tag, "-R", repo, "--json", "assets") or "{}").get("assets", [])
    made = [(a["name"], a["createdAt"]) for a in assets if not re.fullmatch(r"checksums.*\.txt\.asc", a["name"])]
    if not made:
        raise Refused(f"{repo} {tag} has no files")
    if not any(all(start <= at <= end for _, at in made) for start, end in spans):
        raise Refused(f"the files of {repo} {tag} do not come from one successful release run of its commit: delete the draft and build it again")
    return f"The files of {repo} {tag} were built from {commit}."


def check(repo, tag):
    if exempt(repo, tag):
        return f"{repo} {tag} needs no staging run."
    listing = gh("api", f"{RECORDS}?ref=main", records=True)
    if listing is None:
        raise Refused("the staging runs cannot be read: no access to them, or none is recorded yet")
    reasons = []
    for run in sorted((e["name"] for e in json.loads(listing) if e["type"] == "dir"), reverse=True):
        raw = record(run, "result.json")
        if raw is None:
            continue
        for version in load_run(run, raw):
            candidate = CANDIDATE.fullmatch(version["tag"])
            if version["repo"] != repo or not candidate or candidate[1] != tag:
                continue
            if failed(version):
                raise Refused(f"{repo} {version['tag']} did not pass staging run {run}, the newest that tested it")
            try:
                signed = record(run, "statement.txt"), record(run, "statement.txt.asc")
                if None in signed:
                    raise Refused("its statement is not signed")
                verify(raw, *signed)
                same_code(repo, version, tag)
                return f"{repo} {tag} is the code of {version['tag']}, accepted in staging run {run}."
            except Refused as exc:
                reasons.append(f"{run}: {exc}")
    raise Refused(f"{repo} {tag} has no signed staging pass." + "".join(f"\n  {r}" for r in reasons))


def load_run(run, raw):
    try:
        return load(raw)["versions"]
    except Refused as exc:
        raise Refused(f"staging run {run}: {exc}") from exc


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def code_words(data):
    tested = sorted(f"{version['repo']} {version['commit']}" for version in data["versions"])
    digest, pool = hashlib.sha256("\n".join([data["run"], *tested]).encode()).digest(), list(WORDS)
    return [{"word": pool.pop(digest[i] % len(pool)), "at": round((i + 0.15 + 0.7 * digest[i + 3] / 255) / 3, 4)} for i in range(3)]


def words(result):
    return json.dumps(code_words(json.loads(Path(result).read_bytes())))


def watched(data, video):
    if sha256(video) != data["video_sha256"]:
        raise Refused(f"{video} is not the video of this run")
    subprocess.Popen(["xdg-open", str(video)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"Watch {video}. Three code words appear in it.")
    expected = [word["word"] for word in code_words(data)]
    if input("Type the three words, in order: ").lower().split() != expected:
        raise Refused("these are not the words of this video: nothing was signed")


def pin_every_time():
    subprocess.run(["gpgconf", "--kill", "scdaemon"], check=True)
    card = subprocess.run(["gpg", "--card-status", "--with-colons"], capture_output=True, text=True).stdout
    if not re.search("^forcepin:1", card, re.M):
        raise Refused(
            "the YubiKey is missing or does not ask for its PIN at every signature.\n"
            "Plug in the prod key and run `gpg --card-edit`, then `admin`, `forcesig`, `quit`."
        )


def sign(run_dir, video):
    run = Path(run_dir)
    raw = (run / "result.json").read_bytes()
    text = statement(raw)
    watched(load(raw), video)
    print(f"\n{text}")
    if input('This is what you sign. Type "yes" if all of it is true: ') != "yes":
        raise Refused("nothing was signed")
    pin_every_time()
    print("Enter the PIN, then touch the YubiKey as soon as it blinks.")
    signature = subprocess.run(["gpg", "--local-user", FPR, "--armor", "--detach-sign"], input=text.encode(), stdout=subprocess.PIPE, check=True).stdout
    verify(raw, text.encode(), signature)
    (run / "statement.txt").write_text(text)
    (run / "statement.txt.asc").write_bytes(signature)
    return f"Signed {run / 'statement.txt'}."


def main(argv):
    commands = {("check", 3): check, ("built", 3): built, ("words", 2): words, ("sign", 3): sign}
    command = commands.get((argv[0] if argv else "", len(argv)))
    if not command:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        print(command(*argv[1:]))
    except (Refused, OSError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
