package org.romarr.android;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.ParcelFileDescriptor;
import android.webkit.CookieManager;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URL;
import java.nio.channels.FileChannel;
import java.util.concurrent.*;

/** Save only the authenticated Health support ZIP through Android's document picker. */
final class HealthSupportDownload {
 static final int REQUEST=13;
 private static final long MAX_BYTES=64L*1024*1024;
 private final MainActivity activity;
 private static final String UNCONFIRMED_DOCUMENT="unconfirmed_document";
 private final android.content.SharedPreferences saveRecord;
 private final ExecutorService worker=Executors.newSingleThreadExecutor();
 private final ScheduledExecutorService watchdog=Executors.newSingleThreadScheduledExecutor();
 private volatile boolean closed,busy;
 private String pendingUrl,pendingOrigin;
 private int pendingGeneration;
 private volatile Transfer transfer;
 HealthSupportDownload(MainActivity activity){
  this.activity=activity;
  saveRecord=activity.getSharedPreferences("health_support_download",Activity.MODE_PRIVATE);
 }
 private boolean acknowledgeUnconfirmedSave(){
  String destination=saveRecord.getString(UNCONFIRMED_DOCUMENT,null);
  if(destination==null)return true;
  new android.app.AlertDialog.Builder(activity)
   .setTitle("Previous support ZIP was not confirmed")
   .setMessage("Check the selected document and remove it if it is empty or incomplete.\n\n"+destination)
   .setPositiveButton("Acknowledge",(dialog,which)->saveRecord.edit().remove(UNCONFIRMED_DOCUMENT).apply())
   .setNegativeButton("Cancel",null).show();
  return false;
 }
 static boolean allowed(String url,String origin){
  try{
   URI uri=new URI(url),base=new URI(origin);
   return ("http".equalsIgnoreCase(uri.getScheme())||"https".equalsIgnoreCase(uri.getScheme()))
      && uri.getRawUserInfo()==null && uri.getRawQuery()==null && uri.getRawFragment()==null
      && "/api/v1/health/support-bundle".equals(uri.getRawPath())
      && uri.getScheme().equalsIgnoreCase(base.getScheme()) && uri.getHost().equalsIgnoreCase(base.getHost())
      && port(uri)==port(base);
  }catch(Exception e){return false;}
 }
 private static int port(URI uri){return uri.getPort()>=0?uri.getPort():"https".equalsIgnoreCase(uri.getScheme())?443:80;}
 void begin(String url,String origin,int generation){
  if(closed||busy||pendingUrl!=null)return;
  if(!allowed(url,origin)){notice("This download is not supported in the app.");return;}
  if(!acknowledgeUnconfirmedSave())return;
  pendingUrl=url;pendingOrigin=origin;pendingGeneration=generation;
  try{
   activity.startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
     .addCategory(Intent.CATEGORY_OPENABLE).setType("application/zip")
     .putExtra(Intent.EXTRA_TITLE,"romarr-support.zip"),REQUEST);
  }catch(android.content.ActivityNotFoundException e){
   pendingUrl=null;notice("No document provider is available to save the ZIP.");
  }
 }
 void result(int result,Intent data,String origin,int generation){
  String url=pendingUrl,profile=pendingOrigin;int expected=pendingGeneration;
  pendingUrl=null;pendingOrigin=null;
  if(result!=Activity.RESULT_OK||data==null||data.getData()==null)return;
  Uri target=data.getData();
  if("content".equals(target.getScheme())&&!saveRecord.edit()
      .putString(UNCONFIRMED_DOCUMENT,target.toString()).commit()){
   notice("The save could not be tracked. Check the selected document before trying again.");return;
  }
  if(closed||busy||url==null||expected!=generation||!profile.equals(origin)||!allowed(url,origin)
      ||!"content".equals(target.getScheme())){
   notice("The connection changed. Try downloading the support bundle again.");return;
  }
  // Cookie is obtained only for the checked, current origin, never a redirect.
  String cookie=CookieManager.getInstance().getCookie(url);
  busy=true;
  worker.execute(()->save(url,cookie,target,profile,expected));
 }
 static final class Transfer {
  final HttpURLConnection connection;
  final CancellationSignal cancellation=new CancellationSignal();
  private FileChannel channel;
  private boolean cancelled;
  Transfer(HttpURLConnection connection){this.connection=connection;}
  synchronized void attach(FileChannel value)throws IOException{
   if(cancelled)throw new IOException("Cancelled");
   channel=value;
  }
  void cancel(){
   FileChannel output;
   synchronized(this){cancelled=true;output=channel;}
   try{if(output!=null)output.close();}catch(IOException ignored){}
   try{connection.disconnect();}finally{cancellation.cancel();}
  }
  synchronized void check()throws IOException{if(cancelled)throw new IOException("Cancelled");}
 }
 private void check(Transfer task,String profile,int generation)throws IOException{
  task.check();
  if(closed||!activity.healthDownloadCurrent(profile,generation))throw new IOException("Connection changed");
 }
 private void save(String url,String cookie,Uri target,String profile,int generation){
  File staged=null;
  Transfer task=null;
  ScheduledFuture<?> expiry=null;
  boolean writing=false;
  try{
   if(closed||!activity.healthDownloadCurrent(profile,generation))throw new IOException();
   HttpURLConnection conn=(HttpURLConnection)new URL(url).openConnection();
   Transfer current=new Transfer(conn);task=current;transfer=current;
   expiry=watchdog.schedule(current::cancel,180,TimeUnit.SECONDS);
   check(current,profile,generation);
   conn.setInstanceFollowRedirects(false);conn.setConnectTimeout(15000);conn.setReadTimeout(120000);
   if(cookie!=null&&!cookie.isEmpty())conn.setRequestProperty("Cookie",cookie);
   if(conn.getResponseCode()!=200||conn.getContentType()==null
      ||!conn.getContentType().toLowerCase(java.util.Locale.ROOT).startsWith("application/zip"))throw new IOException();
   long expected=conn.getContentLengthLong();
   if(expected==0||expected>MAX_BYTES)throw new IOException();
   // Verify the response in app-private storage before writing to the provider.
   staged=File.createTempFile("health-support-",".zip",activity.getCacheDir());
   try(InputStream in=conn.getInputStream();OutputStream out=new FileOutputStream(staged)){
    byte[] buffer=new byte[65536];long total=0;int n;
    while((n=in.read(buffer))!=-1){
     check(current,profile,generation);total+=n;if(total>MAX_BYTES)throw new IOException();
     out.write(buffer,0,n);
    }
    if(total<4||(expected>=0&&total!=expected))throw new IOException();
   }
   try(java.util.zip.ZipFile zip=new java.util.zip.ZipFile(staged)){
    if(zip.size()==0)throw new IOException();
    byte[] buffer=new byte[65536];
    long expanded=0;
    var entries=zip.entries();
    while(entries.hasMoreElements()){
     check(current,profile,generation);
     var entry=entries.nextElement();
     if(entry.getSize()<0||entry.getSize()>MAX_BYTES-expanded)throw new IOException();
     java.util.zip.CRC32 crc=new java.util.zip.CRC32();
     long size=0;
     try(InputStream in=zip.getInputStream(entry)){
      int n;
      while((n=in.read(buffer))!=-1){
       check(current,profile,generation);
       expanded+=n;size+=n;
       if(expanded>MAX_BYTES||size>entry.getSize())throw new IOException();
       crc.update(buffer,0,n);
      }
     }
     if(size!=entry.getSize()||crc.getValue()!=entry.getCrc())throw new IOException();
    }
   }
   check(current,profile,generation);
   ParcelFileDescriptor descriptor=activity.getContentResolver().openFileDescriptor(target,"wt",current.cancellation);
   if(descriptor==null)throw new IOException();
   writing=true;
   try(FileOutputStream out=new ParcelFileDescriptor.AutoCloseOutputStream(descriptor);
       InputStream in=new FileInputStream(staged)){
    FileChannel channel=out.getChannel();current.attach(channel);
    byte[] buffer=new byte[65536];int n;
    while((n=in.read(buffer))!=-1){
     check(current,profile,generation);
     java.nio.ByteBuffer bytes=java.nio.ByteBuffer.wrap(buffer,0,n);
     while(bytes.hasRemaining()){check(current,profile,generation);channel.write(bytes);}
    }
   }
   check(current,profile,generation);
   saveRecord.edit().remove(UNCONFIRMED_DOCUMENT).apply();
   notice("Support bundle saved.");
  }catch(Exception e){
   // Never delete a provider-selected URI. Alert about any incomplete output.
   notice(writing?"The ZIP could not be saved completely. Remove the incomplete file and try again."
       :"The ZIP could not be downloaded. The selected document may be empty.");
  }finally{
   if(expiry!=null)expiry.cancel(false);
   if(task!=null)task.connection.disconnect();
   if(staged!=null)staged.delete();
   transfer=null;busy=false;
  }
 }
 void cancel(){Transfer active=transfer;if(active!=null&&!closed)watchdog.execute(active::cancel);}
 void close(){closed=true;Transfer active=transfer;if(active!=null)watchdog.execute(active::cancel);worker.shutdown();watchdog.shutdown();}
 private void notice(String text){activity.runOnUiThread(()->{
  if(!closed&&!activity.isFinishing())android.widget.Toast.makeText(activity,text,android.widget.Toast.LENGTH_LONG).show();
 });}
}
