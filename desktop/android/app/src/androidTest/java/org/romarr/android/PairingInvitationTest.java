package org.romarr.android;

import android.content.Context;
import android.content.SharedPreferences;
import android.widget.EditText;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.uiautomator.By;
import androidx.test.uiautomator.BySelector;
import androidx.test.uiautomator.UiDevice;
import androidx.test.uiautomator.UiObject2;
import androidx.test.uiautomator.Until;
import org.junit.Test;
import org.junit.runner.RunWith;

import static org.junit.Assert.*;

@RunWith(AndroidJUnit4.class)
public class PairingInvitationTest {
 private static UiObject2 waitFor(UiDevice device, BySelector selector) {
  UiObject2 item=device.wait(Until.findObject(selector),10000);
  assertNotNull(item);
  return item;
 }

 @Test public void menuReviewsAndSavesAddressWithoutConnecting() {
  Context ctx=InstrumentationRegistry.getInstrumentation().getTargetContext();
  UiDevice device=UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  SharedPreferences saved=ctx.getSharedPreferences("servers",Context.MODE_PRIVATE);
  String name="Pairing fixture "+System.nanoTime();
  String origin="https://romarr.example.org:8443";
  try (ActivityScenario<MainActivity> activity=ActivityScenario.launch(MainActivity.class)) {
   assertFalse(saved.contains(name));
   waitFor(device,By.desc("ROMarr menu")).click();
   waitFor(device,By.text("Paste pairing invitation…")).click();
   waitFor(device,By.clazz(EditText.class.getName()))
       .setText("romarr://pair?server=https%3A%2F%2Fromarr.example.org%3A8443");
   waitFor(device,By.text("Review")).click();
   waitFor(device,By.textContains(origin));
   assertFalse(saved.contains(name));
   waitFor(device,By.clazz(EditText.class.getName())).setText(name);
   waitFor(device,By.text("Save address")).click();
   waitFor(device,By.textContains("Address saved."));
   assertEquals(origin,saved.getString(name,null));
   assertFalse(device.hasObject(By.textStartsWith("Server ·")));
  } finally {
   saved.edit().remove(name).commit();
  }
 }
}
