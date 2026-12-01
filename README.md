<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo-light.svg" alt="smpldoc" width="300">
  </picture>
</p>

<p align="center">
  <strong>Community Edition</strong><br>
  Forward an email with documents. smpldoc reads it, pulls out the field values you care about,
  and routes the job to where it should go.
</p>

<p align="center">
  <a href="https://github.com/smpldoc/smpldoc-ce/actions/workflows/deploy.yml"><img alt="Build" src="https://github.com/smpldoc/smpldoc-ce/actions/workflows/deploy.yml/badge.svg?branch=main"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/smpldoc/smpldoc-ce"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/smpldoc/smpldoc-ce/badge"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-1d6b58"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-1d6b58">
  <img alt="Self-hosted" src="https://img.shields.io/badge/self--hosted-one_container-1d6b58">
</p>

<p align="center">
  <a href="docs/DEPLOY_AWS.md">Deploy on AWS</a> ·
  <a href="docs/CONFIG.md">Configuration</a> ·
  <a href="docs/ROADMAP.md">Roadmap</a> ·
  <a href="SECURITY.md">Security</a>
</p>

---

It is **self-hosted**: one container in your own cloud account. Your documents never reach us.
Free and open source under Apache-2.0.

> **Status: early, no release yet.** The job pipeline, mail intake, rules, forwarding, the
> document bundle format, the journal and reading PDFs and images are built and tested. Cards,
> search, MCP and a signed release come next. Watch or star the repository to follow progress.

## How it works

1. **Mail comes in** through your own setup: Amazon SES writing to your bucket, or a relay the
   container pulls from. No inbound port is opened for mail.
2. **Each email becomes a job.** Its documents are stored, and the field values are read from them.
3. **Rules route the job.** A job that matches a rule moves on by itself; anything unclear, or from
   a sender that cannot be verified, waits for a person.
4. **The job is forwarded** to a named address you set up, and each document is kept as a
   **bundle**: the original, its text and where it sits on the page, the values, and a short card
   that says what it is.

## At a glance

| | |
| --- | --- |
| Runs as | One container and a disk |
| Stores | SQLite, originals and bundles on the disk (a bucket for bundles is planned) |
| Mail in | SES to S3, or a relay ([protocol](docs/RELAY_PROTOCOL.md)) |
| Reads documents with | Text, PDF, TIFF, JPEG and PNG, offline (Poppler and Tesseract in the image) |
| Managed with | Commands today; a web portal later |
| Depends on | The Python 3.12 standard library, plus Poppler and Tesseract from Debian ([why](https://github.com/smpldoc/smpldoc-ce/issues/9)) |

## Documentation

| Read this | When you want to |
| --- | --- |
| [Deploy on AWS](docs/DEPLOY_AWS.md) | Run it in your own AWS account |
| [Configuration](docs/CONFIG.md) | Look up a setting |
| [Rules and forwarding](docs/ROUTING.md) | Decide where jobs go |
| [Bundle format](docs/BUNDLE_FORMAT.md) | Read or write a document bundle |
| [Features](docs/FEATURES.md) and [Roadmap](docs/ROADMAP.md) | See what is built and what is next |
| [Architecture](docs/ARCHITECTURE.md) | Understand how the parts fit |

Every page is listed in [docs/README.md](docs/README.md).

## Why you can trust it

smpldoc handles other people's email, so the rules are strict and the repository enforces them in
public:

- No telemetry, no self-update, no outbound call except to a service you configured.
- Runs as a non-root user with a read-only filesystem and no extra capabilities.
- Every release will be signed, ship with an SBOM, and be pinned by digest.
- Every GitHub Action and base image is pinned, and CI fails on a committed secret.

Read [SECURITY.md](SECURITY.md) for the full list, how to verify a release, and how to report a
problem.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md). Right now the most useful help is review of the
architecture and security documents.

## License

[Apache-2.0](LICENSE).
