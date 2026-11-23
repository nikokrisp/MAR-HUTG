package org.example;

import org.junit.Test;
import static org.junit.Assert.*;

public class ConstraintSolverDemo_LLM_Iter1Test {

    @Test
    public void evaluateAdditionMutationTest() {
        ConstraintSolverDemo solver = new ConstraintSolverDemo();
        // This test checks if the addition mutation is caught
        // Original condition: (a + b) == 100000
        // Mutated condition: (a - b) == 100000
        // Using values that satisfy the original condition but not the mutated one
        int a = 71212;
        int b = 28788;
        int c = 50;
        String result = solver.evaluate(a, b, c);
        assertEquals("HIGH_MATCH", result);
    }

    @Test
    public void evaluateSubtractionMutationTest() {
        ConstraintSolverDemo solver = new ConstraintSolverDemo();
        // This test checks if the subtraction mutation is caught
        // Original condition: (a - b) == 42424
        // Mutated condition: (a + b) == 42424
        // Using values that satisfy the original condition but not the mutated one
        int a = 71212;
        int b = 28788;
        int c = 50;
        String result = solver.evaluate(a, b, c);
        assertEquals("HIGH_MATCH", result);
    }

    @Test
    public void evaluateRemoveConditionalMutationTest1() {
        ConstraintSolverDemo solver = new ConstraintSolverDemo();
        // This test checks if the removal of the conditional mutation is caught
        // Original condition: (a + b) == 100000 && (a - b) == 42424
        // Mutated condition: false
        // Using values that satisfy the original condition
        int a = 71212;
        int b = 28788;
        int c = 50;
        String result = solver.evaluate(a, b, c);
        assertEquals("HIGH_MATCH", result);
    }

    @Test
    public void evaluateRemoveConditionalMutationTest2() {
        ConstraintSolverDemo solver = new ConstraintSolverDemo();
        // This test checks if the removal of the conditional mutation is caught
        // Original condition: (a + b) == 100000 && (a - b) == 42424
        // Mutated condition: false
        // Using values that satisfy the original condition
        int a = 71212;
        int b = 28788;
        int c = 49;
        String result = solver.evaluate(a, b, c);
        assertEquals("LOW_MATCH", result);
    }
}