<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/logo-dark.svg">
    <img src="docs/assets/brand/logo-light.svg" alt="smpldoc" height="56">
  </picture>
</p>

# smpldoc Community Edition

Forward an email with documents. smpldoc reads it, pulls out the field values you care about, and
routes the job to where it should go.

It is **self-hosted**: one container in your own cloud account or on your own machine. Your documents
never reach us. Free and open source under Apache-2.0.

Latest release: [0.3.1](https://github.com/smpldoc/smpldoc-ce/releases/tag/v0.3.1), a signed image.
[What's new](https://smpldoc.com/whats-new/) has each release in a few plain lines.

## How it works

1. **Mail comes in** through a relay the container pulls from, or Amazon SES writing to your own
   bucket. No inbound port is opened for mail.
2. **Each email becomes a job.** Its documents are stored, read offline, and their field values pulled
   out.
3. **Each document gets a type**, such as a bill, a receipt or a contract, and lands in a folder: a client, a team, a job opening.
   An AI app on the same machine can search and read them all.
4. **Rules route the job.** A job that matches a rule moves on by itself; anything unclear, or from a
   sender that cannot be verified, waits for a person in the portal.
5. **The job goes on**: forwarded to a named address, sent to a webhook, or written to a bucket. Each
   document is kept as a **bundle**: the original, its text and where it sits on the page, the values,
   and a short card that says what it is.

## At a glance

| | |
| --- | --- |
| Runs as | One container and a disk |
| Stores | The journal, originals and bundles on the disk or in an S3-compatible bucket; a SQLite view on the disk |
| Mail in | A relay ([protocol](docs/RELAY_PROTOCOL.md)), or SES to S3 |
| Reads | Text, PDF, TIFF, JPEG and PNG, offline (Poppler and Tesseract in the image) |
| Managed with | A web portal on `localhost` by default, and commands |
| Depends on | The Python 3.15 standard library and one pinned package that reads YAML, plus Poppler and Tesseract from Debian |

## Documentation

| Read this | When you want to |
| --- | --- |
| [Run it yourself](docs/SELF_HOST.md) | Run it on one machine with Docker, mail through a relay |
| [Run it on Kubernetes](docs/DEPLOY_KUBERNETES.md) | One locked-down pod on EKS, AKS, GKE or your own cluster |
| [Deploy on AWS](docs/DEPLOY_AWS.md) | Run it in your own AWS account with SES |
| [Configuration](docs/CONFIG.md) | Look up a setting or a command |
| [Rules and forwarding](docs/ROUTING.md) | Decide where jobs go |
| [Types, tags and values](docs/TYPES.md) | Tell it what your documents are |
| [Folders and uploads](docs/FOLDERS.md) | Give each client or team its own place |
| [Search, and let your AI read](docs/ASK_AI.md) | Connect an AI app, read only |
| [Operating it](docs/OPERATIONS.md) | Logs, health, metrics, self-healing and load |
| [Architecture](docs/ARCHITECTURE.md) | Understand how the parts fit and how the journal works |

Every page is listed in [docs/README.md](docs/README.md).

## Why you can trust it

smpldoc handles other people's email, so the rules are strict and the repository enforces them in
public:

- No telemetry, no self-update, no outbound call except to a service you configured.
- Runs as a non-root user with a read-only filesystem and no extra capabilities.
- Every release is signed, ships with an SBOM, and is pinned by digest. Only a reviewed version tag on
  `main` can publish one ([docs/RELEASES.md](docs/RELEASES.md)).
- Every GitHub Action and base image is pinned, and CI fails on a committed secret.

Read [SECURITY.md](SECURITY.md) for the full list, how to verify a release, and how to report a
problem.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache-2.0](LICENSE).
