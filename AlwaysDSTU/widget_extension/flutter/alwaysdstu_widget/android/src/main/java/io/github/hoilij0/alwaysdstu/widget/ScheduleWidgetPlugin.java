package io.github.hoilij0.alwaysdstu.widget;

import android.app.Activity;
import android.appwidget.AppWidgetManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.net.Uri;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import java.io.OutputStream;
import android.os.Build;
import android.util.AtomicFile;
import io.flutter.embedding.engine.plugins.FlutterPlugin;
import io.flutter.embedding.engine.plugins.activity.ActivityAware;
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding;
import io.flutter.plugin.common.MethodCall;
import io.flutter.plugin.common.MethodChannel;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/** No credentials, network, external storage or notification permission. */
public final class ScheduleWidgetPlugin implements FlutterPlugin, MethodChannel.MethodCallHandler, ActivityAware {
    private Context context;
    private Activity activity;
    private MethodChannel channel;

    @Override public void onAttachedToEngine(FlutterPluginBinding binding) {
        context = binding.getApplicationContext();
        channel = new MethodChannel(binding.getBinaryMessenger(), "alwaysdstu/widget");
        channel.setMethodCallHandler(this);
    }
    @Override public void onDetachedFromEngine(FlutterPluginBinding binding) {
        channel.setMethodCallHandler(null);
        context = null;
    }
    @Override public void onAttachedToActivity(ActivityPluginBinding binding) { activity = binding.getActivity(); }
    @Override public void onDetachedFromActivityForConfigChanges() { activity = null; }
    @Override public void onReattachedToActivityForConfigChanges(ActivityPluginBinding binding) { activity = binding.getActivity(); }
    @Override public void onDetachedFromActivity() { activity = null; }

    @android.annotation.TargetApi(29)
    private static void savePhoto(ContentResolver resolver, String encoded) throws Exception {
        if (encoded == null || encoded.length() > 1398104) throw new IllegalArgumentException();
        byte[] jpeg = Base64.decode(encoded, Base64.NO_WRAP);
        if (jpeg.length < 4 || jpeg.length > 1048576 || jpeg[0] != (byte)0xff || jpeg[1] != (byte)0xd8)
            throw new IllegalArgumentException();
        ContentValues values = new ContentValues();
        values.put(MediaStore.Images.Media.DISPLAY_NAME, "AlwaysDSTU-" + System.currentTimeMillis() + ".jpg");
        values.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
        values.put(MediaStore.Images.Media.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/Always DSTU");
        values.put(MediaStore.Images.Media.IS_PENDING, 1);
        Uri uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
        if (uri == null) throw new java.io.IOException();
        boolean published = false;
        try {
            try (OutputStream out = resolver.openOutputStream(uri, "w")) {
                if (out == null) throw new java.io.IOException();
                out.write(jpeg);
            }
            values.clear();
            values.put(MediaStore.Images.Media.IS_PENDING, 0);
            published = resolver.update(uri, values, null, null) == 1;
            if (!published) throw new java.io.IOException();
        } finally {
            if (!published) resolver.delete(uri, null, null);
        }
    }

    @Override public void onMethodCall(MethodCall call, MethodChannel.Result result) {
        try {
            if ("save_to_gallery".equals(call.method)) {
                if (Build.VERSION.SDK_INT < 29) { result.success("picker"); return; }
                String encoded = call.argument("jpeg");
                Context app = context;
                new Thread(() -> {
                    try {
                        savePhoto(app.getContentResolver(), encoded);
                        result.success("saved");
                    } catch (Exception exception) {
                        result.error("gallery_error", "Не удалось сохранить фото в галерею", null);
                    }
                }, "AlwaysDSTU-gallery").start();
            } else if ("publish".equals(call.method)) {
                String raw = call.argument("snapshot");
                if (raw == null || raw.getBytes(StandardCharsets.UTF_8).length > 512000) throw new IllegalArgumentException();
                JSONObject value = new JSONObject(raw);
                if (value.getInt("schema") != 1 || value.getString("group").length() > 100
                        || value.getJSONObject("days").length() > 45) throw new IllegalArgumentException();
                // Rebuild the envelope, never persist arbitrary fields supplied by Python.
                JSONObject clean = new JSONObject();
                clean.put("schema", 1);
                clean.put("group", value.getString("group"));
                clean.put("theme", value.optString("theme", "light"));
                clean.put("last_sync", value.optString("last_sync", ""));
                clean.put("days", value.getJSONObject("days"));
                AtomicFile file = new AtomicFile(new File(context.getFilesDir(), "widget-schedule.json"));
                FileOutputStream stream = null;
                try {
                    stream = file.startWrite();
                    stream.write(clean.toString().getBytes(StandardCharsets.UTF_8));
                    file.finishWrite(stream);
                } catch (Exception error) {
                    if (stream != null) file.failWrite(stream);
                    throw error;
                }
                ScheduleWidgetProvider.updateAll(context);
                result.success(true);
            } else if ("get_theme".equals(call.method)) {
                result.success(context.getSharedPreferences("alwaysdstu.widget", Context.MODE_PRIVATE).getString("theme", "system"));
            } else if ("set_theme".equals(call.method)) {
                String theme = call.argument("theme");
                if (!"system".equals(theme) && !"light".equals(theme) && !"dark".equals(theme)) throw new IllegalArgumentException();
                if (!context.getSharedPreferences("alwaysdstu.widget", Context.MODE_PRIVATE).edit().putString("theme", theme).commit()) throw new IllegalStateException();
                ScheduleWidgetProvider.updateAll(context);
                result.success(true);
            } else if ("pin".equals(call.method)) {
                if (Build.VERSION.SDK_INT < 26 || activity == null) { result.success("unsupported"); return; }
                AppWidgetManager manager = AppWidgetManager.getInstance(context);
                if (!manager.isRequestPinAppWidgetSupported()) { result.success("unsupported"); return; }
                boolean requested = manager.requestPinAppWidget(new ComponentName(context, ScheduleWidgetProvider.class), null, null);
                result.success(requested ? "requested" : "unsupported");
            } else result.notImplemented();
        } catch (Exception error) {
            // Never echo snapshot data or exception contents into client logs.
            result.error("widget_error", "Не удалось обновить виджет. Сохранённое расписание приложения не изменено.", null);
        }
    }
}
