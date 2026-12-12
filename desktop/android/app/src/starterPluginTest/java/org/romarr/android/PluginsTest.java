package org.romarr.android;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import android.content.Context;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;
import static org.junit.Assert.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Iterator;
import java.util.List;

/**
 * ROM Hub plugins on a device: the starter pack installs from Settings the way
 * an operator does it (no git on a phone, so each release comes from its
 * forge's archive), and every installed plugin answers the host's handshake
 * on a thread of the app's own Python, with each capability importable.
 */
@RunWith(AndroidJUnit4.class)
public class PluginsTest {
 private static final List<String> STARTER =
  Arrays.asList("archive-org", "homebrew", "libretro-content", "scummvm-freeware", "universal-db");
 private static final List<String> INSTALLED = Arrays.asList("installed", "present", "offered", "repaired");

 private static String readAll(InputStream in) throws IOException {
  ByteArrayOutputStream out = new ByteArrayOutputStream(); byte[] buffer = new byte[4096]; int n;
  while ((n = in.read(buffer)) != -1) out.write(buffer, 0, n);
  return out.toString("UTF-8");
 }

 @Test public void starterPluginsInstallAndStartInsideTheApp() throws Exception {
  Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
  PyObject proofModule = Python.getInstance().getModule("android_plugin_proof");
  PyObject backend = Python.getInstance().getModule("android_backend");
  String base = backend.callAttr("start", c.getFilesDir().getAbsolutePath()).toString();
  String cookie = backend.callAttr("session_cookie").toString().split(";", 2)[0];

  HttpURLConnection pack = (HttpURLConnection) new URL(base + "/api/v1/hub/starter-pack").openConnection();
  pack.setRequestMethod("POST"); pack.setDoOutput(true);
  pack.setConnectTimeout(10000); pack.setReadTimeout(600000);
  pack.setRequestProperty("Content-Type", "application/json");
  pack.setRequestProperty("Cookie", cookie);
  try (OutputStream out = pack.getOutputStream()) { out.write("{}".getBytes(StandardCharsets.UTF_8)); }
  int status = pack.getResponseCode();
  String body = readAll(status < 400 ? pack.getInputStream() : pack.getErrorStream());
  android.util.Log.i("ROMarrPlugins", "starter pack: " + body);
  assertEquals("starter pack HTTP status: " + body, 200, status);
  JSONObject results = new JSONObject(body).getJSONObject("results");
  for (String slug : STARTER)
   assertTrue(slug + " installs: " + results.optString(slug), INSTALLED.contains(results.optString(slug)));

  String proof = proofModule.callAttr("plugin_handshakes").toString();
  android.util.Log.i("ROMarrPlugins", "handshakes: " + proof);
  JSONObject plugins = new JSONObject(proof);
  for (String slug : STARTER) assertTrue(slug + " is installed", plugins.has(slug));
  Iterator<String> slugs = plugins.keys();
  while (slugs.hasNext()) {
   String slug = slugs.next();
   JSONObject row = plugins.getJSONObject(slug);
   assertTrue(slug + " answers the handshake: " + row.optString("error"), row.getBoolean("started"));
   assertFalse(slug + " is reported unconfined, as it is", row.getBoolean("sandboxed"));
   JSONObject capabilities = row.getJSONObject("capabilities");
   assertTrue(slug + " names a capability", capabilities.length() > 0);
   Iterator<String> names = capabilities.keys();
   while (names.hasNext()) {
    String name = names.next();
    assertEquals(slug + " " + name + " loads", "ok", capabilities.getString(name));
   }
  }
 }
}
