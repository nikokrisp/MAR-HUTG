import argparse
import glob
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from metrics_logger import append_experiment_row
from pipeline import run_hybrid_pipeline, run_pitest
from router import find_latest_mutations_xml, parse_and_route_mutants

EVOSUITE_JAR = os.environ.get(
    "EVOSUITE_JAR",
    "/workspace/tools/evosuite-1.2.0.jar"
    if os.path.exists("/workspace/tools/evosuite-1.2.0.jar")
    else os.path.expanduser("~/research/tools/evosuite-1.2.0.jar"),
)
CSV_OUT = os.environ.get(
    "CSV_OUT",
    "/workspace/results/gitbug_metrics.csv"
    if os.path.exists("/workspace/results")
    else os.path.expanduser("~/research/results/gitbug_metrics.csv"),
)


def _clean_test_workspace(project_dir: str) -> None:
  for rel in [
      "src/test/java",
      "src/test_bug_candidates",
      "target/test-classes",
      "target/pit-reports",
      "target/site/jacoco",
  ]:
    p = os.path.join(project_dir, rel)
    if os.path.exists(p):
      shutil.rmtree(p)
  os.makedirs(os.path.join(project_dir, "src", "test", "java"), exist_ok=True)
  jacoco_exec = os.path.join(project_dir, "target", "jacoco.exec")
  if os.path.exists(jacoco_exec):
    os.remove(jacoco_exec)


def _snapshot_t0(project_dir: str, snap_dir: str) -> None:
  if os.path.exists(snap_dir):
    shutil.rmtree(snap_dir)
  os.makedirs(snap_dir, exist_ok=True)
  for rel in ["src/test/java", "target/pit-reports", "target/site/jacoco"]:
    src = os.path.join(project_dir, rel)
    if os.path.exists(src):
      shutil.copytree(src, os.path.join(snap_dir, rel))


def _restore_t0(project_dir: str, snap_dir: str) -> None:
  _clean_test_workspace(project_dir)
  for rel in ["src/test/java", "target/pit-reports", "target/site/jacoco"]:
    src = os.path.join(snap_dir, rel)
    dst = os.path.join(project_dir, rel)
    if os.path.exists(src):
      if os.path.exists(dst):
        shutil.rmtree(dst)
      shutil.copytree(src, dst)


def run_evosuite_baseline(
    project_dir: str,
    classpath: str,
    cut: str,
    budget_sec: int = 120,
    seed: int = 42,
) -> float:
  t0 = time.perf_counter()
  cmd = [
      "java",
      "-jar",
      EVOSUITE_JAR,
      "-class",
      cut,
      "-projectCP",
      classpath,
      "-seed",
      str(seed),
      "-Dalgorithm=DYNAMOSA",
      f"-Dsearch_budget={budget_sec}",
      "-Duse_separate_classloader=false",
      "-Dno_runtime_dependency=true",
      "-Dtest_dir=src/test/java",
  ]
  subprocess.run(cmd, cwd=project_dir, check=True)
  return time.perf_counter() - t0


def sanitize_failing_tests(project_dir: str) -> int:
  proc = subprocess.run(
      ["mvn", "-ntp", "test"], cwd=project_dir, capture_output=True, text=True
  )
  if proc.returncode == 0:
    return 0

  disabled = 0
  for report in glob.glob(
      os.path.join(project_dir, "target", "surefire-reports", "TEST-*.xml")
  ):
    tree = ET.parse(report)
    for tc in tree.getroot().findall("testcase"):
      if tc.find("failure") is not None or tc.find("error") is not None:
        cls = tc.attrib["classname"]
        method = tc.attrib["name"]
        java_path = os.path.join(
            project_dir, "src", "test", "java", cls.replace(".", "/") + ".java"
        )
        if os.path.exists(java_path):
          with open(java_path, "r", encoding="utf-8") as f:
            content = f.read()
          pattern = rf"@Test(?:\([^)]*\))?\s*\n(\s*public\s+void\s+{re.escape(method)}\s*\()"
          new_content, count = re.subn(
              pattern,
              r"// [Sanitizer] Disabled failing baseline test\n\1",
              content,
          )
          if count > 0:
            with open(java_path, "w", encoding="utf-8") as f:
              f.write(new_content)
            disabled += count
  print(f"[Sanitizer] Menonaktifkan {disabled} tes baseline gagal.")
  return disabled


