package com.termux.terminal;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;

import org.junit.Test;
import org.junit.runner.RunWith;

import androidx.test.ext.junit.runners.AndroidJUnit4;

/** Runs the terminal core against a real Android runtime on a disposable emulator. */
@RunWith(AndroidJUnit4.class)
public class TerminalRegressionInstrumentedTest {

    private static final class RecordingOutput extends TerminalOutput {
        final StringBuilder written = new StringBuilder();

        @Override public void write(byte[] data, int offset, int count) {
            written.append(new String(data, offset, count, StandardCharsets.UTF_8));
        }
        @Override public void titleChanged(String oldTitle, String newTitle) { }
        @Override public void onCopyTextToClipboard(String text) { }
        @Override public void onPasteTextFromClipboard() { }
        @Override public void onBell() { }
        @Override public void onColorsChanged() { }
    }


    private static TerminalSessionClient testClient() {
        return new TerminalSessionClient() {
            @Override public void onTextChanged(TerminalSession session) { }
            @Override public void onTitleChanged(TerminalSession session) { }
            @Override public void onSessionFinished(TerminalSession session) { }
            @Override public void onCopyTextToClipboard(TerminalSession session, String text) { }
            @Override public void onPasteTextFromClipboard(TerminalSession session) { }
            @Override public void onBell(TerminalSession session) { }
            @Override public void onColorsChanged(TerminalSession session) { }
            @Override public void onTerminalCursorStateChange(boolean state) { }
            @Override public void setTerminalShellPid(TerminalSession session, int pid) { }
            @Override public Integer getTerminalCursorStyle() {
                return TerminalEmulator.TERMINAL_CURSOR_STYLE_BLOCK;
            }
            @Override public void logError(String tag, String message) { }
            @Override public void logWarn(String tag, String message) { }
            @Override public void logInfo(String tag, String message) { }
            @Override public void logDebug(String tag, String message) { }
            @Override public void logVerbose(String tag, String message) { }
            @Override public void logStackTraceWithMessage(String tag, String message, Exception e) { }
            @Override public void logStackTrace(String tag, Exception e) { }
        };
    }

    @Test
    public void terminalRetainsUtf8AcrossInputChunksAndResizes() {
        RecordingOutput output = new RecordingOutput();
        TerminalEmulator terminal = new TerminalEmulator(output, 40, 4, 8, 16, 100, testClient());
        byte[] text = "CZ terminal λ".getBytes(StandardCharsets.UTF_8);

        // Split the multi-byte lambda character across appends to exercise streaming UTF-8 state.
        terminal.append(text, text.length - 1);
        byte[] finalByte = Arrays.copyOfRange(text, text.length - 1, text.length);
        terminal.append(finalByte, finalByte.length);

        assertTrue(terminal.getScreen().getTranscriptText().contains("CZ terminal λ"));
        terminal.resize(52, 6, 9, 18);
        assertEquals(52, terminal.getColumns());
        assertEquals(6, terminal.getRows());
    }

    @Test
    public void bracketedPasteAndControlCharacterFilteringRemainStable() {
        RecordingOutput output = new RecordingOutput();
        TerminalEmulator terminal = new TerminalEmulator(output, 40, 4, 8, 16, 100, null);

        terminal.append("\u001b[?2004h".getBytes(StandardCharsets.UTF_8), 8);
        terminal.paste("first\nsecond\u001b");

        assertEquals("\u001b[200~first\rsecond\u001b[201~", output.written.toString());
    }

    @Test
    public void terminalResetAllowsSubsequentOutput() {
        RecordingOutput output = new RecordingOutput();
        TerminalEmulator terminal = new TerminalEmulator(output, 20, 3, 8, 16, 100, null);

        byte[] beforeReset = "discarded".getBytes(StandardCharsets.UTF_8);
        terminal.append(beforeReset, beforeReset.length);
        terminal.reset();
        byte[] afterReset = "CZ ready".getBytes(StandardCharsets.UTF_8);
        terminal.append(afterReset, afterReset.length);

        assertTrue(terminal.getScreen().getTranscriptText().contains("CZ ready"));
    }
}
