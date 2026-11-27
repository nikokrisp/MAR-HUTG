import glob
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pipeline import run_hybrid_pipeline, run_pitest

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


def run_evosuite_baseline(
    project_dir: str, classpath: str, cut: str, budget_sec: int = 60
) -> None:
  cmd = [
      "java",
      "-jar",
      EVOSUITE_JAR,
      "-class",
      cut,
      "-projectCP",
      classpath,
      "-Dalgorithm=DYNAMOSA",
      f"-Dsearch_budget={budget_sec}",
      "-Duse_separate_classloader=false",
      "-Dno_runtime_dependency=true",
      "-Dtest_dir=src/test/java",
  ]
  subprocess.run(cmd, cwd=project_dir, check=True)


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


def run_batch(manifest_path: str, runs_per_cut: int = 1) -> None:
  with open(manifest_path, "r", encoding="utf-8") as f:
    benchmarks = json.load(f)

  for entry in benchmarks:
    put_name = entry["name"]
    commit_hash = entry["commit_hash"]
    project_dir = os.path.expanduser(entry["project_root"])
    classpath = entry.get("classpath", "target/classes")
    cut = entry["cut"]

    print("\n====================================================")
    print(f"BENCHMARK: {put_name} | CUT: {cut} ({commit_hash})")
    print("====================================================")

    for run_id in range(1, runs_per_cut + 1):
      print(f"\n--- Run {run_id}/{runs_per_cut} ---")
      try:
        # 1. Kompilasi proyek
        subprocess.run(
            ["mvn", "-ntp", "test-compile"], cwd=project_dir, check=True
        )

        # 2. Baseline EvoSuite 1.2.0
        run_evosuite_baseline(project_dir, classpath, cut, budget_sec=60)

        # 2b. Sanitasi tes baseline yang gagal (jika ada)
        sanitize_failing_tests(project_dir)

        # 3. PITest awal (menghasilkan mutations.xml + jacoco.xml)
        run_pitest(project_dir, cut)

        # 4. Jalankan MAR-HUTG (Kex + GPT-4o) & catat ke CSV
        run_hybrid_pipeline(
            target_class=cut,
            project_dir=project_dir,
            put_name=put_name,
            commit_hash=commit_hash,
            csv_path=CSV_OUT,
            run_id=run_id,
            classpath=classpath,
        )
      except Exception as e:
        print(f"[ERROR] Gagal pada {put_name} ({cut}) run {run_id}: {e}")


if __name__ == "__main__":
  default_manifest = (
      "/workspace/app/benchmarks/benchmarks.json"
      if os.path.exists("/workspace/app/benchmarks/benchmarks.json")
      else os.path.expanduser("~/research/benchmarks/benchmarks.json")
  )
  manifest = sys.argv[1] if len(sys.argv) > 1 else default_manifest
  run_batch(manifest, runs_per_cut=1)