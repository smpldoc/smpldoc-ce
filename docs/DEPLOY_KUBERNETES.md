# Run it on Kubernetes

How to run smpldoc-ce as one locked-down pod on a Kubernetes cluster you control: EKS, AKS, GKE, an
on-premises cluster, or the Kubernetes built into Docker Desktop. Mail comes in through a relay, the same
as [SELF_HOST.md](SELF_HOST.md). The files are in [`deploy/kubernetes/`](../deploy/kubernetes/).

**How finished this is:** built and tested. Every pull request applies this example to a throwaway
cluster that enforces the `restricted` Pod Security Standard, and checks that the pod starts, runs as
the app's own user on a read-only filesystem, answers through `kubectl port-forward`, and keeps its data
when the pod is replaced (the `kubernetes` job in `_auto:deploy`). It has not yet been run on a managed
cloud cluster by the project.

## What you get

| Resource | What it does |
|---|---|
| `Namespace` `smpldoc` | Enforces the `restricted` Pod Security Standard, so the cluster refuses any pod that is not locked down |
| `ServiceAccount` | No Kubernetes API token in the pod: the app never calls the API |
| `PersistentVolumeClaim` (5 Gi, `ReadWriteOnce`) | Jobs, documents, the journal and the relay token |
| `Deployment` (one pod, `Recreate`) | No service-link variables (`enableServiceLinks: false`: Kubernetes would otherwise add `SMPLDOC_SERVICE_HOST` and similar, which the app refuses as unknown settings). Non-root user 10001, read-only root filesystem, all Linux capabilities dropped, no privilege escalation, the runtime's default seccomp profile, 512 MiB memory limit, a 16 MiB in-memory `/tmp`, health probes, 60 seconds to finish a step when stopped |
| `Service` (`ClusterIP`) | Inside the cluster only. Nothing is published outside it |
| `NetworkPolicy` | Nothing may connect in. Out: DNS and HTTPS only (the relay, S3, a webhook) |

There is always exactly one pod: one journal on one volume must never have two writers, so an upgrade
stops the old pod before it starts the new one. For more throughput, see [SCALING.md](SCALING.md).

## 1. Name your relay

Edit `deploy/kubernetes/kustomization.yaml` and set `SMPLDOC_RELAY_URL` to your relay's https address
(`https://relay.smpldoc.com` for the hosted relay). Any other setting from [CONFIG.md](CONFIG.md) goes in
the same list. Unknown `SMPLDOC_*` names stop the app, so a typo fails loudly.

## 2. Check the image

`kustomization.yaml` names the signed release by digest, the same digest as `compose.yaml`. Check its
signature as in [SELF_HOST.md step 2](SELF_HOST.md#2-check-the-image-and-pull-it). If your cluster runs an
admission policy such as Kyverno or Sigstore's policy-controller, require that signature there: the
identity is the release workflow, `^https://github.com/smpldoc/smpldoc-ce/.github/workflows/release.yml@refs/tags/v`,
issued by `https://token.actions.githubusercontent.com`.

## 3. Apply it and link to your relay

```bash
kubectl apply -k deploy/kubernetes
kubectl -n smpldoc logs deploy/smpldoc -c link -f
```

The pod's first step, `link`, prints a short code such as `KQ7F-M2XD`. Type it on the relay's page within
10 minutes. The token is saved on the volume and the app starts. If the code runs out, the step starts
again with a new one. Once a token is saved, `link` does nothing, so a restart never cuts off a working
token.

To manage the token yourself instead (for example from a secret store with the External Secrets
Operator), mount it as a file and set `SMPLDOC_RELAY_TOKEN_FILE` to its path. `link` then does nothing.

## 4. Open the portal

```bash
kubectl -n smpldoc exec deploy/smpldoc -- python -m smpldoc setup
kubectl -n smpldoc port-forward svc/smpldoc 8080:8080
```

Open `http://localhost:8080/setup` and enter the one-time code. `port-forward` gives your browser a
`localhost` address, which is what the default `SMPLDOC_PORTAL=local` answers. Every command from
[SELF_HOST.md](SELF_HOST.md) works the same way after `kubectl -n smpldoc exec deploy/smpldoc -- python -m smpldoc`.

To serve the portal on a real domain:

1. Put an Ingress with an https certificate in front of the `smpldoc` Service.
2. Set `SMPLDOC_PORTAL=public` and `SMPLDOC_PUBLIC_URL=https://docs.example.com` in `kustomization.yaml`.
3. Add an `ingress:` rule to the NetworkPolicy that allows your ingress controller's namespace.

Consider an access proxy or your VPN in front as well ([SECURITY.md](../SECURITY.md#design-limits-you-should-know)).

## Keep it running

- **Upgrades:** follow [UPGRADES.md](UPGRADES.md). Put the new digest in `kustomization.yaml`
  instead of `compose.yaml`, run `preflight` with `kubectl -n smpldoc exec`, then `kubectl apply -k deploy/kubernetes`.
- **Backups:** snapshot the `smpldoc-data` volume, or keep the journal and documents in a bucket
  (`SMPLDOC_STORAGE=s3` in [CONFIG.md](CONFIG.md)) so the volume holds nothing you need.
- **Logs:** one JSON line per event on standard error ([LOGGING.md](LOGGING.md)). Your cluster's log
  collector picks them up.
- **Monitoring:** set `SMPLDOC_METRICS=on` and scrape `/metrics` from inside the cluster
  ([MONITORING.md](MONITORING.md)). Both probes use `/healthz` on purpose: `/readyz` turns 503 while the
  relay is unreachable, and a relay outage should raise an alert, not take the portal away. If you do, allow your Prometheus namespace in the NetworkPolicy.
- **Forwarding by SMTP:** add your server's port (587 or 465) to the NetworkPolicy's egress.
- **NetworkPolicy** needs a network plugin that enforces it. Most managed clusters have one. Docker
  Desktop's built-in Kubernetes does not, so the policy is ignored there.
- **Stop for good:** `kubectl delete -k deploy/kubernetes`. This deletes the volume, and every job and
  document on it, too.
