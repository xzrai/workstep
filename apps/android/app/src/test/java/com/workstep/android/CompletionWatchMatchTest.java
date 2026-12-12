package com.workstep.android;

import static org.junit.Assert.*;
import org.junit.Test;

public class CompletionWatchMatchTest {
    @Test
    public void replayOverlapsTheWatchStartAndLastCompletedBatch() {
        assertEquals(120.5, CompletionWatchMatch.since(180500, 0), 0.001);
        assertEquals(240.0, CompletionWatchMatch.since(180500, 300), 0.001);
        assertEquals(0.0, CompletionWatchMatch.since(0, 0), 0.001);
    }

    @Test
    public void previousReplyCannotConsumeANewPendingWatchDuringReplay() {
        assertFalse(CompletionWatchMatch.pending(true, 100, 101000));
        assertFalse(CompletionWatchMatch.pending(true, 0, 101000));
        assertTrue(CompletionWatchMatch.pending(true, 102, 101000));
        assertTrue(CompletionWatchMatch.pending(false, 0, 101000));
    }
}
