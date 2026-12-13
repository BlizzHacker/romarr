using Windows.Devices.Enumeration;

namespace ROMarr.Desktop;

/// <summary>Uses the Windows DNS-SD provider, never an in-process multicast packet parser.</summary>
internal static class LanServerDiscovery
{
    const string Selector = "System.Devices.AepService.ProtocolId:=\"{4526e8c1-8aac-4153-9b16-55e86ada0e54}\" AND "
        + "System.Devices.Dnssd.Domain:=\"local\" AND System.Devices.Dnssd.ServiceName:=\"_romarr._tcp\"";
    const string Addresses = "System.Devices.IpAddress";
    const string Port = "System.Devices.Dnssd.PortNumber";
    const string Text = "System.Devices.Dnssd.TextAttributes";

    /// <summary>Runs one bounded Windows DNS-SD enumeration; makes no application requests.</summary>
    internal static async Task<string[]> BrowseAsync(CancellationToken cancellationToken)
    {
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        deadline.CancelAfter(TimeSpan.FromSeconds(8));
        var query = DeviceInformation.FindAllAsync(Selector, new[] { Addresses, Port, Text },
            DeviceInformationKind.AssociationEndpointService);
        var devices = await query.AsTask(deadline.Token).WaitAsync(deadline.Token).ConfigureAwait(false);
        return LanServerSuggestions.Collect(devices.Take(64).Select(device =>
        {
            var properties = device.Properties;
            properties.TryGetValue(Addresses, out var addresses);
            properties.TryGetValue(Port, out var port);
            properties.TryGetValue(Text, out var attributes);
            return new LanServerSuggestions.Record(addresses as string[], port is ushort number ? number : 0,
                attributes as string[]);
        }));
    }
}
