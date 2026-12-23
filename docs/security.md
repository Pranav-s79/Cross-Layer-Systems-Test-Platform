# Security and governance

For people who run CrossLayer on code, logs or bundles that others wrote.
The shared service has its own [threat model](service.md#threat-model).

- [What runs code, and what does not](#what-runs-code-and-what-does-not)
- [Untrusted experiments: the sandbox](#untrusted-experiments-the-sandbox)
- [Signed bundles](#signed-bundles)
- [Who decides, and what is recorded](#who-decides-and-what-is-recorded)

## What runs code, and what does not

**Running an experiment runs its code.** An experiment file names an adapter, a
Python module, and the adapter starts simulators, binaries or containers. So
`run`, `suite`, `mutate`, `worker`, `replay` and everything else that executes an
experiment are as trustworthy as the experiment.

**Reading results does not.** Contracts are YAML that is interpreted, not Python.
`verify`, `show`, `localize`, `dashboard`, `index`, `push` and `serve` read
bundles as data.

## Untrusted experiments: the sandbox

To run a pull request from a fork, or RTL from a supplier:

```bash
docker build -t crosslayer .                                     # once, from this repository
crosslayer sandbox --out runs -- run experiments/reference/fault_silent_drop.yaml
crosslayer sandbox --out runs --memory 8g --cpus 4 -- suite experiments/reference/suite.yaml
```

`run`, `suite` and `mutate` work this way, with their usual options and exit codes.
The command runs in a container that:

| Limit | How |
|---|---|
| has no network | `--network none` |
| cannot change your files | the current directory and the image are read-only; only `--out` and a 1 GB `/tmp` can be written |
| sees nothing else of the machine | only the current directory is mounted, and only `CROSSLAYER_BUILD` is passed on from the environment |
| has no privileges | not root, no capabilities, `no-new-privileges` |
| cannot exhaust the machine | 4 GB of memory, 2 processors, 512 processes (`--memory`, `--cpus`) |

`tests/test_sandbox.py` runs an adapter that tries each of these.

Know the limits:

- **It can read the current directory.** Do not keep secrets there. It has no
  network, but what it writes to `--out` is yours to publish or not.
- **The bundle comes from untrusted code.** An adapter can invent a passing trace.
  The sandbox protects your machine, not the verdict.
- **The disk is not limited.** It can fill the file system of `--out`.
- **It is a container, not a virtual machine**: a hole in the kernel or in Docker
  is a way out. For hostile code, use a machine you can throw away.
- **The live 5G experiment cannot run in it**, because it starts containers itself.

## Signed bundles

The hashes in a bundle show that nothing changed since the manifest was written.
They do not show who wrote it: whoever changes a file can also write a new manifest.
A signature does.

```bash
crosslayer sign runs/ --key ~/.ssh/ci_ed25519                    # writes manifest.json.sig into each bundle
crosslayer verify runs/ --signers allowed_signers                # exit 1 if one is not signed by a listed key
crosslayer serve --signers allowed_signers                       # accept nothing else
```

Keys are ordinary SSH keys, and OpenSSH 8.2 or later (`ssh-keygen`) does the
cryptography. A key with a passphrase, or on a hardware token, works through
`ssh-agent`: give `--key` its public half. `allowed_signers` is the file that Git
uses to check signed commits, one key per line:

```
ci@example.com namespaces="crosslayer-bundle" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA...
```

- The signature covers `manifest.json`, which holds the hash of every other file.
  Changing any file, or adding one, fails the check.
- It is made for the namespace `crosslayer-bundle`, so a signature over a Git
  commit is not accepted for a bundle.
- `sign` refuses a bundle that does not match its manifest.
- An exported `.zip` contains the signature.
- `valid-before` in the file ends a key's validity. To withdraw a key, delete its
  line and restart `serve`; what it signed before no longer passes `verify` either.

A signature says that the holder of the key vouches for the bundle. It does not
say that the run was honest. Sign in the CI job that ran the experiment, with a key
that developers cannot read.

## Who decides, and what is recorded

| Question | Where it is answered |
|---|---|
| Who may change a shared contract? | its owner's team and never the author alone: [contract registry](service.md#contract-registry) |
| Who changed it, and when? | the [audit log](service.md#audit-log), a hash chain |
| How do people log in? | tokens, or your identity provider: [single sign-on](service.md#single-sign-on) |
| How long are runs kept? | [retention](service.md#retention) |
| What made this run? | the config hash, the hash of every input file, CrossLayer's own Git commit and, if you set `CROSSLAYER_BUILD`, the build under test: all in the [bundle](run-bundle.md) |

There is no encryption at rest and no built-in TLS, and no outside security
review has been done.
