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
import android.view.View;

import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

@RunWith(AndroidJUnit4.class)
public class ResourceDashboardAndroidTest {

    private Context targetContext() {
        return InstrumentationRegistry.getInstrumentation().getTargetContext();
    }

    @Test
    public void dashboardLaunchesAndSurvivesActivityRecreation() {
        try (ActivityScenario<ResourceDashboardActivity> scenario =
                 ActivityScenario.launch(ResourceDashboardActivity.class)) {
            scenario.onActivity(activity -> {
                assertNotNull(activity.getWindow().getDecorView());
                assertTrue(activity.getWindow().getDecorView().isShown());
            });
            scenario.recreate();
            scenario.onActivity(activity -> assertFalseFinishing(activity));
        }
    }

    private void assertFalseFinishing(ResourceDashboardActivity activity) {
        assertTrue(!activity.isFinishing());
    }

    @Test
    public void appPrivateStorageReadWriteNeedsNoSharedStorageGrant() throws Exception {
        File file = new File(targetContext().getCacheDir(), "g5-storage-probe.txt");
        byte[] expected = "CZ private storage probe".getBytes(StandardCharsets.UTF_8);
        try {
            Files.write(file.toPath(), expected);
            assertEquals("CZ private storage probe",
                new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
        } finally {
            // The probe is confined to this disposable test application's cache directory.
            //noinspection ResultOfMethodCallIgnored
            file.delete();
        }
    }

    @Test
    public void clipboardRoundTripsUnicodeText() {
        ClipboardManager clipboard = (ClipboardManager) targetContext()
            .getSystemService(Context.CLIPBOARD_SERVICE);
        String text = "CZ clipboard λ — Kiswahili: habari";
        clipboard.setPrimaryClip(ClipData.newPlainText("CZ test", text));
        assertNotNull(clipboard.getPrimaryClip());
        assertEquals(text, clipboard.getPrimaryClip().getItemAt(0).coerceToText(targetContext()).toString());
    }

    @Test
    public void transcriptShareIntentUsesTextMimeTypeAndPayload() {
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("text/plain");
        send.putExtra(Intent.EXTRA_TEXT, "CZ terminal transcript");
        Intent chooser = Intent.createChooser(send, "Share terminal transcript");
        assertEquals(Intent.ACTION_CHOOSER, chooser.getAction());
        Intent payload = chooser.getParcelableExtra(Intent.EXTRA_INTENT);
        assertNotNull(payload);
        assertEquals("text/plain", payload.getType());
        assertEquals("CZ terminal transcript", payload.getStringExtra(Intent.EXTRA_TEXT));
    }

    @Test
    public void batteryStatusIsAvailableThroughStickySystemBroadcast() {
        Intent battery = targetContext().registerReceiver(null,
            new android.content.IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        assertNotNull(battery);
        assertTrue(battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) >= -1);
    }

    @Test
    public void notificationChannelCanBeCreatedAndRemovedWithoutRuntimePermission() {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager = (NotificationManager) targetContext()
            .getSystemService(Context.NOTIFICATION_SERVICE);
        String id = "g5-instrumentation-channel";
        manager.createNotificationChannel(new NotificationChannel(id, "G5 test",
            NotificationManager.IMPORTANCE_LOW));
        assertNotNull(manager.getNotificationChannel(id));
        manager.deleteNotificationChannel(id);
    }
}
