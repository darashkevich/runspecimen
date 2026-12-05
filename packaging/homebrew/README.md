# Homebrew formula

`runspecimen.rb` is the in-repo copy of the formula for the tap
[`darashkevich/homebrew-runspecimen`](https://github.com/darashkevich/homebrew-runspecimen).
Keep them in sync when a release ships.

It installs the **last published** PyPI sdist `runspecimen-0.2.0rc17.tar.gz`
until the stable `0.2.0` cut is tagged and published, then a follow-up commit
records the real `0.2.0` sdist digest from PyPI JSON / `SHA256SUMS`. Do **not**
invent checksums in the version-bump prep PR.

<https://files.pythonhosted.org/packages/34/ce/607d540c30fd807efcbe0a27108899d882d1af75e9b7f1cd14b1b4c4e4c1/runspecimen-0.2.0rc17.tar.gz>

sha256 `b2a18a0041757b5dbecc0924aea45049cfa3ade0dd612e0ab0912fd00bdafbfe`

The public tap [`darashkevich/homebrew-runspecimen`](https://github.com/darashkevich/homebrew-runspecimen)
is the `brew install` source of truth. Because this formula file is also
bundled inside the sdist (MANIFEST), the in-tree `sha256` cannot be a
self-digest of that same archive; after the PyPI/GitHub cut is published, a
follow-up commit records the real sdist digest from PyPI JSON and
`SHA256SUMS`. Copy the same `url` / `sha256` into the tap's
`Formula/runspecimen.rb`.

That asset is the published sdist (GitHub Release `v0.2.0-rc.17` bytes are
identical). The formula does not point at git `main`. This cut includes the
supervisor cleanup fix for
[GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9).
Default backend `none` does not confine the process. The formula does not
enable an OS sandbox. `0.2.0rc17` accepts `isolation` and `policy`. Published
`0.2.0rc12` still rejects those fields. Runtime `project.dependencies` is
empty, so this formula has no `resource` blocks.

## Install from the tap

```bash
brew tap darashkevich/runspecimen
brew install runspecimen
```

Or:

```bash
brew install darashkevich/runspecimen/runspecimen
```

The live tap still needs a matching `Formula/runspecimen.rb` commit before
`brew install` serves a new cut.

## Install from this checkout (no tap)

```bash
brew install --formula ./packaging/homebrew/runspecimen.rb
```
