import glob
import os
import subprocess
import sys
import time
from llm_generator import consume_token_counter, reset_token_counter, generate_mutation_guided_test, summarize_source_code
from metrics_logger import append_experiment_row
from router import find_latest_mutations_xml, parse_and_route_mutants
from validator import _remove_compiled_classes, run_and_integrate_kex, validate_and_repair_llm_test

DEFAULT_PROJECT_DIR = os.environ.get(
    "PROJECT_DIR",
    "/workspace/app/sample-project"
    if os.path.exists("/workspace/app/sample-project")
    else os.path.expanduser("~/research/projects/MSR-UTG"),
)
DEFAULT_CSV_PATH = os.environ.get(
    "CSV_OUT",
    "/workspace/results/metrics.csv"
    if os.path.exists("/workspace/results")
    else os.path.expanduser("~/research/results/metrics.csv"),
)
MAX_ITERATIONS = 4


def collect_existing_tests(project_dir: str, class_name: str) -> str:
  """Menggabungkan seluruh kode test yang ada untuk CUT agar LLM tidak mengulang test lama."""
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


def run_pitest(project_dir: str, class_name: str) -> None:
  """Menghapus jacoco.exec lama, lalu menjalankan Maven test (terisolasi) + JaCoCo + PITest."""
  jacoco_exec = os.path.join(project_dir, "target", "jacoco.exec")
  if os.path.exists(jacoco_exec):
    os.remove(jacoco_exec)

  parts = class_name.split(".")
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  simple_name = parts[-1]
  target_tests_pattern = f"{pkg_prefix}{simple_name}*Test"

  subprocess.run(
      [
          "mvn",
          "-ntp",
          "test",
          "org.pitest:pitest-maven:mutationCoverage",
          f"-Dtest={target_tests_pattern}",
          f"-DtargetClasses={class_name}",
          f"-DtargetTests={target_tests_pattern}",
      ],
      cwd=project_dir,
      check=True,
  )


