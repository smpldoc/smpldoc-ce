# Identity and secrets

How the container proves who it is to the things it reaches, how little access to give it, and where
its keys live. **Status: everything above "Not built yet" works in this version.**

The container calls out only to what you set up: the relay, your bucket, your mail server and your
webhooks. Nothing calls in. Each of those needs to know it is your container calling, and the rule is
the same everywhere:

> Let your cloud vouch for the container where it can. Where it cannot, give it one narrow key, in a file.

## The baseline

Every install should meet these, whatever it runs on:

1. **One identity per container.** Its own role or its own key. Never your own login, never an
   account-wide admin key, never one key shared by two installs.
2. **One bucket, and only what smpldoc does there.** The policies below are the whole list.
3. **No key where a role exists.** On AWS, use the task role or instance role: then no key is stored
   anywhere.
4. **A key, when one is needed, comes from a file.** A Docker or Kubernetes secret, or your platform
   filling the setting from its own secret manager. Plain environment variables are for a trial on your
   own machine.
5. **To change a key, replace the file and restart the container.** Give keys an expiry where the
   service offers one.
6. **smpldoc.com never holds a cloud key.** The project never asks for one, and nothing of ours
   reaches into your cloud account.

**Why not keep keys inside the container?** The image is public and signed, so a key built into it is
anyone's. A key the app locked away for itself would need another key to open it, which only moves the
problem. So keys stay in your platform's secret store, and the container reads them when it starts. The
one secret the container keeps itself is the relay token: `link` saves it at `<data dir>/relay_token`,
readable only by the container's user, and never prints it.

## What each connection uses

| Connection | Best | Otherwise | Settings |
|---|---|---|---|
| The relay | The token `link` saves | A token in a file | `SMPLDOC_RELAY_TOKEN_FILE` |
| AWS S3 (mail in or storage), container on AWS | ECS task role, or EC2 instance role (IMDSv2) | none needed | none |
| AWS S3 from outside AWS | A key file for an IAM user with the policy below | env keys, for a trial | `AWS_SHARED_CREDENTIALS_FILE`, `AWS_PROFILE` |
| Cloudflare R2, MinIO | A key file for a token limited to one bucket | env keys, for a trial | `AWS_SHARED_CREDENTIALS_FILE`, `SMPLDOC_STORAGE_ENDPOINT` |
| Your SMTP server | The password in a file | `SMPLDOC_SMTP_PASSWORD`, for a trial | `SMPLDOC_SMTP_PASSWORD_FILE` |
| Webhooks | The signing secret in a file | `SMPLDOC_HOOK_SECRET`, for a trial | `SMPLDOC_HOOK_SECRET_FILE` |

AWS credentials are looked for in this order: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (with
`AWS_SESSION_TOKEN`), then `AWS_SHARED_CREDENTIALS_FILE`, then an ECS task role
(`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI`), then an EC2 instance role. A key file holds static keys
only: a profile that would run a command, assume a role or sign in is refused, and `~/.aws` is never
read unless you name it. Every setting: [CONFIG.md](CONFIG.md).

## Access policies

Replace `YOUR-BUCKET` with your bucket and, for storage, `smpldoc/` with your `SMPLDOC_STORAGE_PREFIX`.
Use the bucket for nothing else, or at least keep the prefix for smpldoc only.

### Storage (`SMPLDOC_STORAGE=s3`)

