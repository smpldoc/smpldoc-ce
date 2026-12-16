# Documentation

Every page, grouped by what you are trying to do. Each page starts with what it covers and how
finished that part is.

## Run it

| Page | What it covers |
| --- | --- |
| [SELF_HOST.md](SELF_HOST.md) | Run it on one machine with Docker: build, link to a relay, start, see jobs |
| [DEPLOY_KUBERNETES.md](DEPLOY_KUBERNETES.md) | Run it on Kubernetes: one locked-down pod, the `restricted` Pod Security Standard, no inbound traffic |
| [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md) | Use Cloudflare around it: mail through the relay, storage in R2, the portal on your domain through Cloudflare Tunnel and Access |
| [DEPLOY_AWS.md](DEPLOY_AWS.md) | Deploy on AWS: SES, a private bucket, one machine, no stored keys |
| [CONFIG.md](CONFIG.md) | Every setting, its default and what it means |
| [IDENTITY.md](IDENTITY.md) | How the container proves who it is to buckets and services, the exact access policies, and where its keys live |
| [ROUTING.md](ROUTING.md) | The life of a job, rules, forward targets and the commands that manage them |
| [RECOVERY.md](RECOVERY.md) | Back up, recover from a failure, and move to another machine or another cloud from a copy of your storage |
| [UPGRADES.md](UPGRADES.md) | Move to a new release and back: check it, switch, roll back, and what is being built to make it safer |
| [LOGGING.md](LOGGING.md) | The log: engine, ui and lifecycle lanes, one trace per job, and what a line never holds |
| [ERRORS.md](ERRORS.md) | Every error code in the log: what happened and what to do |
| [INTEGRATIONS.md](INTEGRATIONS.md) | Send a job to a webhook (n8n, Zapier, Make, your own API), wait for the answer and keep it |
| [PLUGINS.md](PLUGINS.md) | Plugins: typed setups the container checks, tests and runs apart from everything else. First kind: watch a bucket folder and make a job of each new file |
| [SCALING.md](SCALING.md) | How much one container takes: the `load` command, batching or queue processing, and the plan for workers |
| [RESILIENCE.md](RESILIENCE.md) | What runs inside the container, what restarts what, and how it recovers from too-large mail, a job that keeps breaking, a hang, and work that stops moving |
| [MONITORING.md](MONITORING.md) | Health per part at `/health`, and watching it from Prometheus or Grafana: when mail was last collected, and alerts when it stops |
| [AI_SETUP.md](AI_SETUP.md) | For an AI assistant helping someone set it up: the steps, the commands and the safety rules |

## Build on it

| Page | What it covers |
| --- | --- |
| [BUNDLE_FORMAT.md](BUNDLE_FORMAT.md) | The document bundle: files, schemas, versions |
| [RELAY_PROTOCOL.md](RELAY_PROTOCOL.md) | How the container pulls mail from a relay, so anyone can run one |

## How it is made

| Page | What it covers |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | The container, its ports and adapters, and where code goes |
| [DURABILITY.md](DURABILITY.md) | The journal: every change logged first, rebuild, rewind and process again |
| [FEATURES.md](FEATURES.md) | One row per feature, with its status and tests; each feature's version is in `smpldoc/features.json` |
| [ROADMAP.md](ROADMAP.md) | What comes next, in order |
| [RELEASES.md](RELEASES.md) | How a release is made and signed, and how to check one before you run it |
| [decisions/](decisions/) | Short records of decisions: versions, how releases are made, portal access, upgrades, feature versions, how the image is built |
| [DESIGN.md](DESIGN.md) | How the portal looks, and the brand: icon, logo and wordmark |

## About the project

| Page | What it covers |
| --- | --- |
| [../SECURITY.md](../SECURITY.md) | What smpldoc will never do, how to verify a release, how to report a problem |
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | How to help |
| [../CHANGELOG.md](../CHANGELOG.md) | What changed, release by release |
