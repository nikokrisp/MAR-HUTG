package org.example;

import org.junit.Test;
import static org.junit.Assert.*;

public class EligibilityChecker_LLMTest {

    @Test
    public void checkStatus_ExperienceExactlyFiveWithPermitTest() {
        EligibilityChecker eligibilityChecker = new EligibilityChecker();
        String result = eligibilityChecker.checkStatus(18, 5, true);
        assertEquals("STANDARD_APPROVED", result);
    }

    @Test
    public void checkStatus_ExperienceExactlyFiveWithoutPermitTest() {
        EligibilityChecker eligibilityChecker = new EligibilityChecker();
        String result = eligibilityChecker.checkStatus(18, 5, false);
        assertEquals("STANDARD_APPROVED", result);
    }
}