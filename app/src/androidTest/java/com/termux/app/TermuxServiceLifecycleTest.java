package com.termux.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.IBinder;

import androidx.test.ext.junit.runners.AndroidJUnit4;

import com.termux.shared.termux.shell.command.runner.terminal.TermuxSession;
import androidx.test.platform.app.InstrumentationRegistry;

import org.junit.Test;
import org.junit.runner.RunWith;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/** Exercises a disposable failsafe shell while the terminal service outlives its activity client. */
@RunWith(AndroidJUnit4.class)
public class TermuxServiceLifecycleTest {

    private static final class BoundService implements ServiceConnection {
        final CountDownLatch connected = new CountDownLatch(1);
        TermuxService service;

        @Override public void onServiceConnected(ComponentName name, IBinder binder) {
            service = ((TermuxService.LocalBinder) binder).service;
            connected.countDown();
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            service = null;
        }
    }


    @Test
    public void runningFailsafeSessionSurvivesActivityClientUnbindAndServiceRebind() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        Intent intent = new Intent(context, TermuxService.class);
        BoundService firstConnection = new BoundService();
        BoundService secondConnection = new BoundService();
        boolean firstBound = false;
        boolean secondBound = false;

        try {
            // The service is explicitly started so it remains alive after the first client unbinds.
            assertNotNull(context.startService(intent));
            firstBound = context.bindService(intent, firstConnection, Context.BIND_AUTO_CREATE);
            assertTrue(firstBound);
            assertTrue("TermuxService binding timed out", firstConnection.connected.await(10, TimeUnit.SECONDS));
            TermuxService service = firstConnection.service;
            assertNotNull(service);

            // TerminalSession constructs a Handler and therefore must be created on the
            // Android main thread (the instrumentation runner thread has no Looper).
            AtomicReference<TermuxSession> createdSession = new AtomicReference<>();
            AtomicReference<Throwable> creationFailure = new AtomicReference<>();
            InstrumentationRegistry.getInstrumentation().runOnMainSync(() -> {
                try {
                    createdSession.set(service.createTermuxSession(null,
                        new String[]{"-c", "/system/bin/toybox sleep 60"}, null, "/", true,
                        "g5-background-probe"));
                } catch (Throwable failure) {
                    creationFailure.set(failure);
                }
            });
            if (creationFailure.get() != null) {
                throw new AssertionError("Failsafe shell creation failed on the main thread", creationFailure.get());
            }
            TermuxSession session = createdSession.get();
            assertNotNull("Disposable failsafe shell should start", session);
            long processStartDeadline = System.currentTimeMillis() + 5000L;
            while (!session.getTerminalSession().isRunning()
                && System.currentTimeMillis() < processStartDeadline) {
                Thread.sleep(100L);
            }
            assertTrue("Failsafe shell process should become active", session.getTerminalSession().isRunning());
            assertEquals(1, service.getTermuxSessionsSize());

            context.unbindService(firstConnection);
            firstBound = false;

            secondBound = context.bindService(intent, secondConnection, Context.BIND_AUTO_CREATE);
            assertTrue(secondBound);
            assertTrue("TermuxService rebind timed out", secondConnection.connected.await(10, TimeUnit.SECONDS));
            TermuxService reboundService = secondConnection.service;
            assertNotNull(reboundService);
            assertTrue("Service instance should remain alive while started", service == reboundService);
            assertEquals("Session registry should survive client unbind/rebind", 1,
                reboundService.getTermuxSessionsSize());
            assertTrue(reboundService.getTermuxSession(0).getTerminalSession().isRunning());
        } finally {
            if (secondBound) context.unbindService(secondConnection);
            if (firstBound) context.unbindService(firstConnection);
            // Do not stop the started service here. Its production onDestroy() path performs
            // process-wide shell cleanup and can terminate the instrumentation target process.
            // This test runs only in a disposable, wiped CI emulator, so the started service and
            // its short-lived failsafe shell are reclaimed when the emulator job ends.
        }
    }
}
