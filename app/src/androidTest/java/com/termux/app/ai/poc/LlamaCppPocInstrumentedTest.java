package com.termux.app.ai.poc;

import android.content.Context;
import android.os.Build;
import android.os.Debug;
import android.os.PowerManager;
import android.util.Log;

import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.ext.junit.runners.AndroidJUnit4;

import org.json.JSONArray;
import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.BufferedInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

@RunWith(AndroidJUnit4.class)
public class LlamaCppPocInstrumentedTest {
    private static final String TAG = "CZ_G6_POC";
    private static final String MODEL_URL =
            "https://huggingface.co/unsloth/SmolLM2-135M-Instruct-GGUF/resolve/" +
            "8637628433dc3df4a2d363adc89e4c3917f299dc/" +
            "SmolLM2-135M-Instruct-Q4_K_M.gguf";
    private static final String MODEL_SHA256 =
            "ed5fa30c487b282ec156c29062f1222e5c20875a944ac98289dbd242e947f747";
    private static final long MODEL_SIZE = 105454144L;
    private static final String MODEL_REVISION = "8637628433dc3df4a2d363adc89e4c3917f299dc";
    private static final int CONTEXT_SIZE = 512;

    @Test
    public void loadsStreamsCancelsAndReleasesNativeResources() throws Exception {
        Context context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        JSONObject report = new JSONObject();
        JSONArray snapshots = new JSONArray();
        report.put("schema", "cz-g6-arm64-inference-poc-v1");
        report.put("llama_cpp_version", "v1.3.0");
        report.put("llama_cpp_commit", "f1abd29bce8675f9c57a8d970e8a520b37f87b2a");
        report.put("model", "SmolLM2-135M-Instruct-Q4_K_M.gguf");
        report.put("model_revision", MODEL_REVISION);
        report.put("model_sha256", MODEL_SHA256);
        report.put("model_license", "Apache-2.0");
        report.put("context_tokens", CONTEXT_SIZE);
        report.put("device_manufacturer", Build.MANUFACTURER);
        report.put("device_model", Build.MODEL);
        report.put("android_api", Build.VERSION.SDK_INT);
        report.put("abi", Build.SUPPORTED_ABIS.length == 0 ? "unknown" : Build.SUPPORTED_ABIS[0]);
        report.put("runtime", "llama.cpp CPU backend; Android NDK; JNI");

        assertTrue("This proof must execute on ARM64", Build.SUPPORTED_ABIS.length > 0 &&
                "arm64-v8a".equals(Build.SUPPORTED_ABIS[0]));

        File model = obtainVerifiedModel(context);
        report.put("model_bytes", model.length());
        snapshots.put(snapshot(context, "before-load"));

        StringBuilder streamed = new StringBuilder();
        AtomicInteger streamedTokens = new AtomicInteger();
        NativeInference normal = new NativeInference(model, CONTEXT_SIZE, 2);
        snapshots.put(snapshot(context, "after-load"));
        try {
            int result = normal.generate(
                    "<|im_start|>user\nSay hello in one short sentence.<|im_end|>\n<|im_start|>assistant\n",
                    24,
                    token -> {
                        streamed.append(token);
                        streamedTokens.incrementAndGet();
                    });
            assertEquals("Normal generation should finish within its token budget",
                    NativeInference.RESULT_COMPLETE, result);
            assertTrue("JNI must stream at least one token", streamedTokens.get() > 0);
            assertFalse("Generated text must not be empty", streamed.toString().trim().isEmpty());
            report.put("streamed_token_callbacks", streamedTokens.get());
            report.put("streamed_text", streamed.toString());
            snapshots.put(snapshot(context, "after-normal-generation-before-unload"));
        } finally {
            normal.close();
        }
        awaitNoLiveEngines();
        snapshots.put(snapshot(context, "after-normal-unload"));

        NativeInference cancellable = new NativeInference(model, CONTEXT_SIZE, 2);
        ExecutorService executor = Executors.newSingleThreadExecutor();
        CountDownLatch firstToken = new CountDownLatch(1);
        CountDownLatch allowTokenCallbackToReturn = new CountDownLatch(1);
        try {
            AtomicInteger cancellationTokenCount = new AtomicInteger();
            Future<Integer> generation = executor.submit(() -> cancellable.generate(
                    "<|im_start|>user\nWrite a long story with many sentences about a robot exploring a library.<|im_end|>\n" +
                    "<|im_start|>assistant\n",
                    512,
                    token -> {
                        cancellationTokenCount.incrementAndGet();
                        firstToken.countDown();
                        try {
                            if (!allowTokenCallbackToReturn.await(180, TimeUnit.SECONDS)) {
                                throw new AssertionError("Test did not release the first token callback");
                            }
                        } catch (InterruptedException error) {
                            Thread.currentThread().interrupt();
                            throw new AssertionError("First token callback was interrupted", error);
                        }
                    }));

            assertTrue("Generation did not produce a token in 45 seconds",
                    firstToken.await(180, TimeUnit.SECONDS));
            cancellable.cancel();
            allowTokenCallbackToReturn.countDown();
            int cancelResult = generation.get(180, TimeUnit.SECONDS);
            assertEquals("Cancellation must be observed by the native generation loop",
                    NativeInference.RESULT_CANCELLED, cancelResult);
            assertTrue(cancellationTokenCount.get() > 0);
            report.put("cancel_result", cancelResult);
            report.put("tokens_before_cancel", cancellationTokenCount.get());
            snapshots.put(snapshot(context, "after-cancel-before-unload"));
        } finally {
            cancellable.cancel();
            allowTokenCallbackToReturn.countDown();
            executor.shutdownNow();
            cancellable.close();
        }
        awaitNoLiveEngines();
        snapshots.put(snapshot(context, "after-cancel-and-unload"));

        report.put("live_native_engines_after_unload", NativeInference.liveEngineCount());
        report.put("native_proc_status_after_unload", NativeInference.processMemoryStats());
        report.put("snapshots", snapshots);
        assertEquals("All model/context/batch/sampler owners must be released",
                0L, NativeInference.liveEngineCount());

        File reportFile = new File(context.getFilesDir(), "g6-inference-poc-report.json");
        try (FileOutputStream output = new FileOutputStream(reportFile)) {
            output.write(report.toString(2).getBytes("UTF-8"));
            output.flush();
        }
        Log.i(TAG, "REPORT_FILE=" + reportFile.getAbsolutePath());
        Log.i(TAG, "REPORT=" + report.toString());
    }

