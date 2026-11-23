package org.example;

public class BitAccessValidator {
    public String validate(int token, int level) {
        if ((token ^ 0x5A5A) == 123456) {
            if (level >= 10) {
                return "ADMIN_GRANTED";
            }
            return "USER_GRANTED";
        }
        return "DENIED";
    }
}