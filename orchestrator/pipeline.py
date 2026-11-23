import glob
import os
import subprocess
import sys
from llm_generator import generate_mutation_guided_test, summarize_source_code
from router import find_latest_mutations_xml, parse_and_route_mutants
from validator import run_and_integrate_kex, validate_and_repair_llm_test

PROJECT_DIR = os.path.expanduser("~/research/projects/MSR-UTG")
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
  """Menjalankan Maven test + PITest pada seluruh test suite milik CUT."""
  parts = class_name.split(".")
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  simple_name = parts[-1]
  target_tests_pattern = f"{pkg_prefix}{simple_name}*Test"

  subprocess.run(
      [
          "mvn",
          "test",
          "org.pitest:pitest-maven:mutationCoverage",
          f"-DtargetClasses={class_name}",
          f"-DtargetTests={target_tests_pattern}",
      ],
      cwd=project_dir,
      check=True,
  )


def run_hybrid_pipeline(target_class: str) -> None:
  parts = target_class.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  simple_name = parts[-1]
  src_path = os.path.join(
      PROJECT_DIR, "src", "main", "java", pkg_dir, f"{simple_name}.java"
  )

  with open(src_path, "r", encoding="utf-8") as f:
    source_code = f.read()

  # Ringkas kode sekali saja di awal untuk menghemat token
  code_summary = summarize_source_code(target_class, source_code)
  print(f"=== Ringkasan Kode ({target_class}) ===\n{code_summary}\n")

  kex_already_executed = False
  prev_killed = -1

  for iteration in range(1, MAX_ITERATIONS + 1):
    xml_path = find_latest_mutations_xml(PROJECT_DIR)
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

    if iteration > 1 and killed <= prev_killed:
      print("Konvergensi tercapai (tidak ada tambahan mutant terbunuh). Berhenti.")
      break
    prev_killed = killed

    llm_targets = list(survived)

    # Tahap 5A: Rute UNCOVERED -> Kex (concolic mode)
    if uncovered:
      if not kex_already_executed:
        print(
            f"\n[Tahap 5A] {len(uncovered)} UNCOVERED mutant -> Menjalankan Kex 0.0.8..."
        )
        kex_count, _ = run_and_integrate_kex(PROJECT_DIR, target_class)
        kex_already_executed = True
        if kex_count == 0:
          print("[Fallback] Kex tidak menghasilkan test valid -> Dialihkan ke GPT-4o.")
          llm_targets.extend(uncovered)
      else:
        print(
            f"[Fallback] Masih ada {len(uncovered)} UNCOVERED mutant pasca-Kex -> Dialihkan ke GPT-4o."
        )
        llm_targets.extend(uncovered)

    # Tahap 5B & 6: Rute SURVIVED (+ fallback UNCOVERED) -> GPT-4o + Repair Loop
    if llm_targets:
      existing_tests = collect_existing_tests(PROJECT_DIR, target_class)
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
      ok, _ = validate_and_repair_llm_test(
          project_dir=PROJECT_DIR,
          class_name=target_class,
          source_code=source_code,
          test_file_rel_path=test_rel_path,
          candidate_test_code=candidate_code,
          code_summary=code_summary,
      )
      print(f"Status validasi {test_cls_name}: {'LOLOS' if ok else 'GAGAL'}")

    # Tahap 7: Evaluasi ulang PITest gabungan (EvoSuite + Kex + LLM)
    print("\n[Tahap 7] Evaluasi ulang PITest pada test suite gabungan...")
    run_pitest(PROJECT_DIR, target_class)


if __name__ == "__main__":
  target = (
      sys.argv[1] if len(sys.argv) > 1 else "org.example.EligibilityChecker"
  )
  run_hybrid_pipeline(target)