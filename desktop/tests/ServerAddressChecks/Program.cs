using ROMarr.Desktop;
// HTTP LAN and loopback origins are offline normalization fixtures.
var lanHttp = new UriBuilder(Uri.UriSchemeHttp, "192.168.1.20", 6868).Uri;
var loopbackHttp = new UriBuilder(Uri.UriSchemeHttp, "[::1]", 6868).Uri;
var lanOrigin = lanHttp.GetComponents(UriComponents.SchemeAndServer, UriFormat.UriEscaped);
var loopbackOrigin = loopbackHttp.GetComponents(UriComponents.SchemeAndServer, UriFormat.UriEscaped);
var good = new Dictionary<string, string>
{
    [" https://romarr.example.com/ "] = "https://romarr.example.com",
    [lanOrigin] = lanOrigin,
    [loopbackHttp.AbsoluteUri] = loopbackOrigin
};
foreach (var item in good) if (RemoteServerUri.Normalize(item.Key) != item.Value) throw new Exception("Origin normalization failed");
var bad = new[] { "javascript:alert(1)", "file:///etc/passwd", "https://user:pass@example.com", "https://example.com/?apikey=secret", "https://example.com/#queue", "https://example.com/path", "not-a-server", "" };
foreach (var input in bad) { try { RemoteServerUri.Normalize(input); } catch (ArgumentException) { continue; } throw new Exception("Accepted invalid server origin"); }
Console.WriteLine("11 native server-address checks passed");

var lan = new LanServerSuggestions.Record(["192.168.1.20"], 6868, ["scheme=http", "path=/"]);
var secured = new LanServerSuggestions.Record(["10.8.0.24"], 443, ["path=/", "scheme=https"]);
var broken = new LanServerSuggestions.Record[]
{
    lan with { Addresses = null },
    lan with { Addresses = [] },
    lan with { Addresses = ["192.168.1.20", "192.168.1.21"] },
    lan with { Addresses = ["127.0.0.1"] },
    lan with { Addresses = ["192.168.01.20"] },
    lan with { Addresses = ["8.8.8.8"] },
    lan with { Addresses = ["::ffff:192.168.1.20"] },
    lan with { Addresses = ["example.test"] },
    lan with { Addresses = ["169.254.169.254"] },
    lan with { Addresses = ["172.32.1.2"] },
    lan with { Port = 0 },
    lan with { Port = 65536 },
    lan with { Attributes = null },
    lan with { Attributes = ["scheme=http"] },
    lan with { Attributes = ["scheme=https", "scheme=http", "path=/"] },
    lan with { Attributes = ["scheme=http", "path=/?apikey=secret"] },
    lan with { Attributes = ["scheme=https://example.test", "path=/"] },
    lan with { Attributes = ["scheme=https", "path=/", "apikey=secret"] }
};
foreach (var item in broken)
    if (LanServerSuggestions.Collect([item]).Length != 0) throw new Exception("Accepted an invalid LAN advertisement");
var suggestions = LanServerSuggestions.Collect([secured, lan, secured]);
if (suggestions.Length != 2 || suggestions[1] != "https://10.8.0.24"
    || !Uri.TryCreate(suggestions[0], UriKind.Absolute, out var localOrigin)
    || localOrigin.Scheme != Uri.UriSchemeHttp || localOrigin.Host != "192.168.1.20" || localOrigin.Port != 6868
    || localOrigin.AbsolutePath != "/" || localOrigin.UserInfo.Length != 0
    || localOrigin.Query.Length != 0 || localOrigin.Fragment.Length != 0
    || suggestions[0] != localOrigin.GetLeftPart(UriPartial.Authority))
    throw new Exception("Suggestions must preserve local HTTP, normalize the origin and deduplicate");
if (LanServerSuggestions.Collect(Enumerable.Range(1, 80).Select(i => lan with { Port = i })).Length != 12
    || LanServerSuggestions.Collect(Enumerable.Repeat(broken[0], 64).Append(lan)).Length != 0)
    throw new Exception("LAN suggestions exceeded the browse processing/display limits");
Console.WriteLine("21 LAN address suggestion checks passed");
