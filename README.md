# MAR-HUTG: Mutation-Guided Adaptive Routing for Hybrid Unit Test Generation

![Java](https://img.shields.io/badge/Java-11-orange)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Maven](https://img.shields.io/badge/Maven-3.x-red)
![JUnit](https://img.shields.io/badge/JUnit-4.13.2-green)

**MAR-HUTG** (*Mutation-Guided Adaptive Routing for Hybrid Unit Test Generation*) is an automated unit test generation pipeline that integrates **Search-Based Software Testing (EvoSuite 1.2.0)**, **Symbolic/Concolic Execution (Kex 0.0.8)**, and **Large Language Models (GPT-4o)** using mutation testing diagnostics from **PITest**.

## Overview

High code coverage (line/branch) does not guarantee strong fault-detection capability. Existing automated test generators also exhibit complementary strengths and weaknesses:
* **EvoSuite (SBST)** achieves strong baseline coverage and high compilation rates, but can miss complex path constraints or subtle boundary assertions.
* **Kex (Symbolic/Concolic Execution)** excels at solving strict path constraints and bit-level/arithmetic conditions to reach uncovered branches, but can struggle with oracle quality or scalability.
* **LLMs (GPT-4o)** understand program semantics well and generate targeted assertions (oracles) to kill surviving mutants, but suffer from lower raw compilation rates.

Instead of running these techniques blindly in parallel, **MAR-HUTG** uses **PITest mutation status** as a diagnostic routing signal:

| Mutant Status (PITest) | Diagnosis | Routed Technique | Action |
| :--- | :--- | :--- | :--- |
| **`KILLED`** | Fault already detected | None | No further test generation needed |
| **`NO_COVERAGE`** (`UNCOVERED`) | Execution path not reached | **Kex 0.0.8** (Concolic Mode) | Solve path constraints to reach uncovered branches (falls back to LLM if Kex yields no valid tests) |
| **`SURVIVED`** | Path covered, weak oracle/boundary | **GPT-4o** (Mutation Feedback) | Generate targeted JUnit 4 `@Test` methods using code summarization + mutation feedback + automated repair loop |

## Architecture & Workflow

1. **Initial Test Suite Generation:** EvoSuite 1.2.0 (`DynaMOSA`, `-Dno_runtime_dependency=true`) generates a pure JUnit 4 baseline test suite.
2. **Mutation & Coverage Analysis:** Maven executes JaCoCo (line/branch coverage) and PITest (`mutations.xml`).
3. **Adaptive Routing (`orchestrator/router.py`):** Parses `mutations.xml` and partitions mutants into `KILLED`, `UNCOVERED`, and `SURVIVED`.
4. **Targeted Generation:**
   * `UNCOVERED` mutants trigger **Kex 0.0.8** (`orchestrator/validator.py`), which generates Java tests, renames them to `*_KexTest.java`, copies Kex helper utilities (`EqualityUtils`, `ReflectionUtils`), and validates each test in isolation via Maven.
   * `SURVIVED` mutants trigger **GPT-4o** (`orchestrator/llm_generator.py`) with comment-stripped source code, LLM-generated behavior summarization, existing tests, and line-level mutation feedback (`temperature=0.0`).
5. **Validation & Repair Loop (`orchestrator/validator.py`):** Candidate LLM tests are compiled and executed against the original program (`mvn test`). Compilation or assertion errors are automatically classified and repaired before integration.
6. **Iterative Refinement (`orchestrator/pipeline.py`):** Validated tests are merged ($T_{i+1} = T_i \cup \Delta T_i$) and re-evaluated with PITest until reaching **100% Mutation Score**, convergence, or `MAX_ITERATIONS = 4`.

## Repository Structure

```text
MAR-HUTG/
├── orchestrator/
│   ├── router.py           # PITest mutations.xml parser & mutant-state router
│   ├── llm_generator.py    # Code summarization, mutation-guided prompting, & repair (GPT-4o)
│   ├── validator.py        # Kex 0.0.8 integration & Maven validation/repair loop
│   └── pipeline.py         # End-to-end iterative hybrid orchestrator
├── benchmarks/             # Benchmark manifests (e.g., GitBug-Java)
├── sample-project/         # Maven Java 11 sample project (MSR-UTG)
├── requirements.txt        # Python dependencies
└── README.md
