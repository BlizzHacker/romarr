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

On Homarr 2.x with Custom Widgets v2, import the
[ROMarr widget definition](../contrib/dashboard/homarr-romarr-widget.json)
from **Management → Custom Widgets → Import**.

1. In Import Review, replace the example **Base URL** with the origin of your
   ROMarr server, such as `https://romarr.example.com`. The Homarr server must
   be able to reach it. Do not include the API path or an API key in that URL.
2. Enter the ROMarr key in the **API key or token** field. The definition sends
   it in the `X-Api-Key` header as a Homarr source secret. The JSON itself
   contains no credentials. Review the single `GET` request and **View**
   permission, then import the widget.
3. Edit the imported definition and choose **Test and preview**. Add the
   **Custom API** widget to your board, select **ROMarr overview**, and use a
   refresh interval of 60 seconds or longer. Keep the board private if the
   counts should not be visible to anonymous visitors.

The widget displays the four counts and the last import time. If the server
can't be reached or the key is invalid, it displays **ROMarr counts
unavailable**. Update a changed key under **Configure sources**, not by
editing or exporting the JSON. This uses a custom widget and does not
require a Homarr integration or Workshop account.

Verified with Homarr v2.16.0 against an isolated ROMarr fixture. Homarr
rendered the counts with a valid key and the fallback after ROMarr returned
HTTP 401. Homarr's exported definition did not contain the source key.
