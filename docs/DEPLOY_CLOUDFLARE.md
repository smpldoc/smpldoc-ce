# Use smpldoc with Cloudflare

**Status: guide.** Cloudflare can do three jobs around smpldoc: take in your mail, hold your data, and
put the portal on your own domain without opening a port. The container itself still runs on a machine
with Docker ([SELF_HOST.md](SELF_HOST.md)), on Kubernetes ([DEPLOY_KUBERNETES.md](DEPLOY_KUBERNETES.md))
or on AWS ([DEPLOY_AWS.md](DEPLOY_AWS.md)). Running the engine itself on Cloudflare is not supported: see
[the last section](#why-the-container-does-not-run-on-cloudflare).

| Job | On Cloudflare | Needed? |
|---|---|---|
| Take in mail | A relay. The hosted one at `relay.smpldoc.com` runs on Cloudflare Email Routing; the container pulls from it ([RELAY_PROTOCOL.md](RELAY_PROTOCOL.md)) | Yes, unless you use Amazon SES |
| Hold the journal, originals and bundles | An R2 bucket (`SMPLDOC_STORAGE=s3`) | Optional. Without it they stay on the data volume |
| Open the portal on your domain | Cloudflare Tunnel, with Cloudflare Access in front | Optional. Without it the portal answers on the machine only |

Each part is independent: use one, two or all three.

## 1. Mail: link to the relay

Follow [SELF_HOST.md](SELF_HOST.md) steps 1 to 4. The relay is already on Cloudflare, so there is nothing
to set up in your own Cloudflare account for mail. The container only makes outbound HTTPS calls to the
relay: no inbound port, no MX record of your own.

## 2. Storage: an R2 bucket

With bucket storage the journal, the original documents and the bundles live in R2, so a new machine can
rebuild everything from the bucket ([DURABILITY.md](DURABILITY.md), [RECOVERY.md](RECOVERY.md)). The
database itself always stays on the data volume and is rebuilt from the journal when needed.

1. In the Cloudflare dashboard, **R2 → Create bucket**, for example `smpldoc`.
2. **R2 → Manage API tokens → Create API token**: permission **Object Read & Write**, limited to that one
   bucket. Note the Access Key ID, the Secret Access Key and your account id.
3. Put the key in a file the container's user alone can read, and add the settings, exactly as
   [CONFIG.md](CONFIG.md) shows under "A key file for an R2 token":

   ```bash
   printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n' "$KEY_ID" "$SECRET" > r2_credentials
   sudo chown 10001 r2_credentials && sudo chmod 400 r2_credentials
   ```

   ```yaml
   services:
     smpldoc:
       environment:
         SMPLDOC_STORAGE: s3
         SMPLDOC_STORAGE_BUCKET: smpldoc
         SMPLDOC_STORAGE_REGION: auto
         SMPLDOC_STORAGE_ENDPOINT: https://<account id>.r2.cloudflarestorage.com
         AWS_SHARED_CREDENTIALS_FILE: /run/secrets/r2_credentials
       secrets: [r2_credentials]
   secrets:
     r2_credentials:
       file: ./r2_credentials
   ```

   With 0.1.3, use `SMPLDOC_STORAGE_REGION: us-east-1` instead, which R2 reads as `auto`.
4. Already running with folder storage? Move the data across with the steps in [RECOVERY.md](RECOVERY.md)
   instead of starting empty.
5. Check it: `docker compose run --rm smpldoc preflight` reads the bucket and says what it found.

R2 does not keep old versions of an object the way S3 versioning does. The container never overwrites a
journal event (every write is create-only), but a person deleting files from the bucket by mistake is
not undone. Keep a second copy as [RECOVERY.md](RECOVERY.md) describes, and keep the R2 token limited to
this one bucket.

## 3. The portal on your domain: Cloudflare Tunnel and Access

A tunnel connects outward from your machine to Cloudflare, so the portal gets an `https` address on your
domain with no open port and no certificate to manage. Access then asks for a sign-in at Cloudflare
before anyone reaches the portal's own sign-in.

1. Your domain must use Cloudflare DNS.
2. In **Zero Trust → Networks → Tunnels**, create a tunnel of type **Cloudflared**. Copy its token: it is
   a secret, like a password.
3. Add a **public hostname** to the tunnel, for example `docs.example.com`, with service
   `http://smpldoc:8080`.
4. In **Zero Trust → Access → Applications**, add a self-hosted application for `docs.example.com`, with a
   policy that allows only your people (their email addresses, or your company's sign-in).
5. Add the tunnel to `compose.yaml` and open the portal for that address only:

   ```yaml
   services:
     smpldoc:
       environment:
         SMPLDOC_PORTAL: public
         SMPLDOC_PUBLIC_URL: https://docs.example.com
     tunnel:
       image: cloudflare/cloudflared:<version>@sha256:<digest>   # pin it by digest, like the smpldoc image
       command: tunnel --no-autoupdate run
       environment:
         TUNNEL_TOKEN: ${TUNNEL_TOKEN:?put the tunnel token in .env}
       read_only: true
       cap_drop: [ALL]
       security_opt: ["no-new-privileges:true"]
       restart: unless-stopped
   ```

   Put `TUNNEL_TOKEN=...` in `.env` (`chmod 600 .env`, never committed). Remove the `ports:` line from
   the `smpldoc` service if nothing on the machine itself needs the portal: the tunnel reaches it inside
   the compose network.
6. `docker compose up -d`, then open `https://docs.example.com`. Cloudflare asks who you are first, then
   the portal shows its own sign-in.

In `public` mode the portal answers only requests for `SMPLDOC_PUBLIC_URL`'s host, its cookies are
`Secure`, and it sends HSTS ([decision 0003](decisions/0003-portal-access.md)). The health pages answer
on the same address; Access protects them too, so point any outside monitor at the machine itself or
give it an Access service token.

## Why the container does not run on Cloudflare

The engine is a long-running loop that collects mail on a schedule, reads documents with Poppler and
Tesseract, keeps a database on a disk, and is restarted by its platform if it stops
([RESILIENCE.md](RESILIENCE.md)). Cloudflare Workers are short request handlers with no such programs
and no disk. Cloudflare Containers start on request and keep no disk between starts. smpldoc could run
there only with R2 for everything and a rebuild of the database at each start, and only on a paid plan;
it is not tested there, so it is not supported. A small machine with Docker is the simple, tested way.
