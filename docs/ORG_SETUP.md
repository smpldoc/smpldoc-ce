# GitHub organization and repository setup

Settings that live in GitHub itself, not in files. Each block is copy and paste. The logo files are
in `assets/logo/`. Logo colors: navy `#1E1B4B`, teal `#14B8A6`, soft indigo `#C7D2FE`.

## 1. Organization profile (github.com/organizations/smpldoc/settings/profile)

| Field | Value |
|---|---|
| Profile picture | upload `assets/logo/avatar.png` |
| Display name | `smpldoc` |
| Description | `Forward an email with documents. Self-hosted, open source, private by design.` |
| URL | `https://smpldoc.com` |
| Location | leave blank or your region |
| Billing email | already set; keep it private |

## 2. Organization profile page (the README shown on github.com/smpldoc)

Create a public repository named `.github` in the organization, with the file `profile/README.md`
containing the text below. Add `profile/` only; keep the repository otherwise empty.

````markdown
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/smpldoc/smpldoc-ce/main/assets/logo/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/smpldoc/smpldoc-ce/main/assets/logo/logo-light.svg" alt="smpldoc" width="300">
  </picture>
</p>

**Forward an email with documents.** smpldoc reads it, pulls out the field values you care about,
and routes the job to where it should go.

### Start here

- **[smpldoc-ce](https://github.com/smpldoc/smpldoc-ce)**: the Community Edition. Self-hosted, in your own cloud account. Apache-2.0.
- **[smpldoc.com](https://smpldoc.com)**: the project site.

### How we work

- Private by design: no telemetry, no self-update, no outbound call you did not configure.
- Every release is signed, ships with an SBOM and pins its dependencies.
- Security reports go through each repository's private advisory form.
````

The raw links work once `main` exists and the repository is public.

## 3. Repository settings for `smpldoc-ce`

**About box** (gear icon on the repository front page):

| Field | Value |
|---|---|
| Description | `Self-hosted email-to-structured-data for documents. Forward an email, get fields and a routed job. Your documents never reach us.` |
| Website | `https://smpldoc.com` |
| Topics | `document-processing`, `email`, `self-hosted`, `ocr`, `mcp`, `aws`, `python`, `privacy`, `open-source`, `docker` |
| Releases, Packages | on |
| Environments | off |

**Social preview** (Settings, General, Social preview): upload `assets/logo/social-preview.png`
(1280 x 640).

**Features** (Settings, General): Issues on, Discussions on, Wiki off, Projects off, Sponsorships off.
Under Pull Requests: allow squash merging only, default message "Pull request title and description",
automatically delete head branches.

**Security** (Settings, Code security): turn on Dependency graph, Dependabot alerts, Dependabot
security updates, Secret scanning, Push protection and Private vulnerability reporting.

**Branch protection** (Settings, Rules, New branch ruleset, target `main`): require a pull request,
require status checks from `_auto:deploy` to pass, require signed commits, block force pushes and
deletions.

## 4. Labels (Issues, Labels)

| Name | Color | Description |
|---|---|---|
| `security` | `B60205` | Security-relevant change |
| `good first issue` | `14B8A6` | Small, well scoped, no deep context needed |
| `help wanted` | `4F46E5` | Maintainers would welcome a contribution |
| `docs` | `C7D2FE` | Documentation only |
| `adapter` | `1E1B4B` | Mail, blob, store or extractor adapter |
| `bundle-format` | `0E7490` | The published document bundle format |