def run_batch(
    manifest_path: str,
    modes: list[str],
    runs_per_cut: int = 1,
    budget_sec: int = 120,
    seed_base: int = 1000,
    max_repair_retries: int = 2,
    stability_runs: int = 3,
    sbst_feedback_budget: int = 60,
    enable_sbst_feedback: bool = True,
) -> None:
  with open(manifest_path, "r", encoding="utf-8") as f:
    benchmarks = json.load(f)

  iterative_modes = [m for m in modes if m in {"P", "B2", "B3", "B4"}]

  for entry in benchmarks:
    put_name = entry["name"]
    commit_hash = entry["commit_hash"]
    project_dir = os.path.expanduser(entry["project_root"])
    classpath = entry.get("classpath", "target/classes")
    cut = entry["cut"]

    print("\n====================================================")
    print(f"BENCHMARK: {put_name} | CUT: {cut} ({commit_hash})")
    print("====================================================")

    p_total_times: list[float] = []
    valid_run_seeds: list[tuple[int, int]] = []
    shared_equiv_ids: set[str] = set()

    for run_id in range(1, runs_per_cut + 1):
      seed = seed_base + run_id * 101
      print(f"\n--- Run {run_id}/{runs_per_cut} (seed={seed}) ---")
      snap_dir = tempfile.mkdtemp(prefix="mar_hutg_t0_")
      try:
        _clean_test_workspace(project_dir)
        subprocess.run(
            ["mvn", "-ntp", "test-compile"], cwd=project_dir, check=True
        )

        # 1. Bangkitkan T0 identik (EvoSuite DynaMOSA, 120s)
        t0_sbst = run_evosuite_baseline(
            project_dir, classpath, cut, budget_sec=budget_sec, seed=seed
        )
        sanitize_failing_tests(project_dir)
        t_eval0 = time.perf_counter()
        run_pitest(project_dir, cut)
        t0_eval = time.perf_counter() - t_eval0
        t0_elapsed = t0_sbst + t0_eval

        # 2. Kriteria (ii) Subbab B: pastikan T0 menyisakan >= 1 uncovered atau survived
        init_xml = find_latest_mutations_xml(project_dir)
        init_routed = parse_and_route_mutants(init_xml, target_class=cut)
        if not init_routed["UNCOVERED"] and not init_routed["SURVIVED"]:
          print(
              f"[SKIP] {put_name} run {run_id}: T0 sudah membunuh 100% mutant."
          )
          continue

        valid_run_seeds.append((run_id, seed))
        _snapshot_t0(project_dir, snap_dir)

        if "B0" in modes:
          append_experiment_row(
              csv_path=CSV_OUT,
              put_name=put_name,
              commit_hash=commit_hash,
              cut=cut,
              iteration=0,
              project_dir=project_dir,
              mutations_xml_path=init_xml,
              mode="B0",
              run_id=run_id,
              equiv_ids=shared_equiv_ids,
              elapsed_sec=t0_elapsed,
              stage_timings=f"se=0.00;llm=0.00;val=0.00;eval={t0_eval:.2f};sbst={t0_sbst:.2f}",
              notes=f"seed={seed}|budget={budget_sec}",
          )

        # 3. Jalankan setiap mode (P, B2, B3, B4) dari snapshot T0 yang identik
        for mode in iterative_modes:
          _restore_t0(project_dir, snap_dir)
          mode_elapsed = run_hybrid_pipeline(
              target_class=cut,
              project_dir=project_dir,
              put_name=put_name,
              commit_hash=commit_hash,
              csv_path=CSV_OUT,
              run_id=run_id,
              classpath=classpath,
              mode=mode,
              seed=seed,
              max_repair_retries=max_repair_retries,
              stability_runs=stability_runs,
              sbst_feedback_budget=sbst_feedback_budget,
              enable_sbst_feedback=enable_sbst_feedback,
              shared_equiv_ids=shared_equiv_ids,
          )
          if mode == "P":
            p_total_times.append(t0_elapsed + mode_elapsed)

      except Exception as e:
        print(f"[ERROR] Gagal pada {put_name} ({cut}) run {run_id}: {e}")
      finally:
        shutil.rmtree(snap_dir, ignore_errors=True)

    # 4. Mode B1: EvoSuite dengan search budget setara median total waktu eksekusi P (Subbab D)
    if "B1" in modes and valid_run_seeds:
      b1_budget = (
          max(budget_sec, int(round(statistics.median(p_total_times))))
          if p_total_times
          else budget_sec * 2
      )
      print(
          f"\n[B1] Menjalankan EvoSuite dengan budget setara median P: {b1_budget}s"
      )
      for run_id, seed in valid_run_seeds:
        try:
          _clean_test_workspace(project_dir)
          subprocess.run(
              ["mvn", "-ntp", "test-compile"], cwd=project_dir, check=True
          )
          b1_sbst = run_evosuite_baseline(
              project_dir, classpath, cut, budget_sec=b1_budget, seed=seed
          )
          sanitize_failing_tests(project_dir)
          t_eval0 = time.perf_counter()
          run_pitest(project_dir, cut)
          b1_eval = time.perf_counter() - t_eval0
          b1_xml = find_latest_mutations_xml(project_dir)
          append_experiment_row(
              csv_path=CSV_OUT,
              put_name=put_name,
              commit_hash=commit_hash,
              cut=cut,
              iteration=1,
              project_dir=project_dir,
              mutations_xml_path=b1_xml,
              mode="B1",
              run_id=run_id,
              equiv_ids=shared_equiv_ids,
              elapsed_sec=b1_sbst + b1_eval,
              stage_timings=f"se=0.00;llm=0.00;val=0.00;eval={b1_eval:.2f};sbst={b1_sbst:.2f}",
              notes=f"seed={seed}|matched_budget={b1_budget}",
          )
        except Exception as e:
          print(f"[ERROR] Gagal B1 pada {put_name} run {run_id}: {e}")


