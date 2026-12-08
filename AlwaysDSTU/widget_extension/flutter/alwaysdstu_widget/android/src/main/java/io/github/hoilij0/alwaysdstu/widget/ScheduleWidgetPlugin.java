package io.github.hoilij0.alwaysdstu.widget;

import android.app.Activity;
import android.appwidget.AppWidgetManager;
import android.content.ComponentName;
import android.content.Context;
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

    @Override public void onMethodCall(MethodCall call, MethodChannel.Result result) {
        try {
            if ("publish".equals(call.method)) {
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
