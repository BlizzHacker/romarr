using System.Net;
using System.Net.Sockets;

namespace ROMarr.Desktop;

/// <summary>Converts untrusted DNS-SD metadata into strictly validated address suggestions.</summary>
internal static class LanServerSuggestions
{
    internal record Record(string[]? Addresses, int Port, string[]? Attributes);

    /// <summary>Accepts only the server's advertised root path and one canonical RFC1918 address.</summary>
    internal static string[] Collect(IEnumerable<Record> records)
    {
        var result = new HashSet<string>(StringComparer.Ordinal);
        foreach (var record in records.Take(64))
        {
            if (record.Addresses is not [var address] || record.Port is < 1 or > 65535 ||
                record.Attributes is not { Length: 2 } attributes || !attributes.Contains("path=/"))
                continue;
            var scheme = attributes.Contains("scheme=https") ? "https"
                : attributes.Contains("scheme=http") ? "http" : null;
            if (scheme is null || !IPAddress.TryParse(address, out var ip) ||
                ip.AddressFamily != AddressFamily.InterNetwork || ip.ToString() != address) continue;
            var octets = ip.GetAddressBytes();
            if (!(octets[0] == 10 || (octets[0] == 172 && octets[1] is >= 16 and <= 31) ||
                (octets[0] == 192 && octets[1] == 168))) continue;
            result.Add(RemoteServerUri.Normalize(new UriBuilder(scheme, address, record.Port).Uri.AbsoluteUri));
        }
        return result.Order(StringComparer.Ordinal).Take(12).ToArray();
    }
}
