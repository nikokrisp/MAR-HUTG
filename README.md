# MAR-HUTG: Mutation-Guided Adaptive Routing for Hybrid Unit Test Generation

![Java](https://img.shields.io/badge/Java-11-orange)
![Python](https://img.shields.io/badge/Python-3.12-blue)
![Maven](https://img.shields.io/badge/Maven-3.x-red)
![JUnit](https://img.shields.io/badge/JUnit-4.13.2-green)
![Docker](https://img.shields.io/badge/Docker-Desktop%20%2F%20Compose-2496ED)

**MAR-HUTG** (*Mutation-Guided Adaptive Routing for Hybrid Unit Test Generation*) is a containerized, automated unit test generation pipeline that integrates **Search-Based Software Testing (EvoSuite 1.2.0)**, **Symbolic/Concolic Execution (Kex 0.0.8)**, and **Large Language Models (GPT-4o)** using mutation testing diagnostics from **PITest** and coverage instrumentation from **JaCoCo**.

## Overview

High code coverage (line/branch) does not guarantee strong fault-detection capability. Existing automated test generators exhibit complementary strengths and limitations:
- **EvoSuite (SBST)** achieves strong baseline coverage and high compilation rates, but often misses complex path constraints or subtle boundary assertions.
- **Kex (Symbolic/Concolic Execution)** targets strict path constraints and arithmetic conditions to reach uncovered branches with zero API cost, but can face scalability or object-instantiation limits on complex real-world classes.
- **LLMs (GPT-4o)** understand program semantics well and generate targeted assertions (oracles) to kill surviving mutants, but incur API token costs and require automated compilation/runtime repair.

Instead of running these techniques blindly in parallel, **MAR-HUTG** uses **PITest mutation status** as a diagnostic routing signal:

| Mutant Status (PITest) | Diagnosis | Routed Technique (Mode `P`) | Action |
| :--- | :--- | :--- | :--- |
| **`KILLED`** | Fault already detected | None | No further test generation needed |
| **`NO_COVERAGE`** (`UNCOVERED`) | Execution path not reached | **Kex 0.0.8** (Concolic Mode) | Solve path constraints to reach uncovered branches (zero token cost) |
| **`SURVIVED`** | Path covered, weak oracle/boundary | **GPT-4o** (Mutation Feedback) | Generate targeted JUnit 4 `@Test` methods using code summarization, mutation feedback, and automated repair |

## Experimental Configurations (Ablation Modes)

`run_benchmark.py` supports six controlled evaluation modes to compare adaptive routing (`P`) against standalone SBST and ablation baselines:

| Mode | Configuration | Routing / Generation Strategy |
| :--- | :--- | :--- |
| **`B0`** | EvoSuite Baseline | Initial SBST test suite $T_0$ (`DynaMOSA`, 120s budget) |
| **`B1`** | EvoSuite Matched-Budget | Standalone EvoSuite given total wall-clock budget equal to `B0 + P` |
| **`B2`** | SE-Only Augmentation | Routes all live mutants (`UNCOVERED` + `SURVIVED`) to **Kex 0.0.8** |
| **`B3`** | LLM-Only Augmentation | Routes all live mutants (`UNCOVERED` + `SURVIVED`) to **GPT-4o** |
| **`B4`** | Reverse Routing | Swaps `P`'s routing (`UNCOVERED` $\rightarrow$ GPT-4o, `SURVIVED` $\rightarrow$ Kex) |
| **`P`** | **MAR-HUTG (Proposed)** | **Diagnostic routing:** `UNCOVERED` $\rightarrow$ Kex 0.0.8, `SURVIVED` $\rightarrow$ GPT-4o |

## Architecture & Workflow

```mermaid
flowchart TD
    A["Class Under Test (CUT)"] --> B["1. Initial SBST (T₀)<br/>EvoSuite 1.2.0 (DynaMOSA, seed=1101)"]
    B --> C["2. Mutation & Coverage Analysis<br/>Maven: PITest (mutations.xml) + JaCoCo"]
    C --> D{"Stop Condition?<br/>100% MS / Converged /<br/>Iter = 4"}

    D -- Yes --> Z["Final Test Suite (T_final)<br/>+ 39-Column CSV Metrics"]
    D -- No --> E["3. Diagnostic Router (router.py)<br/>Partition Live Mutants (Mode P)"]

    E -- "KILLED" --> K["Skip (Already Detected)"]
    E -- "NO_COVERAGE (UNCOVERED)" --> F["4a. Symbolic Execution Route<br/>Kex 0.0.8 (Concolic Mode, 0 Tokens)"]
    E -- "SURVIVED" --> G["4b. LLM Route (GPT-4o, temp=0.0)<br/>Code Summary + Mutation Feedback"]

    F --> H["5. Validation & Stability Filter<br/>Maven Compile + 3x ExeFilter + Kill Check"]
    G --> I["5. Validation & Repair Loop<br/>Maven Test + Auto-Repair (--max-repair)<br/>+ 3x ExeFilter + Kill Check"]

    H --> J["6. Suite Merge & Seeded SBST<br/>T_(i+1) = T_i ∪ ΔT_i → EvoSuite Seeded Feedback"]
    I --> J
    J --> C

    style B fill:#e1f5fe,stroke:#0288d1,color:#000
    style F fill:#fff3e0,stroke:#f57c00,color:#000
    style G fill:#fce4ec,stroke:#c2185b,color:#000
    style J fill:#e8f5e9,stroke:#388e3c,color:#000
    style Z fill:#ede7f6,stroke:#512da8,color:#000
```

1. **Initial Test Suite Generation ($T_0$):** EvoSuite 1.2.0 (`DynaMOSA`, `-Dno_runtime_dependency=true`) generates a pure JUnit 4 baseline test suite with a fixed random seed (`seed=1101`).
2. **Mutation & Coverage Analysis:** Maven executes **JaCoCo** (`jacoco.xml` for line/branch coverage) and **PITest** (`mutations.xml` for mutant states).
3. **Adaptive Routing (`orchestrator/router.py`):** Parses `mutations.xml` and partitions mutants into `KILLED`, `UNCOVERED`, and `SURVIVED` according to the active mode.
4. **Targeted Generation:**
   - **Symbolic Execution Route (`orchestrator/validator.py`):** Invokes **Kex 0.0.8**, renames generated tests to `*_KexTest.java`, provisions helper utilities (`EqualityUtils`, `ReflectionUtils`), and validates them in isolation via Maven.
   - **LLM Route (`orchestrator/llm_generator.py`):** Invokes **GPT-4o** (`temperature=0.0`) in method-grouped batches (up to 5 mutants per prompt) using comment-stripped source code, behavioral summaries, existing tests, and line-level mutation feedback.
5. **Validation, Stability Filtering & Repair Loop (`orchestrator/validator.py`):** Candidate tests are compiled and executed via Maven. Compilation or runtime/assertion failures enter an automated repair loop (`--max-repair`). Passing test methods are verified across **3 consecutive runs** (`ExeFilter`) to eliminate flaky tests, and retained only if they kill at least one target mutant.
6. **Seeded SBST Feedback & Iterative Refinement (`orchestrator/pipeline.py`):** Accepted tests are merged ($T_{i+1} = T_i \cup \Delta T_i$), fed back as seeds into EvoSuite, and re-evaluated with PITest + JaCoCo. All 39 per-iteration metrics (coverage, mutation scores, mutant state transitions, token usage, and per-stage timings) are logged to CSV until reaching **100% Mutation Score**, convergence, or `MAX_ITERATIONS = 4`.

## Repository Structure

```text
MAR-HUTG/
├── orchestrator/
│   ├── router.py           # PITest mutations.xml parser & mutant-state router
│   ├── llm_generator.py    # Code summarization, mutation-guided prompting & repair (GPT-4o)
│   ├── validator.py        # Kex 0.0.8 integration, 3x flakiness filter & Maven repair loop
│   ├── pipeline.py         # End-to-end iterative hybrid orchestrator & seeded SBST feedback
│   └── run_benchmark.py    # Multi-mode benchmark runner & 39-column CSV metrics logger
├── benchmarks/
│   └── benchmarks_gitbug.json  # GitBug-Java benchmark manifest
├── sample-project/         # Maven Java 11 sample project (MSR-UTG)
├── results/                # Generated CSV metrics and execution logs (mounted volume)
├── Dockerfile              # Container image (Java 11, Maven, Python 3.12, EvoSuite, Kex)
├── docker-compose.yml      # Service definition (`mar-hutg`) & volume mounts
├── requirements.txt        # Python dependencies
└── README.md
```

---

## Setup & Usage with Docker / Docker Desktop (Recommended)

Using Docker avoids Java/Maven/Kex environment conflicts and works seamlessly on **Windows (Docker Desktop + WSL2)**, **macOS**, and **Linux**.

### Prerequisites
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (with WSL2 backend enabled on Windows) or Docker Engine + Compose v2.
- An OpenAI API key with access to `gpt-4o`.

### 1. Build & Start the Container

```bash
# 1. Clone the repository
git clone https://github.com/nikokrisp/MAR-HUTG
cd MAR-HUTG

# 2. Create a .env file with your OpenAI API key (or export it in your shell)
echo "OPENAI_API_KEY=your-openai-api-key" > .env

# 3. Build and start the container in detached mode
docker compose up -d --build
```

### 2. Running via Docker Desktop GUI

You can manage and run the pipeline directly from **Docker Desktop** without opening a separate terminal:

1. Open **Docker Desktop** and go to the **Containers** tab on the left sidebar.
2. Expand the project stack and verify that the **`mar-hutg`** container status is **Running** (green indicator).
3. Click **`mar-hutg`** $\rightarrow$ open the **`Exec`** tab to access the interactive container shell (`/workspace`).
4. Run any pipeline or benchmark command directly inside the `Exec` terminal, for example:
   ```bash
   python3 /workspace/app/orchestrator/run_benchmark.py \
     /workspace/app/benchmarks/benchmarks_gitbug.json \
     --modes B0 P B2 B3 B4 B1 --runs 1 --budget 120 --max-repair 1 \
     > /workspace/results/batch_run1.log 2>&1
   ```
5. Click the **`Bind mounts`** (or **`Files`**) tab to inspect mounted host paths—outputs written to `/workspace/results/` are automatically synced to your local `results/` directory.

> **Important (Single-Process Execution):** Do **not** launch multiple `run_benchmark.py` instances concurrently against the same project workspace. Parallel Maven/EvoSuite runs will collide on `src/test/java` and interleave rows in the CSV file. Always verify no residual Java/Python processes are running before starting a new batch:
> ```bash
> ps aux | grep -E "python3|java"
> ```

### 3. Running via CLI (`docker compose exec`)

To run a full benchmark batch detached in the background from your host terminal (WSL2/Linux/macOS):

```bash
# Launch a single background benchmark run
docker compose exec -d mar-hutg bash -c \
  "python3 /workspace/app/orchestrator/run_benchmark.py /workspace/app/benchmarks/benchmarks_gitbug.json \
  --modes B0 P B2 B3 B4 B1 --runs 1 --budget 120 --max-repair 1 \
  > /workspace/results/batch_run1.log 2>&1"

# Monitor progress safely (read-only)
tail -n 20 results/batch_run1.log
cat results/gitbug_metrics.csv
```

*(Note: If you need to install extra Python packages inside the Debian/Ubuntu container for custom analysis, pass `--break-system-packages`, e.g., `pip install --break-system-packages matplotlib tabulate`.)*

---

## Local Setup (Without Docker — Linux / WSL2)

- **OS:** Linux / WSL2 (Ubuntu 24.04 recommended)
- **Java:** OpenJDK 11 (`java -version`)
- **Build Tool:** Apache Maven 3.x
- **Python:** Python 3.12+
- **External Tools** (place in `~/research/tools/` or update paths in `validator.py`):
  - [EvoSuite 1.2.0](https://github.com/EvoSuite/evosuite/releases/tag/v1.2.0) (`evosuite-1.2.0.jar`)
  - [Kex 0.0.8](https://github.com/vorpal-research/kex/releases/tag/v0.0.8) (`kex.py`)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
export OPENAI_API_KEY="your-openai-api-key"
```

### Quick Start (Sample Project)

Example workflow on `org.example.ConstraintSolverDemo` (arithmetic path constraints + boundary conditions):

```bash
cd sample-project
mvn clean compile

# 1. Generate baseline tests with EvoSuite (DynaMOSA, no runtime dependency)
java -jar ~/research/tools/evosuite-1.2.0.jar \
  -class org.example.ConstraintSolverDemo \
  -projectCP target/classes \
  -Dalgorithm=DYNAMOSA \
  -Dsearch_budget=10 \
  -Dno_runtime_dependency=true \
  -Dtest_dir=src/test/java

# 2. Run initial PITest mutation analysis
mvn test org.pitest:pitest-maven:mutationCoverage \
  -DtargetClasses=org.example.ConstraintSolverDemo \
  -DtargetTests=org.example.ConstraintSolverDemo_ESTest

# 3. Run MAR-HUTG iterative hybrid pipeline
cd ..
python3 orchestrator/pipeline.py org.example.ConstraintSolverDemo
```

---

## Experimental Results

### 1. Proof-of-Concept (Sample Project)

| Class Under Test | Baseline (EvoSuite) | After MAR-HUTG (`P`) | Routed Path Triggered |
| :--- | :--- | :--- | :--- |
| `EligibilityChecker` | Line: 100%, MS: **88.0%** (7/8) | Line: 100%, MS: **100.0%** (8/8) | `SURVIVED` $\rightarrow$ GPT-4o |
| `ConstraintSolverDemo` | Line: 50%, MS: **11.1%** (1/9) | Line: 100%, MS: **100.0%** (9/9) | `UNCOVERED` $\rightarrow$ Kex, `SURVIVED` $\rightarrow$ GPT-4o |

### 2. GitBug-Java Controlled Evaluation (4 Completed CUTs, 49 Mutants)

Evaluated across 4 GitBug-Java classes (`PropertyListBuilder`, `CommentsConfiguration`, `OrderByOperator`, `app.DBApp`) using a single controlled run (`seed=1101`, `temperature=0.0`, `--budget 120`, `--max-repair 1`):

| Mode | Killed / Total | Micro MS (%) | Macro Mean MS (%) | Total LLM Tokens | Key Takeaway |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **`B0`** (EvoSuite 120s) | 0 / 49 | 0.00% | 0.00% | 0 | Struggles with complex setup & weak oracles |
| **`B1`** (EvoSuite Matched) | 0 / 49 | 0.00% | 0.00% | 0 | Extra SBST time alone yields no mutation gain |
| **`B2`** (SE-Only) | 1 / 49 | 2.04% | 25.00% | 0 | Kills `CommentsConfiguration` mutant at zero token cost |
| **`P`** (**MAR-HUTG**) | 1 / 49 | 2.04% | 25.00% | **1,915** | Achieves 100% MS on `CommentsConfiguration` with **98.7% fewer tokens** than `B3`; limited on 0%-coverage CUTs without SE$\rightarrow$LLM fallback |
| **`B3`** (LLM-Only) | 6 / 49 | 12.24% | 31.20% | 145,383 | Penetrates cold-start CUTs (`PropertyListBuilder`, `DBApp`) at high token cost |
| **`B4`** (Reverse Routing) | **7 / 49** | **14.29%** | **32.29%** | 137,076 | Highest total kills; highlights value of LLM fallback when SE yields 0 valid tests |

## Citation

If you use this pipeline in your research, please cite:

```bibtex
@misc{mar_hutg_2026,
  title  = {Mutation-Guided Adaptive Routing for Hybrid Unit Test Generation Using Large Language Models, Search-Based Testing, and Symbolic Execution},
  author = {nikokrisp},
  year   = {2026},
  url    = {[MAR-HUTG](https://github.com/nikokrisp/MAR-HUTG/)}
}
```
