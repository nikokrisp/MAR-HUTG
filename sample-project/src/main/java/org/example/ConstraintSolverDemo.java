package org.example;

public class ConstraintSolverDemo {
    public String evaluate(int a, int b, int c) {
        // Solusi eksak: a = 71212, b = 28788 (tidak ada di constant pool)
        if ((a + b) == 100000 && (a - b) == 42424) {
            if (c >= 50) {
                return "HIGH_MATCH";
            }
            return "LOW_MATCH";
        }
        return "NO_MATCH";
    }
}