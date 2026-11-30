import glob
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from llm_generator import (
    MAX_MUTANTS_PER_PROMPT,
    consume_llm_counters,
    generate_mutation_guided_test,
    judge_equivalent_mutants,
    reset_llm_counters,
)
from metrics_logger import append_experiment_row
from router import (
    find_latest_mutations_xml,
    group_mutants_by_method,
    parse_and_route_mutants,
)
from validator import (
    _remove_compiled_classes,
    _run_mvn_test_stable,
    run_and_integrate_kex,
    validate_and_repair_llm_test,
)

DEFAULT_PROJECT_DIR = os.environ.get(
    "PROJECT_DIR",
    "/workspace/app/sample-project"
    if os.path.exists("/workspace/app/sample-project")
    else os.path.expanduser("~/research/projects/MSR-UTG"),
)
DEFAULT_CSV_PATH = os.environ.get(
    "CSV_OUT",
    "/workspace/results/gitbug_metrics.csv"
    if os.path.exists("/workspace/results")
    else os.path.expanduser("~/research/results/gitbug_metrics.csv"),
)
EVOSUITE_JAR = os.environ.get(
    "EVOSUITE_JAR",
    "/workspace/tools/evosuite-1.2.0.jar"
    if os.path.exists("/workspace/tools/evosuite-1.2.0.jar")
    else os.path.expanduser("~/research/tools/evosuite-1.2.0.jar"),
)
MAX_ITERATIONS = 4


def collect_existing_tests(project_dir: str, class_name: str) -> str:
  parts = class_name.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  simple_name = parts[-1]
  pattern = os.path.join(
      project_dir, "src", "test", "java", pkg_dir, f"{simple_name}*Test.java"
  )
  snippets = []
  for path in sorted(glob.glob(pattern)):
    with open(path, "r", encoding="utf-8") as f:
      snippets.append(f"// File: {os.path.basename(path)}\n{f.read()}")
  return "\n\n".join(snippets) if snippets else "// No existing tests"


def list_cut_test_fqns(project_dir: str, class_name: str) -> list[str]:
  parts = class_name.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  simple_name = parts[-1]
  pattern = os.path.join(
      project_dir, "src", "test", "java", pkg_dir, f"{simple_name}*Test.java"
  )
  return [
      f"{pkg_prefix}{os.path.basename(p).removesuffix('.java')}"
      for p in sorted(glob.glob(pattern))
  ]


def _has_jacoco_in_pom(project_dir: str) -> bool:
  pom_path = os.path.join(project_dir, "pom.xml")
  if not os.path.exists(pom_path):
    return False
  with open(pom_path, "r", encoding="utf-8", errors="ignore") as f:
    return "jacoco-maven-plugin" in f.read()


def run_pitest(project_dir: str, class_name: str) -> None:
  """Menghapus jacoco.exec lama lalu menjalankan Maven test + JaCoCo + PITest."""
  jacoco_exec = os.path.join(project_dir, "target", "jacoco.exec")
  if os.path.exists(jacoco_exec):
    os.remove(jacoco_exec)

  parts = class_name.split(".")
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  simple_name = parts[-1]
  target_tests_pattern = f"{pkg_prefix}{simple_name}*Test"

  cmd = ["mvn", "-ntp"]
  if not _has_jacoco_in_pom(project_dir):
    cmd.append("org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent")
  cmd.extend([
      "test",
      "org.jacoco:jacoco-maven-plugin:0.8.12:report",
      "org.pitest:pitest-maven:mutationCoverage",
      "-Dsurefire.failIfNoSpecifiedTests=false",
      f"-Dtest={target_tests_pattern}",
      f"-DtargetClasses={class_name}",
      f"-DtargetTests={target_tests_pattern}",
  ])
  subprocess.run(cmd, cwd=project_dir, check=True)


