# Documentation

Every page, grouped by what you are trying to do.

## Run it

| Page | What it covers |
| --- | --- |
| [SELF_HOST.md](SELF_HOST.md) | Run it on one machine with Docker: check the image, link to a relay, start, see jobs |
| [DEPLOY_KUBERNETES.md](DEPLOY_KUBERNETES.md) | Run it on Kubernetes: one locked-down pod, the `restricted` Pod Security Standard, no inbound traffic |
| [DEPLOY_AWS.md](DEPLOY_AWS.md) | Deploy on AWS: SES, a private bucket, one machine, no stored keys |
| [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md) | Use Cloudflare around it: mail through the relay, storage in R2, the portal on your domain through Cloudflare Tunnel and Access |
| [AI_SETUP.md](AI_SETUP.md) | For an AI assistant helping someone set it up: the order, the checks and the safety rules |
| [CONFIG.md](CONFIG.md) | Every setting and command |
| [IDENTITY.md](IDENTITY.md) | How the container proves who it is to buckets and services, the exact access policies, and where its keys live |

## Use it

| Page | What it covers |
| --- | --- |
| [ROUTING.md](ROUTING.md) | The life of a job, rules, forward targets and person moves |
| [WORKFLOWS.md](WORKFLOWS.md) | Take a document through several steps with a file you can read, check and try first |
| [TYPES.md](TYPES.md) | The type each document gets, your own tags, and the values read from it |
| [FOLDERS.md](FOLDERS.md) | Folders for clients, teams and job openings, who may open them, uploads and the Forward button |
| [ASK_AI.md](ASK_AI.md) | Search the full text, and let an AI app on the same machine read |
| [INTEGRATIONS.md](INTEGRATIONS.md) | Send a job to a webhook (n8n, Zapier, Make, your own API), wait for the answer and keep it |
| [PLUGINS.md](PLUGINS.md) | Typed setups the container checks, tests and runs apart: a module with the actions you switch on |
| [modules/s3.md](modules/s3.md) | The `s3` module: watch a bucket folder for new files, write a job's files to a bucket |
| [modules/openrouter.md](modules/openrouter.md) | The `openrouter` module: an AI model with your own key, for documents that could not be read, and to check the reader |

## Keep it running

| Page | What it covers |
| --- | --- |
| [OPERATIONS.md](OPERATIONS.md) | Logs, health per part, metrics and alerts, self-healing, and how much one container takes |
| [GRAFANA.md](GRAFANA.md) | A dashboard and alerts in Grafana, for whether it works and what needs repair |
| [EVENTS.md](EVENTS.md) | Every event in the log: what it means and the fields it carries |
| [ERRORS.md](ERRORS.md) | Every error code in the log: what happened and what to do |
| [RECOVERY.md](RECOVERY.md) | Back up, recover from a failure, and move to another machine or cloud |
| [UPGRADES.md](UPGRADES.md) | Move to a new release and back: check it, switch, watch it, roll back |

## Build on it

| Page | What it covers |
| --- | --- |
| [as-built/](as-built/README.md) | Every feature as it is built: what it does, its limits, and the tests that prove it |
| [ARCHITECTURE.md](ARCHITECTURE.md) | The container, its ports and adapters, the job pipeline and the journal |
| [BUNDLE_FORMAT.md](BUNDLE_FORMAT.md) | The document bundle: files, schemas, versions |
| [RELAY_PROTOCOL.md](RELAY_PROTOCOL.md) | How the container pulls mail from a relay, so anyone can run one |
| [RELEASES.md](RELEASES.md) | How a release is made and signed, and how to check one before you run it |
| [decisions/](decisions/) | Records of security choices: releases from reviewed tags, portal access, upgrades by restart |

## About the project

| Page | What it covers |
| --- | --- |
| [../SECURITY.md](../SECURITY.md) | What smpldoc will never do, how to verify a release, how to report a problem |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | How to help, the checks, and the brand rules |
| [../CHANGELOG.md](../CHANGELOG.md) | What changed, release by release |
