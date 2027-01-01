package com.termux.app.ai.poc;

import java.io.File;
import java.util.concurrent.atomic.AtomicLong;

/** UI-free G6 native inference proof-of-concept wrapper. Run generation off the main thread. */
public final class NativeInference implements AutoCloseable {
    public static final int RESULT_COMPLETE = 0;
    public static final int RESULT_CANCELLED = 1;
    public static final int RESULT_ERROR = -1;

    static {
        System.loadLibrary("czai-poc");
    }

    public interface TokenListener {
        void onToken(String token);
    }

    private final AtomicLong handle = new AtomicLong(0);

    public NativeInference(File modelFile, int contextSize, int threads) {
        if (modelFile == null || !modelFile.isFile() || !modelFile.canRead()) {
            throw new IllegalArgumentException("GGUF model must be a readable file");
        }
        long created = nativeCreate(modelFile.getAbsolutePath(), contextSize, threads);
        if (created == 0) throw new IllegalStateException(nativeLastError());
        handle.set(created);
    }

    public int generate(String prompt, int maxTokens, TokenListener listener) {
        long current = handle.get();
        if (current == 0) throw new IllegalStateException("Inference engine is closed");
        return nativeGenerate(current, prompt, maxTokens, listener);
    }

    public void cancel() {
        long current = handle.get();
        if (current != 0) nativeCancel(current);
    }

    @Override
    public void close() {
        long current = handle.getAndSet(0);
        if (current != 0) nativeDestroy(current);
    }

    public static long liveEngineCount() { return nativeLiveEngineCount(); }
    public static String processMemoryStats() { return nativeProcessMemoryStats(); }

    private static native long nativeCreate(String modelPath, int contextSize, int threads);
    private static native int nativeGenerate(long handle, String prompt, int maxTokens, TokenListener listener);
    private static native void nativeCancel(long handle);
    private static native void nativeDestroy(long handle);
    private static native String nativeLastError();
    private static native long nativeLiveEngineCount();
    private static native String nativeProcessMemoryStats();
}