    private static File obtainVerifiedModel(Context context) throws Exception {
        File model = new File(context.getCacheDir(), "SmolLM2-135M-Instruct-Q4_K_M.gguf");
        if (model.isFile() && model.length() == MODEL_SIZE &&
                MODEL_SHA256.equals(sha256(model))) {
            return model;
        }
        if (model.exists() && !model.delete()) {
            throw new AssertionError("Cannot remove stale partial GGUF: " + model);
        }

        HttpURLConnection connection = (HttpURLConnection) new URL(MODEL_URL).openConnection();
        connection.setInstanceFollowRedirects(true);
        connection.setConnectTimeout(30000);
        connection.setReadTimeout(120000);
        connection.setRequestProperty("User-Agent", "CZ-G6-ARM64-Inference-POC/1.0");
        try {
            int status = connection.getResponseCode();
            assertEquals("Pinned Hugging Face model download must return HTTP 200", 200, status);
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long bytes = 0;
            try (InputStream input = new BufferedInputStream(connection.getInputStream());
                 FileOutputStream output = new FileOutputStream(model)) {
                byte[] buffer = new byte[1024 * 1024];
                int read;
                while ((read = input.read(buffer)) != -1) {
                    bytes += read;
                    if (bytes > MODEL_SIZE) throw new AssertionError("Model download exceeded pinned size");
                    digest.update(buffer, 0, read);
                    output.write(buffer, 0, read);
                }
                output.flush();
            }
            assertEquals("Downloaded GGUF size differs from pinned LFS metadata", MODEL_SIZE, bytes);
            String actual = toHex(digest.digest());
            assertEquals("Downloaded GGUF SHA-256 mismatch", MODEL_SHA256, actual);
            return model;
        } catch (Exception error) {
            if (model.exists()) model.delete();
            throw error;
        } finally {
            connection.disconnect();
        }
    }

    private static String sha256(File file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream input = new BufferedInputStream(new java.io.FileInputStream(file))) {
            byte[] buffer = new byte[1024 * 1024];
            int read;
            while ((read = input.read(buffer)) != -1) digest.update(buffer, 0, read);
        }
        return toHex(digest.digest());
    }

    private static String toHex(byte[] bytes) {
        StringBuilder result = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) result.append(String.format(Locale.ROOT, "%02x", value & 0xff));
        return result.toString();
    }

    private static JSONObject snapshot(Context context, String label) throws Exception {
        Debug.MemoryInfo memoryInfo = new Debug.MemoryInfo();
        Debug.getMemoryInfo(memoryInfo);
        JSONObject item = new JSONObject();
        item.put("label", label);
        item.put("process_pss_kb", Debug.getPss());
        item.put("native_heap_allocated_bytes", Debug.getNativeHeapAllocatedSize());
        item.put("native_heap_free_bytes", Debug.getNativeHeapFreeSize());
        item.put("memory_info_total_pss_kb", memoryInfo.getTotalPss());
        item.put("live_native_engines", NativeInference.liveEngineCount());
        item.put("native_proc_status", NativeInference.processMemoryStats());

        PowerManager power = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
        if (power != null && Build.VERSION.SDK_INT >= 29) {
            item.put("thermal_status", power.getCurrentThermalStatus());
            if (Build.VERSION.SDK_INT >= 30) {
                try {
                    float headroom = power.getThermalHeadroom(10);
                    item.put("thermal_headroom_10s", Float.isNaN(headroom) ? JSONObject.NULL : headroom);
                } catch (RuntimeException unsupported) {
                    item.put("thermal_headroom_10s", JSONObject.NULL);
                    item.put("thermal_headroom_error", unsupported.getClass().getSimpleName());
                }
            }
        } else {
            item.put("thermal_status", JSONObject.NULL);
        }
        return item;
    }

    private static void awaitNoLiveEngines() throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (NativeInference.liveEngineCount() != 0 && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        assertEquals("Native engine destructor did not run after close", 0L,
                NativeInference.liveEngineCount());
    }
}
