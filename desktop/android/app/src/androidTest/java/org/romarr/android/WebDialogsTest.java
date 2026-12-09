package org.romarr.android;

import android.app.Activity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebView;
import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.uiautomator.By;
import androidx.test.uiautomator.UiDevice;
import androidx.test.uiautomator.UiObject2;
import androidx.test.uiautomator.Until;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.Test;
import org.junit.runner.RunWith;
import static org.junit.Assert.*;

/**
 * The web UI's confirm()/alert()/prompt() reach the user as native dialogs.
 * Before WebDialogs, Android dropped them and confirm() returned false, so
 * "are you sure?" buttons did nothing in the app.
 */
@RunWith(AndroidJUnit4.class)
public class WebDialogsTest {
 private static final long WAIT = 20000;

 private static WebView findWebView(View view) {
  if (view instanceof WebView) return (WebView) view;
  if (view instanceof ViewGroup) {
   ViewGroup group = (ViewGroup) view;
   for (int i = 0; i < group.getChildCount(); i++) {
    WebView found = findWebView(group.getChildAt(i));
    if (found != null) return found;
   }
  }
  return null;
 }

 /** Runs a script that opens a dialog, taps one button, and returns what the page received. */
 private static String answer(ActivityScenario<MainActivity> scenario, String script, String message, String button)
   throws Exception {
  UiDevice device = UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());
  CountDownLatch done = new CountDownLatch(1);
  AtomicReference<String> value = new AtomicReference<>();
  scenario.onActivity(activity -> {
   WebView web = findWebView(activity.getWindow().getDecorView());
   assertNotNull("MainActivity hosts a WebView", web);
   web.evaluateJavascript(script, result -> { value.set(result); done.countDown(); });
  });
  UiObject2 dialog = device.wait(Until.findObject(By.text(message)), WAIT);
  assertNotNull("a native dialog appeared for " + script, dialog);
  UiObject2 target = device.wait(Until.findObject(By.res("android:id/" + button)), WAIT);
  assertNotNull("dialog has a " + button + " button", target);
  target.click();
  assertTrue("the page got an answer", done.await(WAIT, TimeUnit.MILLISECONDS));
  return value.get();
 }

 @Test public void confirmOkReturnsTrueAndCancelReturnsFalse() throws Exception {
  try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
   assertEquals("true", answer(scenario, "confirm('Delete this game?')", "Delete this game?", "button1"));
   assertEquals("false", answer(scenario, "confirm('Delete this game?')", "Delete this game?", "button2"));
  }
 }

 @Test public void alertIsShownAndReturns() throws Exception {
  try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
   assertEquals("\"shown\"", answer(scenario, "alert('Saved'); 'shown'", "Saved", "button1"));
  }
 }

 @Test public void promptReturnsTheDefaultOnOkAndNullOnCancel() throws Exception {
  try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
   assertEquals("\"Super Metroid\"", answer(scenario, "prompt('Name?', 'Super Metroid')", "Name?", "button1"));
   assertEquals("null", answer(scenario, "prompt('Name?', 'Super Metroid')", "Name?", "button2"));
  }
 }
}