def run_hybrid_pipeline(
    target_class: str,
    project_dir: str = DEFAULT_PROJECT_DIR,
    put_name: str = "MSR-UTG",
    commit_hash: str = "working-tree",
    csv_path: str = DEFAULT_CSV_PATH,
    run_id: int = 1,
    classpath: str = "target/classes",
) -> None:
  parts = target_class.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  simple_name = parts[-1]
  src_path = os.path.join(
      project_dir, "src", "main", "java", pkg_dir, f"{simple_name}.java"
  )

  with open(src_path, "r", encoding="utf-8") as f:
    source_code = f.read()

  # Catat baseline (Iterasi 0 = hasil EvoSuite sebelum MAR-HUTG)
  initial_xml = find_latest_mutations_xml(project_dir)
  append_experiment_row(
      csv_path=csv_path,
      put_name=put_name,
      commit_hash=commit_hash,
      cut=target_class,
      iteration=0,
      project_dir=project_dir,
      mutations_xml_path=initial_xml,
      llm_tokens=0,
      elapsed_sec=0.0,
      notes=f"run_{run_id}|evosuite_baseline",
  )

  # Ringkas kode sekali saja di awal untuk menghemat token
  reset_token_counter()
  code_summary = summarize_source_code(target_class, source_code)
  print(f"=== Ringkasan Kode ({target_class}) ===\n{code_summary}\n")

  kex_already_executed = False
  kex_only_last_iter = False
  prev_killed = -1
  prev_uncovered = 10**9

  for iteration in range(1, MAX_ITERATIONS + 1):
    iter_start = time.perf_counter()
    xml_path = find_latest_mutations_xml(project_dir)
    routed = parse_and_route_mutants(xml_path, target_class=target_class)

    killed = len(routed["KILLED"])
    uncovered = routed["UNCOVERED"]
    survived = routed["SURVIVED"]
    total = killed + len(uncovered) + len(survived) + len(routed["OTHER"])
    ms = (killed / total * 100.0) if total > 0 else 0.0

    print(f"\n================ ITERASI {iteration}/{MAX_ITERATIONS} ================")
    print(
        f"Status PITest -> Killed: {killed}/{total} ({ms:.1f}%) | "
        f"Uncovered: {len(uncovered)} | Survived: {len(survived)}"
    )

    if not uncovered and not survived:
      print("Target tercapai: 100% mutant terbunuh. Pipeline selesai.")
      break

    no_progress = killed <= prev_killed and len(uncovered) >= prev_uncovered
    if iteration > 1 and no_progress:
      if kex_only_last_iter and uncovered:
        print(
            "[Adaptive Fallback] Kex tidak meningkatkan killed maupun mengurangi "
            "uncovered -> Melanjutkan ke GPT-4o."
        )
      else:
        print(
            "Konvergensi tercapai (tidak ada perbaikan killed maupun uncovered). Berhenti."
        )
        break

    prev_killed = killed
    prev_uncovered = len(uncovered)

    llm_targets = list(survived)
    route_notes: list[str] = []
    kex_paths: list[str] = []

    # Tahap 5A: Rute UNCOVERED -> Kex (concolic mode)
    if uncovered:
      if not kex_already_executed:
        print(
            f"\n[Tahap 5A] {len(uncovered)} UNCOVERED mutant -> Menjalankan Kex 0.0.8..."
        )
        kex_count, kex_paths = run_and_integrate_kex(
            project_dir, target_class, classpath=classpath
        )
        kex_already_executed = True
        route_notes.append(f"kex_added={kex_count}")
        if kex_count == 0:
          print("[Fallback] Kex tidak menghasilkan test valid -> Dialihkan ke GPT-4o.")
          llm_targets.extend(uncovered)
          route_notes.append("kex_fallback_llm")
      else:
        print(
            f"[Fallback] Masih ada {len(uncovered)} UNCOVERED mutant pasca-Kex -> Dialihkan ke GPT-4o."
        )
        llm_targets.extend(uncovered)
        route_notes.append("uncovered_fallback_llm")

    kex_only_this_iter = bool(kex_paths) and not llm_targets

    # Tahap 5B & 6: Rute SURVIVED (+ fallback UNCOVERED) -> GPT-4o + Repair Loop
    llm_ok = False
    if llm_targets:
      existing_tests = collect_existing_tests(project_dir, target_class)
      test_cls_name = f"{simple_name}_LLM_Iter{iteration}Test"
      test_rel_path = os.path.join(
          "src", "test", "java", pkg_dir, f"{test_cls_name}.java"
      )

      print(
          f"\n[Tahap 5B] Memanggil GPT-4o untuk {len(llm_targets)} target mutant..."
      )
      candidate_code = generate_mutation_guided_test(
          class_name=target_class,
          source_code=source_code,
          existing_tests=existing_tests,
          survived_mutants=llm_targets,
          test_class_name=test_cls_name,
          code_summary=code_summary,
      )

      print(f"[Tahap 6] Memvalidasi & memperbaiki {test_cls_name}...")
      llm_ok, _ = validate_and_repair_llm_test(
          project_dir=project_dir,
          class_name=target_class,
          source_code=source_code,
          test_file_rel_path=test_rel_path,
          candidate_test_code=candidate_code,
          code_summary=code_summary,
      )
      print(f"Status validasi {test_cls_name}: {'LOLOS' if llm_ok else 'GAGAL'}")
      route_notes.append(f"llm_valid={llm_ok}")

    # Hentikan dengan bersih jika tidak ada tes valid baru pada iterasi ini
    if not kex_paths and not llm_ok:
      print(
          "\n[Tahap 7] Tidak ada test valid baru pada iterasi ini -> "
          "Melewati PITest & menghentikan siklus."
      )
      elapsed = time.perf_counter() - iter_start
      route_notes.append("stopped_no_valid_tests")
      append_experiment_row(
          csv_path=csv_path,
          put_name=put_name,
          commit_hash=commit_hash,
          cut=target_class,
          iteration=iteration,
          project_dir=project_dir,
          mutations_xml_path=xml_path,
          llm_tokens=consume_token_counter(),
          elapsed_sec=elapsed,
          notes=f"run_{run_id}|" + ";".join(route_notes),
      )
      break

    # Tahap 7: Evaluasi ulang PITest gabungan (EvoSuite + Kex + LLM)
    print("\n[Tahap 7] Evaluasi ulang PITest pada test suite gabungan...")
    run_pitest(project_dir, target_class)

    updated_xml = find_latest_mutations_xml(project_dir)
    after_routed = parse_and_route_mutants(updated_xml, target_class=target_class)
    after_killed = len(after_routed["KILLED"])
    after_uncovered = len(after_routed["UNCOVERED"])

    # Efficiency Guard: Rollback test Kex jika tidak menambah killed & tidak mengurangi uncovered
    if (
        kex_only_this_iter
        and after_killed <= killed
        and after_uncovered >= len(uncovered)
    ):
      for rel_p in kex_paths:
        abs_p = os.path.join(project_dir, rel_p)
        if os.path.exists(abs_p):
          os.remove(abs_p)
        _remove_compiled_classes(project_dir, rel_p)
      print(
          f"[Efficiency Guard] Rollback {len(kex_paths)} test Kex tanpa kontribusi "
          "agar iterasi berikutnya tetap cepat & bersih."
      )
      route_notes.append("kex_rolled_back")

    kex_only_last_iter = kex_only_this_iter

    elapsed = time.perf_counter() - iter_start
    append_experiment_row(
        csv_path=csv_path,
        put_name=put_name,
        commit_hash=commit_hash,
        cut=target_class,
        iteration=iteration,
        project_dir=project_dir,
        mutations_xml_path=updated_xml,
        llm_tokens=consume_token_counter(),
        elapsed_sec=elapsed,
        notes=f"run_{run_id}|" + ";".join(route_notes),
    )


if __name__ == "__main__":
  target = (
      sys.argv[1] if len(sys.argv) > 1 else "org.example.EligibilityChecker"
  )
  run_hybrid_pipeline(target)