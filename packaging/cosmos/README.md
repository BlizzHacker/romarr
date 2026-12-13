# ROMarr for Cosmos Cloud

The **servapps/ROMarr** directory follows the
[official Market template layout](https://github.com/azukaar/cosmos-servapps-official/blob/master/CREATING_A_MARKET_TEMPLATE.md).
For a private trial, copy the directory into a private Cosmos Market source.
Set the library and download host paths to existing, dedicated directories
writable by UID/GID 1000. Use the same container-side completed download path as
your downloader reports or configure a remote path mapping in ROMarr.
The image does not publish a host port; the template adds an authenticated,
admin-only Cosmos route. Use a private hostname and claim ROMarr on first launch.

The exact digest and advertised amd64/arm64 architectures were verified in GHCR.
The template has not been deployed on a Cosmos instance or submitted upstream.