def run_evosuite_seeded_feedback(
    project_dir: str,
    classpath: str,
    class_name: str,
    iteration: int,
    seed: int = 42,
    budget_sec: int = 60,
    stability_runs: int = 3,
) -> list[str]:
  """Tahap 6 (Fig. 1): Memberikan valid test pool P ke EvoSuite sebagai seed populasi."""
  pool_fqns = list_cut_test_fqns(project_dir, class_name)
  if not pool_fqns or not os.path.exists(EVOSUITE_JAR):
    return []

  comp = subprocess.run(
      ["mvn", "-ntp", "test-compile"],
      cwd=project_dir,
      capture_output=True,
      text=True,
  )
  if comp.returncode != 0:
    return []

  seeded_out = "/tmp/es-seeded-out"
  if os.path.exists(seeded_out):
    shutil.rmtree(seeded_out)
  os.makedirs(seeded_out, exist_ok=True)

  seeded_cp = f"target/test-classes:{classpath}"
  cmd = [
      "java",
      "-jar",
      EVOSUITE_JAR,
      "-class",
      class_name,
      "-projectCP",
      seeded_cp,
      "-seed",
      str(seed + iteration * 17),
      "-Dalgorithm=DYNAMOSA",
      f"-Dsearch_budget={budget_sec}",
      f"-Djunit={':'.join(pool_fqns)}",
      "-Dseed_clone=0.5",
      "-Duse_separate_classloader=false",
      "-Dno_runtime_dependency=true",
      f"-Dtest_dir={seeded_out}",
  ]
  try:
    subprocess.run(
        cmd,
        cwd=project_dir,
        capture_output=True,
        text=True,
        timeout=budget_sec + 90,
    )
  except subprocess.TimeoutExpired:
    print(f"[SBST Seed] Timeout pada iterasi {iteration}.")
    return []

  parts = class_name.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  simple_name = parts[-1]
  src_es = os.path.join(seeded_out, pkg_dir, f"{simple_name}_ESTest.java")
  if not os.path.exists(src_es):
    return []

  new_cls = f"{simple_name}_ES_Iter{iteration}Test"
  dest_rel = os.path.join("src", "test", "java", pkg_dir, f"{new_cls}.java")
  dest_abs = os.path.join(project_dir, dest_rel)
  with open(src_es, "r", encoding="utf-8") as f:
    code = f.read()
  code = re.sub(rf"\b{re.escape(simple_name)}_ESTest\b", new_cls, code)
  with open(dest_abs, "w", encoding="utf-8") as f:
    f.write(code)

  test_fqn = f"{pkg_prefix}{new_cls}"
  ok, _ = _run_mvn_test_stable(project_dir, test_fqn, repeats=stability_runs)
  if ok:
    print(f"[SBST Seed] Terintegrasi: {new_cls}")
    return [dest_rel]

  report_xml = os.path.join(
      project_dir, "target", "surefire-reports", f"TEST-{test_fqn}.xml"
  )
  if os.path.exists(report_xml):
    tree = ET.parse(report_xml)
    failed = [
        tc.attrib["name"]
        for tc in tree.getroot().findall("testcase")
        if tc.find("failure") is not None or tc.find("error") is not None
    ]
    if failed:
      for m in failed:
        code = re.sub(
            rf"@Test(?:\([^)]*\))?\s+(public\s+void\s+{re.escape(m)}\s*\()",
            r"// [SeedSanitizer]\n  \1",
            code,
        )
      with open(dest_abs, "w", encoding="utf-8") as f:
        f.write(code)
      ok2, _ = _run_mvn_test_stable(
          project_dir, test_fqn, repeats=stability_runs
      )
      if ok2:
        print(f"[SBST Seed] Terintegrasi setelah sanitasi: {new_cls}")
        return [dest_rel]

  if os.path.exists(dest_abs):
    os.remove(dest_abs)
  _remove_compiled_classes(project_dir, dest_rel)
  return []


def _route_by_mode(
    mode: str, uncovered: list[dict], survived: list[dict]
) -> tuple[list[dict], list[dict]]:
  """Memetakan (se_targets, llm_targets) sesuai Table 2 (P, B2, B3, B4)."""
  if mode == "P":
    return list(uncovered), list(survived)
  if mode == "B2":
    return list(uncovered) + list(survived), []
  if mode == "B3":
    return [], list(uncovered) + list(survived)
  if mode == "B4":
    return list(survived), list(uncovered)
  raise ValueError(f"Mode tidak dikenal: {mode}. Gunakan P, B2, B3, atau B4.")


