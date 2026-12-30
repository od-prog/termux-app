package com.termux.app.activities;

import android.app.Activity;
import android.app.ActivityManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Color;
import android.os.BatteryManager;
import android.os.Bundle;
import android.os.Debug;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.StatFs;
import android.view.Gravity;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.BufferedReader;
import java.io.FileReader;
import java.io.IOException;
import java.util.Locale;

/**
 * An on-demand resource overview. Sampling runs only while this screen is visible.
 * It uses public Android APIs and readable kernel counters; no special permission is requested.
 */
public final class ResourceDashboardActivity extends Activity {

    private static final long SAMPLE_INTERVAL_MS = 5000L;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView cpuValue;
    private TextView memoryValue;
    private TextView storageValue;
    private TextView batteryValue;
    private TextView sampledAt;
    private ResourceDashboardMetrics.CpuSnapshot previousCpu;
    private long previousProcessCpuMs = -1;
    private long previousWallTimeMs = -1;

    private final Runnable sampler = new Runnable() {
        @Override public void run() {
            sampleResources();
            handler.postDelayed(this, SAMPLE_INTERVAL_MS);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(Color.rgb(8, 8, 8));

        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(20), dp(24), dp(20), dp(24));
        scroll.addView(content);

        TextView back = new TextView(this);
        back.setText("‹  Back to CZ");
        back.setTextColor(Color.rgb(0, 247, 127));
        back.setTextSize(16);
        back.setPadding(0, 0, 0, dp(20));
        back.setContentDescription("Back to terminal");
        back.setOnClickListener(v -> finish());
        content.addView(back);

        TextView title = new TextView(this);
        title.setText("Resource dashboard");
        title.setTextColor(Color.WHITE);
        title.setTextSize(24);
        title.setGravity(Gravity.START);
        content.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("Live device overview · refreshes every 5 seconds while open");
        subtitle.setTextColor(Color.LTGRAY);
        subtitle.setTextSize(12);
        subtitle.setPadding(0, dp(6), 0, dp(20));
        content.addView(subtitle);

        cpuValue = addMetric(content, "CPU");
        memoryValue = addMetric(content, "MEMORY");
        storageValue = addMetric(content, "STORAGE");
        batteryValue = addMetric(content, "BATTERY");

        sampledAt = new TextView(this);
        sampledAt.setTextColor(Color.GRAY);
        sampledAt.setTextSize(11);
        sampledAt.setPadding(0, dp(16), 0, dp(8));
        content.addView(sampledAt);

        TextView boundary = new TextView(this);
        boundary.setText("Privacy and permissions\n"
            + "• No root access or additional Android permission is required.\n"
            + "• CPU device usage is read from /proc/stat when Android permits it.\n"
            + "• Memory shows system RAM and this CZ process's PSS, not other apps' private memory.\n"
            + "• Storage shows the shared device data-volume capacity; no files are scanned.\n"
            + "• Battery values come from Android's sticky battery status broadcast.\n"
            + "• Sampling stops when this screen is not visible. No telemetry is uploaded.");
        boundary.setTextColor(Color.LTGRAY);
        boundary.setTextSize(12);
        boundary.setLineSpacing(dp(3), 1.0f);
        boundary.setPadding(0, dp(18), 0, 0);
        content.addView(boundary);

        setContentView(scroll);
    }

    private TextView addMetric(LinearLayout parent, String label) {
        TextView heading = new TextView(this);
        heading.setText(label);
        heading.setTextColor(Color.rgb(0, 247, 127));
        heading.setTextSize(12);
        heading.setPadding(0, dp(14), 0, dp(4));
        parent.addView(heading);

        TextView value = new TextView(this);
        value.setText("Measuring…");
        value.setTextColor(Color.WHITE);
        value.setTextSize(17);
        value.setPadding(0, 0, 0, dp(8));
        parent.addView(value);
        return value;
    }

    boolean isSamplingActive() {
        return samplingActive;
    }

    private boolean samplingActive;

    @Override
    protected void onResume() {
        super.onResume();
        handler.removeCallbacks(sampler);
        samplingActive = true;
        sampler.run();
    }

    @Override
    protected void onPause() {
        samplingActive = false;
        handler.removeCallbacks(sampler);
        super.onPause();
    }