List, read and write under the prefix. Storage never deletes, so the policy grants no delete. Turn
versioning on for the bucket ([DURABILITY.md](DURABILITY.md)).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListOwnPrefix",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::YOUR-BUCKET",
      "Condition": { "StringLike": { "s3:prefix": ["smpldoc/", "smpldoc/*"] } }
    },
    {
      "Sid": "ReadAndWriteOwnPrefix",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::YOUR-BUCKET/smpldoc/*"
    }
  ]
}
```

### Mail in (`SMPLDOC_MAIL_SOURCE=s3`)

The same policy the AWS template (`deploy/aws/mail-intake.yaml`) makes for you. Collecting mail moves
it from `inbox/` to `processed/` (or `quarantine/`); a move is a copy and then a delete, so `inbox/`
needs delete and nothing else does.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListInbox",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::YOUR-BUCKET",
      "Condition": { "StringLike": { "s3:prefix": ["inbox/", "inbox/*"] } }
    },
    {
      "Sid": "ReadAndRemoveFromInbox",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::YOUR-BUCKET/inbox/*"
    },
    {
      "Sid": "MoveToProcessedOrQuarantine",
      "Effect": "Allow",
      "Action": "s3:PutObject",
      "Resource": ["arn:aws:s3:::YOUR-BUCKET/processed/*", "arn:aws:s3:::YOUR-BUCKET/quarantine/*"]
    }
  ]
}
```

With both on one bucket, attach both policies.

## Set it up

### AWS, container on AWS: a role, no key

Use [DEPLOY_AWS.md](DEPLOY_AWS.md). Its template makes the mail-in policy and both an EC2 instance
profile and an ECS task role that use it. On EC2, require IMDSv2 tokens and allow two hops so the
container can reach the role:

```bash
aws ec2 modify-instance-metadata-options --instance-id i-0123456789abcdef0 \
  --http-tokens required --http-put-response-hop-limit 2
```

For storage, `deploy/aws/storage.yaml` makes a private, versioned bucket with exactly the storage policy
above, and its own instance profile and task role. Or attach its `PolicyArn` output to the role you
already have. Steps: [DEPLOY_AWS.md](DEPLOY_AWS.md#keeping-the-container-replaceable-optional).

### Cloudflare R2: a token for one bucket

1. Make a bucket for smpldoc only. R2 tokens are limited per bucket, not per prefix.
2. In the Cloudflare dashboard: **R2** → **Manage API tokens** → **Create API token**. Permission
   **Object Read & Write**, **Apply to specific buckets only** with that bucket, and a TTL if you
   want the key to expire.
3. Keep the **Access Key ID** and **Secret Access Key** it shows once, and your account's S3 endpoint
   `https://<account id>.r2.cloudflarestorage.com`.
4. Put the keys in a key file and give it to the container as a secret (below). Settings:

```bash
SMPLDOC_STORAGE=s3
SMPLDOC_STORAGE_BUCKET=your-bucket
SMPLDOC_STORAGE_REGION=auto             # R2's region; us-east-1 also works
SMPLDOC_STORAGE_ENDPOINT=https://<account id>.r2.cloudflarestorage.com
AWS_SHARED_CREDENTIALS_FILE=/run/secrets/s3_credentials
```

### MinIO: a user with the storage policy

Save the storage policy above as `smpldoc-storage.json` (MinIO reads the same policy language), then:

```bash
mc admin user add myminio smpldoc "$(openssl rand -hex 24)"     # note the secret it was given
mc admin policy create myminio smpldoc-storage smpldoc-storage.json
mc admin policy attach myminio smpldoc-storage --user smpldoc
```

The key file holds `smpldoc` as the key ID and that secret.

### AWS from outside AWS: an IAM user

Make an IAM user for this container only, attach the policy for each use, create one access key and put
it in a key file. Rotate it on a schedule: create a second key, replace the file, restart, delete the
old key. A role is better whenever the container can run on AWS.

## Give the container its secrets

### The key file

```ini
[default]
aws_access_key_id = <key id>
aws_secret_access_key = <secret>
```

`AWS_PROFILE` picks another profile from the same file. Never commit it.

### Docker Compose

A secret is a file on the machine that only the container's user (10001) can read:

```bash
sudo chown 10001 s3_credentials smtp_password && chmod 400 s3_credentials smtp_password
```

```yaml
services:
  smpldoc:
    environment:
      AWS_SHARED_CREDENTIALS_FILE: /run/secrets/s3_credentials
      SMPLDOC_SMTP_PASSWORD_FILE: /run/secrets/smtp_password
    secrets: [s3_credentials, smtp_password]
secrets:
  s3_credentials:
    file: ./s3_credentials
  smtp_password:
    file: ./smtp_password
```

### Kubernetes

```bash
kubectl create secret generic smpldoc-secrets \
  --from-file=s3_credentials=./s3_credentials --from-file=smtp_password=./smtp_password
```

```yaml
      containers:
        - name: smpldoc
          env:
            - { name: AWS_SHARED_CREDENTIALS_FILE, value: /run/secrets/smpldoc/s3_credentials }
            - { name: SMPLDOC_SMTP_PASSWORD_FILE, value: /run/secrets/smpldoc/smtp_password }
          volumeMounts:
            - { name: secrets, mountPath: /run/secrets/smpldoc, readOnly: true }
      securityContext: { fsGroup: 10001 }
      volumes:
        - name: secrets
          secret: { secretName: smpldoc-secrets, defaultMode: 0440 }
```

### ECS

Use the task role for S3. For the other secrets, the task definition fills the plain setting from
Secrets Manager or Parameter Store, and the secret never appears in the task definition. In the
container definition:

```json
{
  "name": "smpldoc",
  "secrets": [
    { "name": "SMPLDOC_SMTP_PASSWORD", "valueFrom": "arn:aws:secretsmanager:eu-west-1:123456789012:secret:smpldoc/smtp" }
  ]
}
```

The task's execution role needs `secretsmanager:GetSecretValue` on that secret; the container's own
task role does not.

### Check it

```bash
docker compose run --rm smpldoc check-config   # validates the SMPLDOC_ settings and reads their _FILE secrets
docker compose run --rm smpldoc status         # what is set up and the next step
```

`check-config` does not read AWS keys. A missing, unreadable or wrongly shaped key file makes every S3
call fail with an error that names `AWS_SHARED_CREDENTIALS_FILE` and never quotes the file; it never
falls back to a role.

## Not built yet

Planned, none of it working today ([ROADMAP.md](ROADMAP.md)):

- **Azure Blob Storage with a managed identity**, so no key is needed on Azure, with an Azure deploy
  guide.
- **Google Cloud Storage** with an attached service account, if people ask for it.
- **Guided storage setup at smpldoc.com**: pick a cloud and a bucket name, get a one-click template
  that you run in your own account, signed in as yourself.
- **OIDC workload identity** (short-lived tokens without a key) for people who run the container on
  Kubernetes.
- **An API-key header for webhooks**, read from a file like the signing secret.
