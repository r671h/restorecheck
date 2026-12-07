# Releasing restorecheck

Releases are cut from `main` by [release-please](https://github.com/googleapis/release-please) and
published by [`.github/workflows/release.yml`](https://github.com/r671h/restorecheck/blob/main/.github/workflows/release.yml). Nobody builds or uploads
anything by hand.

## How a release happens

1. Every push to `main` updates a pull request titled `chore: release X.Y.Z`. release-please derives the
   version from the [Conventional Commits](https://www.conventionalcommits.org/) since the last release
   (`fix:` → patch, `feat:` → minor, `!` or `BREAKING CHANGE:` → major; before 1.0.0 a breaking change bumps
   the minor version) and writes the changelog.
2. The pull request changes the version in one place for each thing that carries it: `pyproject.toml`
   (the package version, which `restorecheck version` and the image read), the `restorecheck` entry of
   `uv.lock`, the chart's `version` and `appVersion` in `charts/restorecheck/Chart.yaml`, `CHANGELOG.md` and
   `.release-please-manifest.json`.
3. Merging it tags `vX.Y.Z` and creates the GitHub release. The same workflow run then publishes:

| Artifact | Where | Checks and proofs |
|---|---|---|
| Container image, `linux/amd64` and `linux/arm64` | `ghcr.io/r671h/restorecheck:X.Y.Z`, `:X.Y`, `:latest` | Trivy scan before the push fails the release on a HIGH or CRITICAL vulnerability that has a fix; keyless cosign signature; build provenance and SPDX SBOM as attestations; the SBOM on the release |
| Python package, sdist and wheel | [PyPI](https://pypi.org/project/restorecheck/) | `twine check --strict`; trusted publishing (no token); both files on the release |
| Helm chart, `appVersion` = `version` = X.Y.Z | `oci://ghcr.io/r671h/charts/restorecheck` | keyless cosign signature; the package on the release |

The chart is pushed after the image, because its default image tag is its `appVersion`.

## Release candidates

A pre-release tag runs the same pipeline as a dry run of the next release:

```sh
git tag v0.2.0-rc.1
git push origin v0.2.0-rc.1
```

It creates a GitHub pre-release and publishes the image as `:0.2.0-rc.1` (never `latest` or `X.Y`), the chart
as `0.2.0-rc.1`, and attaches the Python distributions to the pre-release without uploading them to PyPI,
which keeps every upload for ever. A candidate that fails stays a pre-release; after the fix, tag the next
number (`-rc.2`).

## One-time settings

These live outside the repository and are set once by the owner:

- **Actions may open pull requests**: Settings → Actions → General → Workflow permissions → "Allow GitHub
  Actions to create and approve pull requests" (release-please opens the release pull request with the
  workflow's token). The default token permission stays "read"; each job asks for what it needs.
- **PyPI trusted publisher**: on pypi.org, add a pending publisher (before the first upload) or a publisher of
  the `restorecheck` project: owner `r671h`, repository `restorecheck`, workflow `release.yml`, environment
  `pypi`. Optionally protect the `pypi` environment (Settings → Environments) with required reviewers.
- **Documentation site**: Settings → Pages → Build and deployment → Source: "GitHub Actions"; until then the
  docs workflow builds the site without publishing it.
- **Public packages**: the image and the chart that the release workflow pushes from this public repository
  are public; check once on GitHub (Packages) that both are public and connected to the repository.
- **Branch protection** (recommended): require pull requests and the CI checks on `main`.

## Release checklist

Before merging a release pull request:

1. CI, Docs and the last Release run on `main` are green; `make check`, `make test-integration`, `make e2e`,
   `make lint-chart` and `make docs` pass locally.
2. The pull request's changelog reads well: every entry is a Conventional Commit that a user understands.
3. For a minor or major release, a release candidate went through the whole pipeline: tag `vX.Y.Z-rc.N`,
   then check what it published:

    ```sh
    cosign verify ghcr.io/r671h/restorecheck:X.Y.Z-rc.N --certificate-identity-regexp '...' \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com    # and the chart
    gh attestation verify oci://ghcr.io/r671h/restorecheck:X.Y.Z-rc.N --repo r671h/restorecheck
    docker run --rm --read-only ghcr.io/r671h/restorecheck:X.Y.Z-rc.N version
    helm template rc oci://ghcr.io/r671h/charts/restorecheck --version X.Y.Z-rc.N -f values.yaml
    uvx --from <wheel from the pre-release> restorecheck version
    ```

4. The one-time settings above are in place (PyPI publishing fails without the trusted publisher).

After the release: the image, the PyPI package and the chart carry the new version, and the README badges
show it.

## Weekly scan

[`image-scan.yml`](https://github.com/r671h/restorecheck/blob/main/.github/workflows/image-scan.yml) scans
`ghcr.io/r671h/restorecheck:latest` with Trivy every Monday and reports to the repository's code scanning
alerts: a vulnerability found after a release is
fixed by the next one. Dependabot proposes updates of the Python dependencies, the base image, the GitHub
Actions and the demo's images every week; updates of what ships are `fix(deps):` commits, so they lead to a
patch release.

## Verifying a release

```sh
# The image: signed by this repository's release workflow, with its provenance and SBOM.
cosign verify ghcr.io/r671h/restorecheck:X.Y.Z \
  --certificate-identity-regexp '^https://github\.com/r671h/restorecheck/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify oci://ghcr.io/r671h/restorecheck:X.Y.Z --repo r671h/restorecheck

# The chart.
cosign verify ghcr.io/r671h/charts/restorecheck:X.Y.Z \
  --certificate-identity-regexp '^https://github\.com/r671h/restorecheck/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

PyPI shows the provenance of each file under "Verified details" on the project page.
