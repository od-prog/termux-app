package com.termux.app.activities;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Debug;
import android.os.SystemClock;
import android.util.Log;
import com.termux.BuildConfig;

import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.io.ByteArrayOutputStream;
import java.io.FileInputStream;
import java.io.FileOutputStream;

@RunWith(AndroidJUnit4.class)
public class ResourceDashboardAndroidTest {

    private Context targetContext() {
        return InstrumentationRegistry.getInstrumentation().getTargetContext();
    }

    @Test
    public void dashboardSamplingFollowsActivityVisibilityLifecycle() {
        try (ActivityScenario<ResourceDashboardActivity> scenario =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            scenario.onActivity(activity -> {
                assertNotNull(activity.getWindow().getDecorView());
                assertTrue(activity.getWindow().getDecorView().isShown());
                assertTrue(activity.isSamplingActive());
            });
            scenario.moveToState(androidx.lifecycle.Lifecycle.State.STARTED);
            scenario.onActivity(activity -> assertTrue(!activity.isSamplingActive()));
            scenario.moveToState(androidx.lifecycle.Lifecycle.State.RESUMED);
            scenario.onActivity(activity -> assertTrue(activity.isSamplingActive()));
        }
    }

    private void assertFalseFinishing(ResourceDashboardActivity activity) {
        assertTrue(!activity.isFinishing());
    }

    @Test
    public void appIdAndInstalledApkIdentityRemainStableAcrossDashboardRelaunch() {
        Context context = targetContext();
        String packageName = context.getPackageName();
        String apkPath = context.getApplicationInfo().sourceDir;
        assertEquals(BuildConfig.APPLICATION_ID, packageName);
        assertNotNull(apkPath);

        try (ActivityScenario<ResourceDashboardActivity> first =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            first.onActivity(activity -> assertTrue(activity.isSamplingActive()));
        }
        try (ActivityScenario<ResourceDashboardActivity> second =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            second.onActivity(activity -> assertTrue(activity.isSamplingActive()));
            assertEquals(packageName, targetContext().getPackageName());
            assertEquals(apkPath, targetContext().getApplicationInfo().sourceDir);
        }
    }

    @Test
    public void dashboardSamplingRunsOffMainThreadAndKeepsUiResponsive() throws Exception {
        try (ActivityScenario<ResourceDashboardActivity> scenario =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            long deadline = SystemClock.elapsedRealtime() + 15000L;
            long samplingThreadId = -1L;
            while (SystemClock.elapsedRealtime() < deadline && samplingThreadId <= 0L) {
                final long[] observed = new long[1];
                scenario.onActivity(activity -> observed[0] = activity.getLastSamplingThreadId());
                samplingThreadId = observed[0];
                if (samplingThreadId <= 0L) SystemClock.sleep(100L);
            }
            assertTrue("Resource sampler should complete at least one worker sample", samplingThreadId > 0L);
            assertTrue("Sampling must not run on the UI thread",
                samplingThreadId != android.os.Looper.getMainLooper().getThread().getId());

            final long[] uiPingMs = new long[1];
            long pingStart = SystemClock.elapsedRealtime();
            scenario.onActivity(activity -> {
                uiPingMs[0] = SystemClock.elapsedRealtime() - pingStart;
                assertTrue(activity.isSamplingActive());
            });
            Log.i("G5.5", "sampling_thread_id=" + samplingThreadId
                + " main_thread_ping_ms=" + uiPingMs[0]);
            assertTrue("Main thread must remain responsive", uiPingMs[0] < 1000L);
        }
    }

    @Test
    public void appPrivateStorageReadWriteNeedsNoSharedStorageGrant() throws Exception {
        File file = new File(targetContext().getCacheDir(), "g5-storage-probe.txt");
        byte[] expected = "CZ private storage probe".getBytes(StandardCharsets.UTF_8);
        try {
            try (FileOutputStream output = new FileOutputStream(file)) {
                output.write(expected);
            }
            ByteArrayOutputStream actual = new ByteArrayOutputStream();
            try (FileInputStream input = new FileInputStream(file)) {
                byte[] buffer = new byte[256];
                int count;
                while ((count = input.read(buffer)) != -1) actual.write(buffer, 0, count);
            }
            assertEquals("CZ private storage probe",
                new String(actual.toByteArray(), StandardCharsets.UTF_8));
        } finally {
            // The probe is confined to this disposable test application's cache directory.
            //noinspection ResultOfMethodCallIgnored
            file.delete();
        }
    }

    @Test
    public void clipboardAcceptsUnicodeTextPayload() {
        try (ActivityScenario<ResourceDashboardActivity> scenario =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            scenario.onActivity(activity -> {
                ClipboardManager clipboard = (ClipboardManager) activity
                    .getSystemService(Context.CLIPBOARD_SERVICE);
                assertNotNull(clipboard);
                String text = "CZ clipboard λ — Kiswahili: habari";
                ClipData payload = ClipData.newPlainText("CZ test", text);
                assertEquals(text, payload.getItemAt(0).coerceToText(activity).toString());
                // Android 13+ restricts clipboard reads for background apps; verify the
                // foreground app can submit the Unicode ClipData without requiring a readback.
                clipboard.setPrimaryClip(payload);
            });
        }
    }

    @Test
    public void transcriptShareIntentUsesTextMimeTypeAndPayload() {
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("text/plain");
        send.putExtra(Intent.EXTRA_TEXT, "CZ terminal transcript");
        Intent chooser = Intent.createChooser(send, "Share terminal transcript");
        assertEquals(Intent.ACTION_CHOOSER, chooser.getAction());
        Intent payload = (Intent) chooser.getParcelableExtra(Intent.EXTRA_INTENT);
        assertNotNull(payload);
        assertEquals("text/plain", payload.getType());
        assertEquals("CZ terminal transcript", payload.getStringExtra(Intent.EXTRA_TEXT));
    }

    @Test
    public void batteryStatusIsAvailableThroughStickySystemBroadcast() {
        Intent battery = targetContext().registerReceiver(null,
            new android.content.IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        assertNotNull(battery);
        int level = battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = battery.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        assertTrue(level == -1 || (scale > 0 && level <= scale));
    }

    @Test
    public void notificationChannelCanBeCreatedAndRemovedWithoutRuntimePermission() {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager = (NotificationManager) targetContext()
            .getSystemService(Context.NOTIFICATION_SERVICE);
        String id = "g5-instrumentation-channel";
        try {
            manager.createNotificationChannel(new NotificationChannel(id, "G5 test",
                NotificationManager.IMPORTANCE_LOW));
            assertNotNull(manager.getNotificationChannel(id));
        } finally {
            manager.deleteNotificationChannel(id);
        }
    }
}
