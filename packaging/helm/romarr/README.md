# ROMarr Helm chart

Installs ROMarr on Kubernetes: one pod, a Service on port 6868, a
PersistentVolumeClaim for `/config`, and optional mounts for your game library
and your download client's completed folder.

Each release publishes the chart to GHCR as an OCI chart:

```sh
helm install romarr oci://ghcr.io/blizzhacker/charts/romarr \
  --set persistence.library.enabled=true \
  --set persistence.library.existingClaim=games
```

From a checkout of this repository:

```sh
helm install romarr ./packaging/helm/romarr \
  --set persistence.library.enabled=true \
  --set persistence.library.existingClaim=games \
  --set persistence.downloads.enabled=true \
  --set persistence.downloads.existingClaim=downloads
```

Then `kubectl port-forward svc/romarr 6868:6868` and open
http://127.0.0.1:6868/, or set `ingress.enabled=true` with your host.

## What to know

- **One replica.** ROMarr keeps its state in `/config`, so the Deployment runs
  one pod with the `Recreate` strategy. Do not scale it up.
- **`/config` survives uninstall.** The claim the chart creates carries
  `helm.sh/resource-policy: keep`. Delete it yourself to start over.
- **Downloads at the client's path.** Mount the completed-downloads folder at
  the same path your download client reports, or add a remote path mapping
  under Settings → Download Clients.
- **Running without root.** By default the entrypoint starts as root only to
  chown `/config`, then drops to `PUID`/`PGID`. To run as a fixed user
  instead, set `podSecurityContext.runAsUser`, `runAsGroup` and `fsGroup`;
  `PUID`/`PGID` are then ignored.
- **Secrets.** Pass an API key or other secrets with `envFrom` and an
  existing Secret rather than in `values.yaml`.

| Value | Default | Meaning |
|---|---|---|
| `image.tag` | the chart's `appVersion` | ROMarr release to run |
| `env` | `TZ`, `PUID`, `PGID`, `UMASK`, `LIBRARY_PATH` | container environment |
| `persistence.config.size` | `2Gi` | size of the `/config` claim |
| `persistence.library.existingClaim` | empty | claim mounted at `/roms` |
| `persistence.downloads.existingClaim` | empty | claim mounted at `/downloads` |
| `ingress.enabled` | `false` | create an Ingress |
