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
import java.lang.Integer;

public class ConstraintSolverDemo_evaluate_16962529643_KexTest {
    @Rule public Timeout globalTimeout = new Timeout(10, TimeUnit.SECONDS);
     Object term1;
     Object term2;
     Object term4;
     Object term6;
     Object term25;

    public ConstraintSolverDemo_evaluate_16962529643_KexTest() {
    }

    public <T> T unknown() {
        throw new IllegalStateException();
    }

    @Before
    public void setup() throws Throwable {
        term1 = newInstance(Class.forName("org.example.ConstraintSolverDemo"));
        term2 = new Integer(568599855);
        term4 = new Integer(1162663216);
        term6 = new Integer(1484323161);
        term25 = newInstance(Class.forName("org.example.ConstraintSolverDemo"));
    }

    @Test
    public void test() throws Throwable, Throwable {
        Class<?> klass = Class.forName("org.example.ConstraintSolverDemo");
        Class<?>[] argTypes = new Class<?>[3];
        argTypes[0] = int.class;
        argTypes[1] = int.class;
        argTypes[2] = int.class;
        Object[] args = new Object[3];
        args[0] = term2;
        args[1] = term4;
        args[2] = term6;
        Object retValue = callMethod(klass, "evaluate", argTypes, term1, args);
        assertTrue(recursiveEquals(term1, term25));
        assertTrue(recursiveEquals(term2, 568599855));
        assertTrue(recursiveEquals(term4, 1162663216));
        assertTrue(recursiveEquals(term6, 1484323161));
        assertTrue(recursiveEquals(retValue, "NO_MATCH"));
    }

};


