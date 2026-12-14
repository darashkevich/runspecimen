# Homebrew formula

`runspecimen.rb` is the in-repo copy of the formula for the tap
[`darashkevich/homebrew-runspecimen`](https://github.com/darashkevich/homebrew-runspecimen).
Keep them in sync when a release ships.

It installs the published stable PyPI sdist `runspecimen-0.2.0.tar.gz`
(published 2026-12-07). The digest below was recorded from PyPI JSON and the
GitHub Release `SHA256SUMS` after publish.

<https://files.pythonhosted.org/packages/ac/9a/02522618b1c5fd4e603a4d78b7835c37e0ab85a178c117f329bd148d8331/runspecimen-0.2.0.tar.gz>

sha256 `5d43b550a94cccb4b6d27e8551ceaad3adccf0a592c2f7ac34eeae9b30fafa15`

The public tap [`darashkevich/homebrew-runspecimen`](https://github.com/darashkevich/homebrew-runspecimen)
is the `brew install` source of truth. Because this formula file is also
bundled inside the sdist (MANIFEST), the in-tree `sha256` cannot be a
self-digest of that same archive; after the PyPI/GitHub cut is published, a
follow-up commit records the real sdist digest from PyPI JSON and
`SHA256SUMS`. Copy the same `url` / `sha256` into the tap's
`Formula/runspecimen.rb`.

That asset is the published sdist (GitHub Release `v0.2.0` bytes are
identical). The formula does not point at git `main`. This cut includes the
supervisor cleanup fix for
[GHSA-8357-m9wf-gjh9](https://github.com/darashkevich/runspecimen/security/advisories/GHSA-8357-m9wf-gjh9).
Default backend `none` does not confine the process. The formula does not
enable an OS sandbox. `0.2.0` accepts `isolation` and `policy`. Published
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
