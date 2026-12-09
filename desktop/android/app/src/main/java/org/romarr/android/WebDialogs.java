package org.romarr.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebView;
import android.widget.EditText;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Native dialogs and file pickers for the web UI.
 *
 * Without a WebChromeClient, Android's WebView drops alert(), confirm() and
 * prompt() silently and confirm() returns false. Every "are you sure?" action in
 * ROMarr therefore looked dead in the app: the button pressed in and nothing
 * happened. File inputs never opened a picker for the same reason.
 *
 * Each dialog resolves its JsResult exactly once. OK confirms; Cancel, Back and
 * any other dismissal decline (an alert has only OK, so dismissing it confirms),
 * so a page never stays blocked waiting for an answer.
 */
final class WebDialogs extends WebChromeClient {
 /** What the dialogs need from the activity hosting the WebView. */
 interface Host {
  boolean alive();
  void startFileChooser(Intent intent, int request) throws ActivityNotFoundException;
 }

 static final int FILE_CHOOSER = 12;
 private final Activity activity;
 private final Host host;
 private ValueCallback<Uri[]> pendingFiles;

 WebDialogs(Activity activity, Host host) {
  this.activity = activity;
  this.host = host;
 }

 @Override public boolean onJsAlert(WebView view, String url, String message, JsResult result) {
  return show(message, null, result, false);
 }

 @Override public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
  return show(message, null, result, true);
 }

 @Override public boolean onJsPrompt(WebView view, String url, String message, String defaultValue,
                                     JsPromptResult result) {
  EditText input = new EditText(activity);
  input.setSingleLine(true);
  if (defaultValue != null) input.setText(defaultValue);
  return show(message, input, result, true);
 }

 @Override public boolean onJsBeforeUnload(WebView view, String url, String message, JsResult result) {
  return show(message == null || message.isEmpty() ? "Leave this page? Changes you made may not be saved." : message,
              null, result, true);
 }

 @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                            FileChooserParams params) {
  cancelPending();
  if (!host.alive()) { callback.onReceiveValue(null); return true; }
  pendingFiles = callback;
  try {
   host.startFileChooser(params.createIntent(), FILE_CHOOSER);
  } catch (ActivityNotFoundException e) {
   pendingFiles = null;
   callback.onReceiveValue(null);
  }
  return true;
 }

 /** Returns true when the result belonged to a file chooser this class opened. */
 boolean onActivityResult(int request, int result, Intent data) {
  if (request != FILE_CHOOSER) return false;
  ValueCallback<Uri[]> callback = pendingFiles;
  pendingFiles = null;
  if (callback != null) callback.onReceiveValue(FileChooserParams.parseResult(result, data));
  return true;
 }

 /** Answers an open file chooser with "nothing picked" so the page is not left waiting. */
 void cancelPending() {
  ValueCallback<Uri[]> callback = pendingFiles;
  pendingFiles = null;
  if (callback != null) callback.onReceiveValue(null);
 }

 private boolean show(String message, EditText input, JsResult result, boolean canDecline) {
  if (!host.alive()) { result.cancel(); return true; }
  AtomicBoolean answered = new AtomicBoolean();
  AlertDialog.Builder builder = new AlertDialog.Builder(activity)
    .setTitle("ROMarr")
    .setMessage(message)
    .setPositiveButton(android.R.string.ok, (dialog, which) -> {
     if (!answered.compareAndSet(false, true)) return;
     if (input != null) ((JsPromptResult) result).confirm(input.getText().toString());
     else result.confirm();
    })
    .setOnDismissListener(dialog -> {
     if (!answered.compareAndSet(false, true)) return;
     if (canDecline) result.cancel(); else result.confirm();
    });
  if (canDecline) {
   builder.setNegativeButton(android.R.string.cancel, (dialog, which) -> {
    if (answered.compareAndSet(false, true)) result.cancel();
   });
  }
  if (input != null) builder.setView(input);
  try {
   builder.show();
  } catch (RuntimeException e) {
   // The window went away between the check and show(): decline rather than hang.
   if (answered.compareAndSet(false, true)) result.cancel();
  }
  return true;
 }
}
