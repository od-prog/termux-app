package com.termux.app.activities;

/** Small, side-effect-free helpers for interpreting Linux CPU counters. */
final class ResourceDashboardMetrics {

    static final class CpuSnapshot {
        final long total;
        final long idle;

        CpuSnapshot(long total, long idle) {
            this.total = total;
            this.idle = idle;
        }
    }

    private ResourceDashboardMetrics() { }

    static CpuSnapshot parseCpuSnapshot(String line) {
        if (line == null) return null;
        String[] fields = line.trim().split("\\s+");
        if (fields.length < 5 || !"cpu".equals(fields[0])) return null;

        long total = 0;
        long idle = 0;
        try {
            // Linux guest and guest_nice counters are already included in user/nice.
            // Exclude them from the total to avoid double counting on kernels that expose them.
            for (int i = 1; i < Math.min(fields.length, 9); i++) {
                long value = Long.parseLong(fields[i]);
                if (value < 0) return null;
                total += value;
                if (i == 4 || i == 5) idle += value; // idle + iowait
            }
        } catch (NumberFormatException e) {
            return null;
        }
        return new CpuSnapshot(total, idle);
    }

    static int calculateCpuPercent(CpuSnapshot previous, CpuSnapshot current) {
        if (previous == null || current == null) return -1;
        long totalDelta = current.total - previous.total;
        long idleDelta = current.idle - previous.idle;
        if (totalDelta <= 0 || idleDelta < 0 || idleDelta > totalDelta) return -1;
        return (int) Math.round(100.0 * (totalDelta - idleDelta) / totalDelta);
    }
}
