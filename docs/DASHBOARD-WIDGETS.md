# ROMarr dashboard widgets

Point your dashboard at `GET /api/v1/widget` with the `X-Api-Key` header. Find the key in **Settings → General**. The widget is read-only, but the key itself can administer ROMarr: store it in the dashboard's server-side secrets, not in the URL, a screenshot, or a shared config. Use HTTPS or an isolated container network. The URL must be reachable from the dashboard server.

The endpoint reads cached in-memory state and does not contact your library or download clients:

| Field | Meaning |
| --- | --- |
| `games` | Cached library count, or `null` until known |
| `wanted` | Entries in Wanted, including unmonitored entries |
| `queued` | Active queue rows, including work awaiting import or review |
| `failed` | Retained download and import failures in the queue |
| `last_import` | UTC timestamp of the most recent retained successful import, or `null` |

## Homepage

Set `HOMEPAGE_VAR_ROMARR_API_KEY` in Homepage's environment, then add this to `services.yaml`. Replace `http://romarr:6868` with the address the Homepage server can reach.

```yaml
- Games:
    - ROMarr:
        href: https://romarr.example.com
        widget:
          type: customapi
          url: http://romarr:6868/api/v1/widget
          method: GET
          refreshInterval: 60000
          headers:
            X-Api-Key: "{{HOMEPAGE_VAR_ROMARR_API_KEY}}"
          mappings:
            - field: games
              label: Games
            - field: wanted
              label: Wanted
            - field: queued
              label: Queued
            - field: failed
              label: Failed
```

![Homepage v2.10.0 showing the ROMarr widget with fixture counts](img/dashboard-homepage.png)

Screenshot: Homepage v2.10.0 fetched fixture counts from a running ROMarr instance.

See [Homepage's Custom API widget](https://gethomepage.dev/widgets/services/customapi/) for display options.

## Homarr

In **Management → Custom Widgets**, create a [Custom API definition](https://homarr.dev/docs/widgets/custom-api/) on a Homarr version that supports Custom JSX v2:

1. Add an HTTP source named `default` with the ROMarr base URL. Select API-key header authentication, set the header name to `X-Api-Key`, and enter the key as a source secret.
2. Add a query named `counts` using that source. Set it to `GET /api/v1/widget`, run on load, and require at least board view permission. Keep the board private if these counts should not be public.
3. Use this template and run **Test and preview**. Add the saved Custom API widget to your board with a refresh interval of 60 seconds or longer.

```jsx
<Card>
  {status.counts?.loading ? <Text>Loading ROMarr…</Text> :
    data.counts ? (
      <Stack>
        <Text>Games: {data.counts.games ?? "—"}</Text>
        <Text>Wanted: {data.counts.wanted}</Text>
        <Text>Queued: {data.counts.queued}</Text>
        <Text>Failed: {data.counts.failed}</Text>
        <Text>Last import (UTC): {data.counts.last_import ?? "None recorded"}</Text>
      </Stack>
    ) : <Text>ROMarr counts unavailable</Text>}
</Card>
```
