<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/logo-dark.svg">
    <img src="docs/assets/brand/logo-light.svg" alt="smpldoc" height="56">
  </picture>
</p>

# smpldoc Community Edition

Forward an email with documents. smpldoc reads it, pulls out the field values you care about, and
routes the job to where it should go.

It is **self-hosted**: one container in your own cloud account. Your documents never reach us.
Free and open source under Apache-2.0.

> **Status: early. Latest release: [0.1.3](https://github.com/smpldoc/smpldoc-ce/releases/tag/v0.1.3),
> a signed image.** The job pipeline, mail intake, rules, forwarding, the document bundle format, the
> journal, reading PDFs and images, quick-read cards and the portal are built and tested. Search and
> MCP come next. Watch or star the repository to follow progress.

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
| [Run it yourself](docs/SELF_HOST.md) | Run it on one machine with Docker, mail through a relay |
| [Run it on Kubernetes](docs/DEPLOY_KUBERNETES.md) | One locked-down pod on EKS, AKS, GKE or your own cluster |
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
- Every release will be signed, ship with an SBOM, and be pinned by digest. Only a reviewed version tag
  on `main` can publish one ([docs/RELEASES.md](docs/RELEASES.md)).
- Every GitHub Action and base image is pinned, and CI fails on a committed secret.

Read [SECURITY.md](SECURITY.md) for the full list, how to verify a release, and how to report a
problem.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md). Right now the most useful help is review of the
architecture and security documents.

## License

[Apache-2.0](LICENSE).
