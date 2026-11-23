package org.example;

public class EligibilityChecker {
    public String checkStatus(int age, int experienceYears, boolean hasSpecialPermit) {
        if (age >= 18) {
            if (experienceYears > 5 && hasSpecialPermit) {
                return "SENIOR_APPROVED";
            }
            return "STANDARD_APPROVED";
        }
        return "REJECTED";
    }
}