package org.example;

import java.lang.Throwable;
import java.lang.IllegalStateException;
import org.junit.Test;
import org.junit.Rule;
import org.junit.rules.Timeout;
import java.util.concurrent.TimeUnit;
import org.junit.Before;
import java.lang.Class;
import java.lang.reflect.Method;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Array;
import java.util.Arrays;
import java.util.stream.Stream;
import java.util.stream.Collectors;
import static org.example.ReflectionUtils.*;
import static org.junit.Assert.assertTrue;
import static org.example.EqualityUtils.*;

public class ConstraintSolverDemo_evaluate_16962529647_KexTest {
    @Rule public Timeout globalTimeout = new Timeout(10, TimeUnit.SECONDS);
     Object term227;
     Object term246;

    public ConstraintSolverDemo_evaluate_16962529647_KexTest() {
    }

    public <T> T unknown() {
        throw new IllegalStateException();
    }

    @Before
    public void setup() throws Throwable {
        term227 = newInstance(Class.forName("org.example.ConstraintSolverDemo"));
        term246 = newInstance(Class.forName("org.example.ConstraintSolverDemo"));
    }

    @Test
    public void test() throws Throwable, Throwable {
        Class<?> klass = Class.forName("org.example.ConstraintSolverDemo");
        Class<?>[] argTypes = new Class<?>[3];
        argTypes[0] = int.class;
        argTypes[1] = int.class;
        argTypes[2] = int.class;
        Object[] args = new Object[3];
        args[0] = 71212;
        args[1] = 28788;
        args[2] = 0;
        Object retValue = callMethod(klass, "evaluate", argTypes, term227, args);
        assertTrue(recursiveEquals(term227, term246));
        assertTrue(recursiveEquals(retValue, "LOW_MATCH"));
    }

};


