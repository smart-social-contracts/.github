# Welcome to Smart Social Contracts 👋

Decentralized free software for social cooperation.

## Roadmap

[**Releases board**](https://github.com/orgs/smart-social-contracts/projects/2): the open issues of our public
repositories, grouped by the release they are planned for. Those under *No Milestone* are not planned yet.

## Contact

**Email:** contact@smartsocialcontracts.org

**PGP Fingerprint:** `6B7B 038D EB77 849F 1F61  5E67 CA38 8313 14D6 AA09`

Use this key to send us an encrypted message and to verify our releases: see
[Send us a message](#user-content-send-us-a-message) and
[Verifying a release](#user-content-verifying-a-release).

## Security

This section applies to every Smart Social Contracts repository. A repository's
own `SECURITY.md` adds only what is specific to it (security model, scope).

### Reporting a vulnerability

**Do not open a public GitHub issue for a security vulnerability.** Report it
privately, in either of these ways:

- GitHub: the repository's **Security** tab → **Report a vulnerability**.
- Email to contact@smartsocialcontracts.org. Encrypt the message: see
  [Send us a message](#user-content-send-us-a-message).

Please include the repository and version (release tag or commit), what an
attacker needs (anonymous caller, signed-in user, a given permission, a
canister controller), and steps to reproduce, on a local replica rather than a
live deployment. Only the latest release of each project gets security fixes.

### Send us a message

To send us an encrypted message, import our public key and encrypt with GPG:

```bash
curl -sL https://raw.githubusercontent.com/smart-social-contracts/.github/main/pgp-key.asc | gpg --import
gpg --encrypt --sign --armor -r contact@smartsocialcontracts.org message.txt
```

No PGP key of your own? Leave out `--sign`. If `gpg` asks whether to use our key,
check that the primary key fingerprint is the one above and answer `y`. Then
email us `message.txt.asc`, with no details in the subject: it is not encrypted.

### Verifying a release

Releases of Casals, ggg, gos-as-a-service, realms-gos, file-registry, basilisk
and ic-basilisk-toolkit ship a checksum file signed with the key above, on a
hardware token. CI builds each release as a draft; it is published only once the
checksum file is signed, and a published release whose signature does not verify
goes back to draft. Replace `<REPO>` and `<TAG>`:

```bash
curl -sL https://raw.githubusercontent.com/smart-social-contracts/.github/main/pgp-key.asc | gpg --import
cd "$(mktemp -d)"
gh release download <TAG> -R smart-social-contracts/<REPO>
gpg --verify checksums.txt.asc checksums.txt
grep -v ' (' checksums.txt | sha256sum -c
```

`gpg` must report a good signature from fingerprint
`6B7B 038D EB77 849F 1F61  5E67 CA38 8313 14D6 AA09`, and every file must be `OK`.
On realms-gos the files are `checksums-<TAG>.txt` and `checksums-<TAG>.txt.asc`.
Lines ending in `(module)`, `(bundle)` or `(tar)` are derived hashes
(decompressed wasm, Casals bundle hash, the tar inside a source archive), not
file names; `grep` skips them.

Releases that ship their source as a `.tar.gz` also sign the hash of the tar
*inside* it, as a `(tar)` line, and name the commit they were cut from as a
`# commit` line. A `.tar.gz` is not byte-reproducible: `git archive` pipes tar
through gzip, and the deflate stream differs by zlib version, so the same commit
compressed on two machines gives two different files. The tar inside it does not
differ, so the tar hash, not the archive hash, is what ties a release to its
source:

```bash
grep '^# commit ' checksums.txt
gzip -dc <REPO>-<TAG>.tar.gz | sha256sum          # equals the (tar) line
git archive --format=tar --prefix=<REPO>-<TAG>/ <COMMIT> | sha256sum
```

The `(tar)` line is what we attest, and the release check verifies it against
the attached archive. Regenerating it from a clone is a convenience, not a
contract: `git archive`'s tar framing has changed between git versions before
(pax headers for long paths). If a future git gives a different hash for the
same commit, that is a tooling change to look into, not a security incident.

GitHub also attests each published release ("Release attestation" in its
assets): the tag's commit and the hash of every asset. To check that a file is
the one in the release:

```bash
gh release verify <TAG> -R smart-social-contracts/<REPO>
gh release verify-asset <TAG> <FILE> -R smart-social-contracts/<REPO>
```

