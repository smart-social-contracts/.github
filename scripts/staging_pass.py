#!/usr/bin/env python3
"""Tie a final release to a staging run that the holder of the release key watched.

    staging_pass.py check OWNER/REPO TAG   refuse a final version no signed staging run passed
    staging_pass.py sign RUN_DIR           sign the statement for RUN_DIR/result.json (YubiKey)

A run is a folder of the records repository with result.json, statement.txt and
statement.txt.asc. result.json holds:

    {"run": "2026-12-23-staging-4", "video": "https://...", "video_sha256": "...",
     "open": ["what is still wrong", ...],
     "versions": [{"repo": "OWNER/REPO", "tag": "v1.2.0-rc3", "commit": "<40 hex>",
                   "checks": {"files": "pass", "data": "pass", "upgrade": "pass",
                              "use": "not run: why"}}]}

A check is "pass", "fail: why" or "not run: why". The statement is made from the
file and names its sha256, so any later change to the file voids the signature.
Candidates (-rcN, rcN, -rc.N) and LIBRARIES need no staging run. A final version
needs one whose candidate has the same code: only the version may differ, and
the release notes.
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
RECORDS = "repos/smart-social-contracts/realms-strategy/contents/ops/release-workflow/runs"
LIBRARIES = {"basilisk", "ggg", "ic-basilisk-toolkit", "ic-python-db", "ic-python-logging"}
CHECKS = ("files", "data", "upgrade", "use")
CANDIDATE = re.compile(r"(.*\d)-?rc\.?\d+")
NOTES = re.compile(r"(\.github/release-notes/.*|CHANGELOG)\.md")
MAX_FILES = 300


class Refused(Exception):
    pass


def gh(path, *args, records=False):
    env = dict(os.environ)
    if records and env.get("STAGING_RECORDS_TOKEN"):
        env["GH_TOKEN"] = env["STAGING_RECORDS_TOKEN"]
    done = subprocess.run(["gh", "api", path, *args], env=env, capture_output=True)
    if done.returncode == 0:
        return done.stdout
    if b"HTTP 404" in done.stderr:
        return None
    raise Refused(f"GitHub did not answer for {path}: {done.stderr.decode().strip()}")


def record(run, name):
    return gh(f"{RECORDS}/{run}/{name}?ref=main", "-H", "Accept: application/vnd.github.raw", records=True)


def load(raw):
    try:
        data = json.loads(raw)
        texts = [data["run"], data["video"], *data["open"]]
        hashes = [(data["video_sha256"], 64)]
        for version in data["versions"]:
            checks = version["checks"]
            texts += [version["repo"], version["tag"], *checks.values()]
            hashes.append((version["commit"], 40))
            if set(checks) != set(CHECKS):
                raise ValueError(f"{version['tag']} needs exactly the checks {', '.join(CHECKS)}")
            for value in checks.values():
                if not re.fullmatch(r"pass|(fail|not run): \S.*", value):
                    raise ValueError(f"{value!r} is not 'pass', 'fail: why' or 'not run: why'")
        if not all(text and text.isprintable() for text in texts):
            raise ValueError("a text is empty or holds a line break or a control character")
        if not data["versions"] or not all(re.fullmatch(f"[0-9a-f]{{{size}}}", h) for h, size in hashes):
            raise ValueError("a version, a commit or the video's sha256 is missing or malformed")
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise Refused(f"result.json is not valid: {exc!r}") from exc
    return data


def failed(version):
    return any(value.startswith("fail") for value in version["checks"].values())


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
    if text.decode() != statement(raw):
        raise Refused("the signed statement does not match result.json")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / "text").write_bytes(text)
        (home / "text.asc").write_bytes(signature)
        gpg = ["gpg", "--homedir", tmp, "--batch", "--quiet"]
        subprocess.run([*gpg, "--import", str(KEY)], check=True, capture_output=True)
        done = subprocess.run([*gpg, "--status-fd", "1", "--verify", tmp + "/text.asc", tmp + "/text"], capture_output=True, text=True)
    signers = [line.split()[-1] for line in done.stdout.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    if done.returncode or signers != [FPR]:
        raise Refused(f"the statement is not signed by {FPR}")


def same_code(repo, version, tag):
    base = CANDIDATE.fullmatch(version["tag"])[1]
    if json.loads(gh(f"repos/{repo}/commits/{version['tag']}") or "{}").get("sha") != version["commit"]:
        raise Refused(f"{version['tag']} is not commit {version['commit']}")
    diff = json.loads(gh(f"repos/{repo}/compare/{version['commit']}...{tag}") or "{}")
    if diff.get("status") not in ("ahead", "identical"):
        raise Refused(f"{tag} does not contain {version['tag']}")
    if len(diff["files"]) >= MAX_FILES:
        raise Refused(f"{tag} changes {MAX_FILES} files or more since {version['tag']}")
    number = re.compile(re.escape(base.rpartition("v")[2]) + r"(-?rc\.?\d+)?(?![\d.]*\d)")
    changed = [f["filename"] for f in diff["files"] if not NOTES.fullmatch(f["filename"]) and not only_version(f, number)]
    if changed:
        raise Refused(f"{tag} is not the code of {version['tag']}: {', '.join(changed[:10])} changed")


def only_version(file, number):
    if file["status"] != "modified" or not file.get("patch"):
        return False
    old, new = [], []
    for line in [*file["patch"].splitlines(), " "]:
        if line[:1] in "-+" and line:
            (old if line[0] == "-" else new).append(number.sub("VERSION", line[1:]))
        elif old != new:
            return False
        else:
            old, new = [], []
    return True


def check(repo, tag):
    if repo.partition("/")[2] in LIBRARIES or CANDIDATE.fullmatch(tag):
        return f"{repo} {tag} needs no staging run."
    listing = gh(f"{RECORDS}?ref=main", records=True)
    if listing is None:
        raise Refused("the staging runs cannot be read: no access to them, or none is recorded yet")
    reasons = []
    for run in sorted((e["name"] for e in json.loads(listing) if e["type"] == "dir"), reverse=True):
        raw = record(run, "result.json")
        if raw is None:
            continue
        try:
            versions = load(raw)["versions"]
        except Refused as exc:
            reasons.append(f"{run}: {exc}")
            continue
        for version in versions:
            candidate = CANDIDATE.fullmatch(version["tag"])
            if version["repo"] != repo or not candidate or candidate[1] != tag:
                continue
            try:
                if failed(version):
                    raise Refused(f"{version['tag']} failed")
                signed = record(run, "statement.txt"), record(run, "statement.txt.asc")
                if None in signed:
                    raise Refused("its statement is not signed")
                verify(raw, *signed)
                same_code(repo, version, tag)
                return f"{repo} {tag} is the code of {version['tag']}, which passed staging run {run}."
            except Refused as exc:
                reasons.append(f"{run}: {exc}")
    raise Refused(f"{repo} {tag} has no signed staging pass." + "".join(f"\n  {r}" for r in reasons))


def pin_every_time():
    subprocess.run(["gpgconf", "--kill", "scdaemon"], check=True)
    card = subprocess.run(["gpg", "--card-status", "--with-colons"], capture_output=True, text=True).stdout
    if not re.search("^forcepin:1", card, re.M):
        raise Refused(
            "the YubiKey is missing or does not ask for its PIN at every signature.\n"
            "Plug in the prod key and run `gpg --card-edit`, then `admin`, `forcesig`, `quit`."
        )


def sign(run_dir):
    run = Path(run_dir)
    raw = (run / "result.json").read_bytes()
    text = statement(raw)
    print(text)
    if input('This is what you sign. Type "yes" if all of it is true: ') != "yes":
        raise Refused("nothing was signed")
    pin_every_time()
    (run / "statement.txt").write_text(text)
    signature = run / "statement.txt.asc"
    print("Enter the PIN, then touch the YubiKey as soon as it blinks.")
    signature.unlink(missing_ok=True)
    subprocess.run(["gpg", "--local-user", FPR, "--armor", "--detach-sign", "--output", str(signature), str(run / "statement.txt")], check=True)
    verify(raw, text.encode(), signature.read_bytes())
    return f"Signed {run / 'statement.txt'}."


def main(argv):
    commands = {("check", 3): check, ("sign", 2): sign}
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
