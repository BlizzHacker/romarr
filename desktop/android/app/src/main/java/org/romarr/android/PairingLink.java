package org.romarr.android;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.regex.Pattern;

/** A shareable address hint only; never authenticates a device. */
final class PairingLink {
 private static final String PREFIX = "romarr://pair?server=";
 private static final Pattern ENCODED = Pattern.compile("(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2}){1,768}");
 private static final Pattern HOST = Pattern.compile(
  "(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?");
 private PairingLink() {}

 static String origin(String invitation) {
  if (invitation == null || invitation.length() > 800 || !invitation.startsWith(PREFIX)) {
   throw new IllegalArgumentException("Invalid ROMarr pairing invitation");
  }
  String encoded = invitation.substring(PREFIX.length());
  if (!ENCODED.matcher(encoded).matches()) {
   throw new IllegalArgumentException("Invalid ROMarr pairing invitation");
  }
  try {
   URI uri = new URI(URLDecoder.decode(encoded, StandardCharsets.UTF_8.name()));
   String path = uri.getRawPath();
   String host = uri.getHost();
   int port = uri.getPort();
   if (!"https".equalsIgnoreCase(uri.getScheme()) || host == null || uri.getRawUserInfo() != null
       || uri.getRawQuery() != null || uri.getRawFragment() != null
       || (path != null && !path.isEmpty() && !path.equals("/"))
       || uri.getRawAuthority().endsWith(":") || port == 0 || port > 65535) throw new IllegalArgumentException();
   host = host.toLowerCase(Locale.ROOT);
   if (!HOST.matcher(host).matches() || host.equals("localhost")
       || host.endsWith(".localhost") || host.startsWith("127.")) throw new IllegalArgumentException();
   return new URI("https", null, host, port == 443 ? -1 : port, null, null, null).toString();
  } catch (Exception invalid) {
   throw new IllegalArgumentException("Invitation must contain only an HTTPS server origin");
  }
 }
}
