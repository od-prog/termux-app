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
import android.os.HandlerThread;
import android.os.Process;
import android.os.StatFs;
import android.os.SystemClock;
import android.view.Gravity;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.BufferedReader;
import java.io.FileReader;
import java.io.IOException;
import java.util.Locale;

/**
 * An on-demand resource overview. Collection runs on a low-priority worker only while this
 * screen is resumed; view updates are posted back to the main thread.
 */
public final class ResourceDashboardActivity extends Activity {

    private static final long SAMPLE_INTERVAL_MS = 5000L;
    private final Handler mainHandler = new Handler(android.os.Looper.getMainLooper());
    private TextView cpuValue;
    private TextView memoryValue;
    private TextView storageValue;
    private TextView batteryValue;
    private TextView sampledAt;
    private HandlerThread samplingThread;
    private Handler samplingHandler;
    private Runnable sampler;
    private boolean samplingActive;
    private int samplingGeneration;
    private volatile long lastSamplingThreadId = -1;

    private static final class SamplingState {
        ResourceDashboardMetrics.CpuSnapshot previousCpu;
        long previousProcessCpuMs = -1;
        long previousWallTimeMs = -1;
    }

    private static final class ResourceSnapshot {
        final String cpu;
        final String memory;
        final String storage;
        final String battery;

        ResourceSnapshot(String cpu, String memory, String storage, String battery) {
            this.cpu = cpu;
            this.memory = memory;
            this.storage = storage;
            this.battery = battery;
        }
    }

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

    long getLastSamplingThreadId() {
        return lastSamplingThreadId;
    }

    @Override
    protected void onResume() {
        super.onResume();
        startSampling();
    }

    @Override
    protected void onPause() {
        stopSampling();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        stopSampling();
        super.onDestroy();
    }

    private void startSampling() {
        stopSampling();
        samplingActive = true;
        final int generation = ++samplingGeneration;
        final SamplingState state = new SamplingState();

        samplingThread = new HandlerThread("CZ-resource-sampler", Process.THREAD_PRIORITY_BACKGROUND);
        samplingThread.start();
        samplingHandler = new Handler(samplingThread.getLooper());

        sampler = new Runnable() {
            @Override public void run() {
                if (!samplingActive || generation != samplingGeneration || samplingHandler == null) return;
                Handler worker = samplingHandler;
                worker.post(() -> {
                    ResourceSnapshot snapshot = collectResources(state);
                    mainHandler.post(() -> {
                        if (samplingActive && generation == samplingGeneration) render(snapshot);
                    });
                });
                mainHandler.postDelayed(this, SAMPLE_INTERVAL_MS);
            }
        };
        sampler.run();
    }

    private void stopSampling() {
        samplingActive = false;
        samplingGeneration++;
        if (sampler != null) mainHandler.removeCallbacks(sampler);
        sampler = null;
        if (samplingThread != null) {
            samplingThread.quitSafely();
            samplingThread = null;
        }
        samplingHandler = null;
    }

    private ResourceSnapshot collectResources(SamplingState state) {
        lastSamplingThreadId = Thread.currentThread().getId();
        // Keep one unavailable metric from terminating the low-priority sampler thread.
        String cpu;
        String memory;
        String storage;
        String battery;
        try { cpu = sampleCpu(state); } catch (RuntimeException e) { cpu = "CPU information: unavailable"; }
        try { memory = sampleMemory(); } catch (RuntimeException e) { memory = "Memory information: unavailable"; }
        try { storage = sampleStorage(); } catch (RuntimeException e) { storage = "Device storage: unavailable"; }
        try { battery = sampleBattery(); } catch (RuntimeException e) { battery = "Battery status: unavailable"; }
        return new ResourceSnapshot(cpu, memory, storage, battery);
    }

    private void render(ResourceSnapshot snapshot) {
        cpuValue.setText(snapshot.cpu);
        memoryValue.setText(snapshot.memory);
        storageValue.setText(snapshot.storage);
        batteryValue.setText(snapshot.battery);
        sampledAt.setText("Updated " + android.text.format.DateFormat.format("HH:mm:ss", System.currentTimeMillis()));
    }

    private String sampleCpu(SamplingState state) {
        long now = SystemClock.elapsedRealtime();
        long processCpu = Process.getElapsedCpuTime();
        ResourceDashboardMetrics.CpuSnapshot current = readCpuSnapshot();
        int devicePercent = ResourceDashboardMetrics.calculateCpuPercent(state.previousCpu, current);
        String device = devicePercent < 0 ? "Device usage: measuring / unavailable"
            : "Device usage: " + devicePercent + "%";

        String process = "CZ process: measuring";
        if (state.previousProcessCpuMs >= 0 && state.previousWallTimeMs >= 0 && now > state.previousWallTimeMs) {
            long delta = processCpu - state.previousProcessCpuMs;
            if (delta >= 0) {
                int cores = Math.max(1, Runtime.getRuntime().availableProcessors());
                double percentOfDeviceCapacity = 100.0 * delta / ((now - state.previousWallTimeMs) * cores);
                process = String.format(Locale.US, "CZ process: %.1f%% of total CPU capacity", percentOfDeviceCapacity);
            }
        }
        state.previousCpu = current;
        state.previousProcessCpuMs = processCpu;
        state.previousWallTimeMs = now;
        return device + "\n" + process;
    }

    private ResourceDashboardMetrics.CpuSnapshot readCpuSnapshot() {
        try (BufferedReader reader = new BufferedReader(new FileReader("/proc/stat"))) {
            return ResourceDashboardMetrics.parseCpuSnapshot(reader.readLine());
        } catch (IOException | SecurityException e) {
            return null;
        }
    }

    private String sampleMemory() {
        ActivityManager manager = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        if (manager == null) return "Memory information: unavailable";
        ActivityManager.MemoryInfo info = new ActivityManager.MemoryInfo();
        manager.getMemoryInfo(info);

        Debug.MemoryInfo processInfo = new Debug.MemoryInfo();
        Debug.getMemoryInfo(processInfo);
        return String.format(Locale.US,
            "Device RAM: %s total · %s available\nCZ process PSS: %.1f MB",
            formatBytes(info.totalMem), formatBytes(info.availMem), processInfo.getTotalPss() / 1024.0);
    }

    private String sampleStorage() {
        try {
            StatFs stats = new StatFs(Environment.getDataDirectory().getAbsolutePath());
            return String.format(Locale.US, "%s available of %s",
                formatBytes(stats.getAvailableBytes()), formatBytes(stats.getTotalBytes()));
        } catch (IllegalArgumentException | SecurityException e) {
            return "Device storage: unavailable";
        }
    }

    private String sampleBattery() {
        Intent battery = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (battery == null) return "Battery status: unavailable";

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
        return charge + " · " + state + "\nBattery temperature: " + temperatureText;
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
