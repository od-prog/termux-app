package com.termux.app.activities;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

public class ResourceDashboardMetricsTest {

    @Test
    public void parsesLinuxCpuCountersIncludingIdleAndIoWait() {
        ResourceDashboardMetrics.CpuSnapshot snapshot =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu  100 2 30 400 20 5 3 1");
        assertEquals(561L, snapshot.total);
        assertEquals(420L, snapshot.idle);
    }

    @Test
    public void computesBusyCpuPercentageFromCounterDeltas() {
        ResourceDashboardMetrics.CpuSnapshot before =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu 100 0 50 800 50 0 0 0");
        ResourceDashboardMetrics.CpuSnapshot after =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu 150 0 70 830 50 0 0 0");
        assertEquals(70, ResourceDashboardMetrics.calculateCpuPercent(before, after));
    }

    @Test
    public void excludesGuestCountersAlreadyIncludedInUserAndNice() {
        ResourceDashboardMetrics.CpuSnapshot snapshot =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu 100 0 50 800 50 0 0 0 25 5");
        assertEquals(1000L, snapshot.total);
        assertEquals(850L, snapshot.idle);
    }

    @Test
    public void rejectsMalformedOrNonMonotonicCpuCounters() {
        assertNull(ResourceDashboardMetrics.parseCpuSnapshot("cpu"));
        assertNull(ResourceDashboardMetrics.parseCpuSnapshot("cpu 1 2 invalid 4"));
        assertNonMonotonicCountersAreRejected();
    }

    private void assertNonMonotonicCountersAreRejected() {
        ResourceDashboardMetrics.CpuSnapshot before =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu 100 0 50 800 50");
        ResourceDashboardMetrics.CpuSnapshot after =
            ResourceDashboardMetrics.parseCpuSnapshot("cpu 90 0 50 800 50");
        assertEquals(-1, ResourceDashboardMetrics.calculateCpuPercent(before, after));
    }
}