    private void sampleResources() {
        sampleCpu();
        sampleMemory();
        sampleStorage();
        sampleBattery();
        sampledAt.setText("Updated " + android.text.format.DateFormat.format("HH:mm:ss", System.currentTimeMillis()));
    }

    private void sampleCpu() {
        long now = android.os.SystemClock.elapsedRealtime();
        long processCpu = Process.getElapsedCpuTime();
        ResourceDashboardMetrics.CpuSnapshot current = readCpuSnapshot();
        int devicePercent = ResourceDashboardMetrics.calculateCpuPercent(previousCpu, current);
        String device = devicePercent < 0 ? "Device usage: measuring / unavailable"
            : "Device usage: " + devicePercent + "%";

        String process = "CZ process: measuring";
        if (previousProcessCpuMs >= 0 && previousWallTimeMs >= 0 && now > previousWallTimeMs) {
            long delta = processCpu - previousProcessCpuMs;
            if (delta >= 0) {
                int cores = Math.max(1, Runtime.getRuntime().availableProcessors());
                double percentOfDeviceCapacity = 100.0 * delta / ((now - previousWallTimeMs) * cores);
                process = String.format(Locale.US, "CZ process: %.1f%% of total CPU capacity", percentOfDeviceCapacity);
            }
        }
        cpuValue.setText(device + "\n" + process);
        previousCpu = current;
        previousProcessCpuMs = processCpu;
        previousWallTimeMs = now;
    }

    private ResourceDashboardMetrics.CpuSnapshot readCpuSnapshot() {
        try (BufferedReader reader = new BufferedReader(new FileReader("/proc/stat"))) {
            return ResourceDashboardMetrics.parseCpuSnapshot(reader.readLine());
        } catch (IOException | SecurityException e) {
            return null;
        }
    }

    private void sampleMemory() {
        ActivityManager manager = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        ActivityManager.MemoryInfo info = new ActivityManager.MemoryInfo();
        manager.getMemoryInfo(info);

        Debug.MemoryInfo processInfo = new Debug.MemoryInfo();
        Debug.getMemoryInfo(processInfo);
        memoryValue.setText(String.format(Locale.US,
            "Device RAM: %s total · %s available\nCZ process PSS: %.1f MB",
            formatBytes(info.totalMem), formatBytes(info.availMem), processInfo.getTotalPss() / 1024.0));
    }

    private void sampleStorage() {
        try {
            StatFs stats = new StatFs(Environment.getDataDirectory().getAbsolutePath());
            storageValue.setText(String.format(Locale.US, "%s available of %s",
                formatBytes(stats.getAvailableBytes()), formatBytes(stats.getTotalBytes())));
        } catch (IllegalArgumentException | SecurityException e) {
            storageValue.setText("Device storage: unavailable");
        }
    }

    private void sampleBattery() {
        Intent battery = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (battery == null) {
            batteryValue.setText("Battery status: unavailable");
            return;
        }
        int level = battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = battery.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        int temperature = battery.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
        int status = battery.getIntExtra(BatteryManager.EXTRA_STATUS, BatteryManager.BATTERY_STATUS_UNKNOWN);
        String state = status == BatteryManager.BATTERY_STATUS_CHARGING ? "Charging"
            : status == BatteryManager.BATTERY_STATUS_FULL ? "Full"
            : status == BatteryManager.BATTERY_STATUS_DISCHARGING ? "Discharging" : "Status unavailable";
        String charge = level >= 0 && scale > 0 ? Math.round(level * 100f / scale) + "%" : "Unavailable";
        String temperatureText = temperature >= 0
            ? String.format(Locale.US, "%.1f°C", temperature / 10.0) : "Unavailable";
        batteryValue.setText(charge + " · " + state + "\nBattery temperature: " + temperatureText);
    }

    private static String formatBytes(long bytes) {
        if (bytes < 0) return "Unavailable";
        double value = bytes;
        String[] units = {"B", "KB", "MB", "GB", "TB"};
        int unit = 0;
        while (value >= 1024 && unit < units.length - 1) {
            value /= 1024;
            unit++;
        }
        return String.format(Locale.US, unit == 0 ? "%.0f %s" : "%.1f %s", value, units[unit]);
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