def run_hybrid_pipeline(
    target_class: str,
    project_dir: str = DEFAULT_PROJECT_DIR,
    put_name: str = "MSR-UTG",
    commit_hash: str = "working-tree",
    csv_path: str = DEFAULT_CSV_PATH,
    run_id: int = 1,
    classpath: str = "target/classes",
    mode: str = "P",
    seed: int = 42,
    max_repair_retries: int = 2,
    stability_runs: int = 3,
    sbst_feedback_budget: int = 60,
    enable_sbst_feedback: bool = True,
    shared_equiv_ids: set[str] | None = None,
) -> float:
  """Menjalankan siklus iteratif MAR-HUTG (atau pembanding B2–B4) dan mengembalikan total detik."""
  pipeline_start = time.perf_counter()
  parts = target_class.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  simple_name = parts[-1]
  src_path = os.path.join(
      project_dir, "src", "main", "java", pkg_dir, f"{simple_name}.java"
  )
  with open(src_path, "r", encoding="utf-8") as f:
    source_code = f.read()

  equiv_ids: set[str] = (
      shared_equiv_ids if shared_equiv_ids is not None else set()
  )

  # Catat kondisi awal T0 (Iterasi 0) & snapshot ID mutan T0 untuk Fig. 4
  initial_xml = find_latest_mutations_xml(project_dir)
  t0_routed = parse_and_route_mutants(initial_xml, target_class=target_class)
  t0_uncov_ids = {m["id"] for m in t0_routed["UNCOVERED"]}
  t0_surv_ids = {m["id"] for m in t0_routed["SURVIVED"]}

  append_experiment_row(
      csv_path=csv_path,
      put_name=put_name,
      commit_hash=commit_hash,
      cut=target_class,
      iteration=0,
      project_dir=project_dir,
      mutations_xml_path=initial_xml,
      mode=mode,
      run_id=run_id,
      equiv_ids=equiv_ids,
      notes=f"mode={mode}|initial_T0",
  )

  equiv_cache: dict[str, bool] = {mid: True for mid in equiv_ids}
  prev_ms = -1.0
  prev_uncovered_cnt = 10**9

  for iteration in range(1, MAX_ITERATIONS + 1):
    iter_start = time.perf_counter()
    reset_llm_counters()
    t_se = 0.0
    t_llm = 0.0
    t_val = 0.0
    t_eval = 0.0
    t_sbst = 0.0

    xml_path = find_latest_mutations_xml(project_dir)
    routed = parse_and_route_mutants(xml_path, target_class=target_class)
    killed_ids_before = {m["id"] for m in routed["KILLED"]}
    uncovered = routed["UNCOVERED"]
    survived = routed["SURVIVED"]
    iter_uncov_ids = {m["id"] for m in uncovered}
    iter_surv_ids = {m["id"] for m in survived}
    total = len(killed_ids_before) + len(uncovered) + len(survived)
    curr_ms = (len(killed_ids_before) / total * 100.0) if total > 0 else 0.0

    print(
        f"\n================ [{mode}] ITERASI {iteration}/{MAX_ITERATIONS} ================"
    )
    print(
        f"Status PIT -> Killed: {len(killed_ids_before)}/{total} ({curr_ms:.1f}%) | "
        f"Uncovered: {len(uncovered)} | Survived: {len(survived)}"
    )

    if not uncovered and not survived:
      print("Target tercapai: 100% mutant terbunuh. Selesai.")
      break

    if (
        iteration > 1
        and curr_ms <= prev_ms
        and len(uncovered) >= prev_uncovered_cnt
    ):
      print("Konvergensi tercapai (MS tidak meningkat). Berhenti.")
      break

    prev_ms = curr_ms
    prev_uncovered_cnt = len(uncovered)

    # Penyaringan mutan ekuivalen pada survived mutant sebelum routing ke LLM (Subbab C)
    if survived and mode in {"P", "B3"}:
      unscreened = [m for m in survived if m["id"] not in equiv_cache]
      if unscreened:
        t0 = time.perf_counter()
        eq_found = judge_equivalent_mutants(
            target_class, source_code, unscreened
        )
        t_llm += time.perf_counter() - t0
        equiv_ids.update(eq_found)
        for m in unscreened:
          equiv_cache[m["id"]] = m["id"] in eq_found

    routable_survived = [
        m for m in survived if not equiv_cache.get(m["id"], False)
    ]

    se_targets, llm_targets = _route_by_mode(mode, uncovered, routable_survived)
    if not se_targets and not llm_targets:
      print("Tidak ada mutant non-ekuivalen yang dapat diarahkan. Berhenti.")
      break

    route_notes: list[str] = []
    se_stats: dict[str, int | float] = {
        "candidates": 0,
        "valid": 0,
        "reached": 0,
        "killed": 0,
    }
    llm_stats: dict[str, int] = {"candidates": 0, "valid": 0, "killed": 0}
    added_any = False

    # --- Rute SE (Kex 0.0.8 per method + cek keterjangkauan JaCoCo) ---
    se_paths: list[str] = []
    if se_targets:
      jacoco_xml_path = os.path.join(
          project_dir, "target", "site", "jacoco", "jacoco.xml"
      )
      jacoco_backup = "/tmp/jacoco_before_kex.xml"
      if os.path.exists(jacoco_xml_path):
        shutil.copy2(jacoco_xml_path, jacoco_backup)

      target_methods = sorted({m["mutated_method"] for m in se_targets})
      target_lines = {m["line_number"] for m in se_targets if m["line_number"] > 0}
      se_target_ids = {m["id"] for m in se_targets}
      print(
          f"[Rute SE] {len(se_targets)} mutant ({len(target_methods)} method) -> Kex 0.0.8..."
      )
      kex_cnt, se_paths, se_stats = run_and_integrate_kex(
          project_dir=project_dir,
          class_name=target_class,
          target_methods=target_methods,
          target_lines=target_lines,
          classpath=classpath,
          stability_runs=stability_runs,
          iter_tag=f"{mode}_i{iteration}",
      )
      t_se += float(se_stats.get("se_sec", 0.0))
      t_val += float(se_stats.get("val_sec", 0.0))
      route_notes.append(f"se_valid={kex_cnt}")

      if se_paths:
        added_any = True
        t0 = time.perf_counter()
        run_pitest(project_dir, target_class)
        t_eval += time.perf_counter() - t0
        mid_xml = find_latest_mutations_xml(project_dir)
        mid_routed = parse_and_route_mutants(mid_xml, target_class=target_class)
        mid_killed_ids = {m["id"] for m in mid_routed["KILLED"]}
        newly_killed_se = (mid_killed_ids - killed_ids_before) & se_target_ids
        se_stats["killed"] = len(newly_killed_se)
        killed_ids_before = mid_killed_ids
      elif os.path.exists(jacoco_backup):
        os.makedirs(os.path.dirname(jacoco_xml_path), exist_ok=True)
        shutil.copy2(jacoco_backup, jacoco_xml_path)

    # --- Rute LLM (per method, maks 5 mutant per prompt, cek kontribusi pembunuhan mutan) ---
    if llm_targets:
      all_llm_target_ids = {m["id"] for m in llm_targets}
      grouped = group_mutants_by_method(llm_targets)
      batch_idx = 0
      for method_name, method_mutants in grouped.items():
        for i in range(0, len(method_mutants), MAX_MUTANTS_PER_PROMPT):
          batch = [
              m
              for m in method_mutants[i : i + MAX_MUTANTS_PER_PROMPT]
              if m["id"] not in killed_ids_before
          ]
          if not batch:
            continue

          batch_lines = [m["line_number"] for m in batch]
          batch_idx += 1

          existing_tests = collect_existing_tests(project_dir, target_class)
          test_cls_name = (
              f"{simple_name}_LLM_{mode}_Iter{iteration}_B{batch_idx}Test"
          )
          test_rel_path = os.path.join(
              "src", "test", "java", pkg_dir, f"{test_cls_name}.java"
          )

          print(
              f"[Rute LLM] Method `{method_name}` batch {batch_idx} "
              f"({len(batch)} mutant) -> GPT-4o..."
          )
          t0 = time.perf_counter()
          cand_code = generate_mutation_guided_test(
              class_name=target_class,
              source_code=source_code,
              existing_tests=existing_tests,
              target_mutants=batch,
              test_class_name=test_cls_name,
              method_name=method_name,
          )
          t_llm += time.perf_counter() - t0

          ok, _, b_stats = validate_and_repair_llm_test(
              project_dir=project_dir,
              class_name=target_class,
              source_code=source_code,
              test_file_rel_path=test_rel_path,
              candidate_test_code=cand_code,
              method_name=method_name,
              target_lines=batch_lines,
              max_retries=max_repair_retries,
              stability_runs=stability_runs,
          )
          t_llm += float(b_stats.get("llm_sec", 0.0))
          t_val += float(b_stats.get("val_sec", 0.0))
          llm_stats["candidates"] += int(b_stats["candidates"])

          if not ok:
            continue

          t0 = time.perf_counter()
          run_pitest(project_dir, target_class)
          t_eval += time.perf_counter() - t0
          chk_xml = find_latest_mutations_xml(project_dir)
          chk_routed = parse_and_route_mutants(
              chk_xml, target_class=target_class
          )
          chk_killed_ids = {m["id"] for m in chk_routed["KILLED"]}
          killed_from_batch = (
              chk_killed_ids - killed_ids_before
          ) & all_llm_target_ids

          if killed_from_batch:
            llm_stats["valid"] += int(b_stats["valid"])
            llm_stats["killed"] += len(killed_from_batch)
            killed_ids_before = chk_killed_ids
            added_any = True
            print(
                f"[Kontribusi LLM] Diterima: {test_cls_name} membunuh "
                f"{len(killed_from_batch)} mutant target."
            )
          else:
            abs_p = os.path.join(project_dir, test_rel_path)
            if os.path.exists(abs_p):
              os.remove(abs_p)
            _remove_compiled_classes(project_dir, test_rel_path)
            print(
                f"[Kontribusi LLM] Ditolak (0 mutant target terbunuh): {test_cls_name}"
            )

      route_notes.append(f"llm_killed={llm_stats['killed']}")

    # --- Tahap 6 (Fig. 1): Umpan balik pool P ke SBST (EvoSuite sebagai seed) ---
    if added_any and enable_sbst_feedback and iteration < MAX_ITERATIONS:
      t0 = time.perf_counter()
      seeded_paths = run_evosuite_seeded_feedback(
          project_dir=project_dir,
          classpath=classpath,
          class_name=target_class,
          iteration=iteration,
          seed=seed,
          budget_sec=sbst_feedback_budget,
          stability_runs=stability_runs,
      )
      t_sbst += time.perf_counter() - t0
      if seeded_paths:
        route_notes.append(f"sbst_seeded={len(seeded_paths)}")
        t0 = time.perf_counter()
        run_pitest(project_dir, target_class)
        t_eval += time.perf_counter() - t0

    final_xml = find_latest_mutations_xml(project_dir)
    post_routed = parse_and_route_mutants(final_xml, target_class=target_class)
    post_killed_ids = {m["id"] for m in post_routed["KILLED"]}
    post_surv_ids = {m["id"] for m in post_routed["SURVIVED"]}
    post_uncov_ids = {m["id"] for m in post_routed["UNCOVERED"]}

    route_stats = {
        "uncov_routed": len(iter_uncov_ids) if (se_targets or llm_targets) else 0,
        "uncov_reached": len(iter_uncov_ids - post_uncov_ids),
        "uncov_killed": len(iter_uncov_ids & post_killed_ids),
        "surv_routed": len(iter_surv_ids) if (se_targets or llm_targets) else 0,
        "surv_killed": len(iter_surv_ids & post_killed_ids),
    }
    transitions = {
        "t0_uncov_to_killed": len(t0_uncov_ids & post_killed_ids),
        "t0_uncov_to_survived": len(t0_uncov_ids & post_surv_ids),
        "t0_uncov_to_uncov": len(t0_uncov_ids & post_uncov_ids),
        "t0_surv_to_killed": len(t0_surv_ids & post_killed_ids),
        "t0_surv_to_survived": len(t0_surv_ids & post_surv_ids),
    }

    iter_tokens, iter_calls = consume_llm_counters()
    iter_elapsed = time.perf_counter() - iter_start
    timings = (
        f"se={t_se:.2f};llm={t_llm:.2f};val={t_val:.2f};"
        f"eval={t_eval:.2f};sbst={t_sbst:.2f}"
    )

    append_experiment_row(
        csv_path=csv_path,
        put_name=put_name,
        commit_hash=commit_hash,
        cut=target_class,
        iteration=iteration,
        project_dir=project_dir,
        mutations_xml_path=final_xml,
        mode=mode,
        run_id=run_id,
        equiv_mutants=len(equiv_ids),
        equiv_ids=equiv_ids,
        se_stats=se_stats,
        llm_stats=llm_stats,
        route_stats=route_stats,
        transitions=transitions,
        llm_calls=iter_calls,
        llm_tokens=iter_tokens,
        elapsed_sec=iter_elapsed,
        stage_timings=timings,
        notes=";".join(route_notes) if route_notes else "no_valid_additions",
    )

    if not added_any:
      print("Tidak ada test valid berkontribusi pada iterasi ini -> Berhenti.")
      break

  return time.perf_counter() - pipeline_start


if __name__ == "__main__":
  target = (
      sys.argv[1] if len(sys.argv) > 1 else "org.example.EligibilityChecker"
  )
  mode_arg = sys.argv[2] if len(sys.argv) > 2 else "P"
  run_hybrid_pipeline(target, mode=mode_arg)