if __name__ == "__main__":
  default_manifest = (
      "/workspace/app/benchmarks/benchmarks.json"
      if os.path.exists("/workspace/app/benchmarks/benchmarks.json")
      else os.path.expanduser("~/research/benchmarks/benchmarks.json")
  )
  parser = argparse.ArgumentParser()
  parser.add_argument("manifest", nargs="?", default=default_manifest)
  parser.add_argument(
      "--modes",
      nargs="+",
      default=["B0", "P", "B2", "B3", "B4", "B1"],
      choices=["B0", "B1", "B2", "B3", "B4", "P"],
  )
  parser.add_argument("--runs", type=int, default=1)
  parser.add_argument("--budget", type=int, default=120)
  parser.add_argument("--seed-base", type=int, default=1000)
  parser.add_argument("--max-repair", type=int, default=2)
  parser.add_argument("--stability-runs", type=int, default=3)
  parser.add_argument("--sbst-feedback-budget", type=int, default=60)
  parser.add_argument("--no-sbst-feedback", action="store_true")
  args = parser.parse_args()

  run_batch(
      manifest_path=args.manifest,
      modes=args.modes,
      runs_per_cut=args.runs,
      budget_sec=args.budget,
      seed_base=args.seed_base,
      max_repair_retries=args.max_repair,
      stability_runs=args.stability_runs,
      sbst_feedback_budget=args.sbst_feedback_budget,
      enable_sbst_feedback=not args.no_sbst_feedback,
  )