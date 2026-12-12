package org.romarr.android;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Handler;
import android.os.Looper;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Consumer;

/** A bounded, user-initiated browse of HTTPS ROMarr addresses on the current LAN. */
final class LanServerDiscovery implements AutoCloseable {
    private static final String SERVICE_TYPE = "_romarr._tcp.";
    private static final int MAX_SERVICES = 24;
    private final NsdManager manager;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Consumer<List<String>> completed;
    private final Set<String> seen = new HashSet<>();
    private final Set<String> addresses = new TreeSet<>();
    private final ArrayDeque<NsdServiceInfo> pending = new ArrayDeque<>();
    private final Runnable deadline = this::finish;
    private boolean running;
    private boolean resolving;
    private boolean closed;

    LanServerDiscovery(Context context, Consumer<List<String>> completed) {
        this.manager = context.getSystemService(NsdManager.class);
        this.completed = completed;
    }

    void start() {
        if (manager == null) {
            main.post(this::finish);
            return;
        }
        main.postDelayed(deadline, 5_000);
        try {
            manager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, browser);
        } catch (IllegalArgumentException | SecurityException | IllegalStateException e) {
            main.post(this::finish);
        }
    }

    private final NsdManager.DiscoveryListener browser = new NsdManager.DiscoveryListener() {
        @Override public void onDiscoveryStarted(String type) {
            main.post(() -> {
                running = true;
                if (closed) stop();
            });
        }

        @Override public void onStartDiscoveryFailed(String type, int error) {
            main.post(LanServerDiscovery.this::finish);
        }

        @Override public void onServiceFound(NsdServiceInfo service) {
            main.post(() -> {
                if (closed || !SERVICE_TYPE.equalsIgnoreCase(service.getServiceType())
                        || seen.size() >= MAX_SERVICES || !seen.add(service.getServiceName())) return;
                pending.add(service);
                resolveNext();
            });
        }

        @Override public void onServiceLost(NsdServiceInfo service) {}
        @Override public void onDiscoveryStopped(String type) {}
        @Override public void onStopDiscoveryFailed(String type, int error) {}
    };

    // Older supported Android versions allow only one pending resolution per client.
    @SuppressWarnings("deprecation")
    private void resolveNext() {
        if (closed || resolving || pending.isEmpty()) return;
        resolving = true;
        try {
            manager.resolveService(pending.remove(), new NsdManager.ResolveListener() {
                @Override public void onResolveFailed(NsdServiceInfo service, int error) {
                    main.post(() -> resolved(""));
                }

                @Override public void onServiceResolved(NsdServiceInfo service) {
                    main.post(() -> resolved(address(
                            service.getHost(), service.getPort(), service.getAttributes())));
                }
            });
        } catch (IllegalArgumentException | SecurityException | IllegalStateException e) {
            resolved("");
        }
    }

    private void resolved(String address) {
        if (closed) return;
        if (!address.isEmpty()) addresses.add(address);
        resolving = false;
        resolveNext();
    }

    static String address(InetAddress host, int port, Map<String, byte[]> attributes) {
        if (!(host instanceof Inet4Address) || !host.isSiteLocalAddress()
                || port < 1 || port > 65535
                || !Arrays.equals(attributes.get("scheme"), "https".getBytes(StandardCharsets.US_ASCII))
                || !Arrays.equals(attributes.get("path"), "/".getBytes(StandardCharsets.US_ASCII))) return "";
        return "https://" + host.getHostAddress() + (port == 443 ? "" : ":" + port);
    }

    private void finish() {
        if (closed) return;
        close();
        completed.accept(new ArrayList<>(addresses));
    }

    @Override public void close() {
        if (closed) return;
        closed = true;
        main.removeCallbacks(deadline);
        pending.clear();
        stop();
    }

    private void stop() {
        if (!running) return;
        running = false;
        try {
            manager.stopServiceDiscovery(browser);
        } catch (IllegalArgumentException | SecurityException | IllegalStateException e) {
            // The system can end a browse if the active network disappears.
        }
    }
}
