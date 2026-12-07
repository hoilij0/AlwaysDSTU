package io.github.hoilij0.alwaysdstu.widget;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.util.AtomicFile;
import android.view.View;
import android.widget.RemoteViews;
import java.io.File;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;

/** A read-only native widget, independent of the Python/Flutter process. */
public final class ScheduleWidgetProvider extends AppWidgetProvider {
    public static void updateAll(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        for (int id : manager.getAppWidgetIds(new ComponentName(context, ScheduleWidgetProvider.class))) update(context, manager, id);
    }
    @Override public void onUpdate(Context context, AppWidgetManager manager, int[] ids) {
        for (int id : ids) update(context, manager, id);
    }
    @Override public void onAppWidgetOptionsChanged(Context context, AppWidgetManager manager, int id, Bundle options) {
        update(context, manager, id);
    }
    @Override public void onReceive(Context context, Intent intent) {
        super.onReceive(context, intent);
        String action = intent.getAction();
        if (Intent.ACTION_DATE_CHANGED.equals(action) || Intent.ACTION_TIME_CHANGED.equals(action)
                || Intent.ACTION_TIMEZONE_CHANGED.equals(action)) updateAll(context);
    }
    private static JSONObject snapshot(Context context) {
        try {
            File source = new File(context.getFilesDir(), "widget-schedule.json");
            if (!source.isFile() || source.length() > 512000) return new JSONObject();
            return new JSONObject(new String(new AtomicFile(source).readFully(), java.nio.charset.StandardCharsets.UTF_8));
        } catch (Exception error) { return new JSONObject(); }
    }
    private static void update(Context context, AppWidgetManager manager, int id) {
        JSONObject data = snapshot(context);
        boolean dark = "dark".equals(data.optString("theme"));
        int text = Color.parseColor(dark ? "#E9F0FC" : "#182A43");
        int muted = Color.parseColor(dark ? "#9CAFC9" : "#72829A");
        int accent = Color.parseColor(dark ? "#8AB0FF" : "#3169DB");
        RemoteViews view = new RemoteViews(context.getPackageName(), R.layout.alwaysdstu_widget);
        view.setInt(R.id.widget_root, "setBackgroundResource", dark ? R.drawable.alwaysdstu_widget_bg_dark : R.drawable.alwaysdstu_widget_bg);
        view.setTextViewText(R.id.widget_title, "Always DSTU · " + data.optString("group", "Группа"));
        Date now = new Date();
        String today = new SimpleDateFormat("yyyy-MM-dd", Locale.ROOT).format(now);
        view.setTextViewText(R.id.widget_date, new SimpleDateFormat("EEEE, d MMMM", new Locale("ru")).format(now));
        view.setTextColor(R.id.widget_title, accent);
        view.setTextColor(R.id.widget_date, muted);
        view.setTextColor(R.id.widget_empty, muted);
        view.setTextColor(R.id.widget_footer, muted);
        view.removeAllViews(R.id.widget_rows);
        JSONObject days = data.optJSONObject("days");
        JSONArray rows = days == null ? null : days.optJSONArray(today);
        int count = rows == null ? 0 : rows.length();
        int height = manager.getAppWidgetOptions(id).getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 180);
        int limit = Math.max(1, Math.min(8, (height - 90) / 45));
        for (int index = 0; index < Math.min(count, limit); index++) {
            JSONObject row = rows.optJSONObject(index);
            if (row == null) continue;
            RemoteViews item = new RemoteViews(context.getPackageName(), R.layout.alwaysdstu_widget_row);
            item.setTextViewText(R.id.row_time, row.optString("start") + "\n" + row.optString("end"));
            item.setTextViewText(R.id.row_subject, row.optString("subject"));
            String room = row.optString("room");
            item.setTextViewText(R.id.row_detail, (room.isEmpty() ? "Аудитория не указана" : "Ауд. " + room)
                    + (row.optBoolean("has_note") ? " · есть заметка" : ""));
            item.setTextColor(R.id.row_time, accent);
            item.setTextColor(R.id.row_subject, text);
            item.setTextColor(R.id.row_detail, muted);
            view.addView(R.id.widget_rows, item);
        }
        view.setViewVisibility(R.id.widget_empty, count == 0 ? View.VISIBLE : View.GONE);
        view.setTextViewText(R.id.widget_empty, rows == null
                ? "Нет сохранённых данных на сегодня. Откройте приложение и обновите расписание."
                : "Сегодня пар нет");
        String sync = data.optString("last_sync");
        String footer = sync.isEmpty() ? "Расписание ещё не загружено" : "Обновлено: " + sync;
        if (count > limit) footer += " · ещё " + (count - limit) + " — в приложении";
        view.setTextViewText(R.id.widget_footer, footer);
        Intent launch = context.getPackageManager().getLaunchIntentForPackage(context.getPackageName());
        if (launch != null) {
            launch.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
            PendingIntent open = PendingIntent.getActivity(context, 0, launch, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            view.setOnClickPendingIntent(R.id.widget_root, open);
        }
        manager.updateAppWidget(id, view);
    }
}
