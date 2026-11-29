import csv
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

CSV_OUT = os.environ.get(
    "FAULT_CSV_OUT",
    "/workspace/results/fault_reproduction.csv"
    if os.path.exists("/workspace/results")
    else os.path.expanduser("~/research/results/fault_reproduction.csv"),
)


def parse_surefire_outcomes(project_dir: str) -> dict[str, str]:
  """Membaca status (PASS/FAIL/ERROR) tiap metode tes dari laporan Surefire XML."""
  outcomes: dict[str, str] = {}
  report_dir = os.path.join(project_dir, "target", "surefire-reports")
  for xml_file in glob.glob(os.path.join(report_dir, "TEST-*.xml")):
    tree = ET.parse(xml_file)
    for tc in tree.getroot().findall("testcase"):
      key = f"{tc.attrib['classname']}#{tc.attrib['name']}"
      if tc.find("failure") is not None:
        outcomes[key] = "FAIL"
      elif tc.find("error") is not None:
        outcomes[key] = "ERROR"
      else:
        outcomes[key] = "PASS"
  return outcomes


def run_cut_tests(project_dir: str, cut: str) -> tuple[bool, dict[str, str]]:
  """Menjalankan seluruh tes milik CUT dan mengembalikan (compile_ok, outcomes)."""
  parts = cut.split(".")
  pkg_prefix = ".".join(parts[:-1]) + "." if len(parts) > 1 else ""
  pattern = f"{pkg_prefix}{parts[-1]}*Test"

  report_dir = os.path.join(project_dir, "target", "surefire-reports")
  if os.path.exists(report_dir):
    shutil.rmtree(report_dir)

  proc = subprocess.run(
      ["mvn", "-ntp", "test-compile", "surefire:test", f"-Dtest={pattern}"],
      cwd=project_dir,
      capture_output=True,
      text=True,
  )
  outcomes = parse_surefire_outcomes(project_dir)
  compile_ok = bool(outcomes) or proc.returncode == 0
  return compile_ok, outcomes


def evaluate_entry(entry: dict) -> dict:
  project_dir = os.path.expanduser(entry["project_root"])
  buggy_commit = entry["commit_hash"]
  patched_commit = entry.get("patched_commit_hash", "")
  cut = entry["cut"]

  if not patched_commit:
    raise ValueError(f"patched_commit_hash kosong untuk {entry['name']}")

  test_java_dir = os.path.join(project_dir, "src", "test", "java")
  candidates_dir = os.path.join(project_dir, "src", "test_bug_candidates")

  # 1. Cadangkan src/test/java asli dan pom.xml sebelum menggabungkan kandidat bug
  tmp_dir = tempfile.mkdtemp(prefix="mar_hutg_fault_")
  saved_orig_tests = os.path.join(tmp_dir, "orig_test_java")
  saved_merged_tests = os.path.join(tmp_dir, "merged_test_java")
  saved_pom = os.path.join(tmp_dir, "pom.xml")

  shutil.copytree(test_java_dir, saved_orig_tests)
  shutil.copytree(test_java_dir, saved_merged_tests)
  if os.path.exists(candidates_dir):
    shutil.copytree(candidates_dir, saved_merged_tests, dirs_exist_ok=True)
  shutil.copy2(os.path.join(project_dir, "pom.xml"), saved_pom)

  try:
    # 2. Jalankan test suite gabungan (lolos + kandidat bug) pada versi BUGGY
    shutil.rmtree(test_java_dir)
    shutil.copytree(saved_merged_tests, test_java_dir)
    buggy_ok, buggy_outcomes = run_cut_tests(project_dir, cut)

    # 3. Checkout versi PATCHED, pasang ulang pom.xml & test suite gabungan
    subprocess.run(
        ["git", "checkout", "-f", patched_commit],
        cwd=project_dir,
        check=True,
        capture_output=True,
    )
    shutil.copy2(saved_pom, os.path.join(project_dir, "pom.xml"))
    if os.path.exists(test_java_dir):
      shutil.rmtree(test_java_dir)
    shutil.copytree(saved_merged_tests, test_java_dir)

    patched_ok, patched_outcomes = run_cut_tests(project_dir, cut)
  finally:
    # 4. Kembalikan repositori ke versi BUGGY + src/test/java asli (tanpa kandidat gagal)
    subprocess.run(
        ["git", "checkout", "-f", buggy_commit],
        cwd=project_dir,
        check=True,
        capture_output=True,
    )
    shutil.copy2(saved_pom, os.path.join(project_dir, "pom.xml"))
    if os.path.exists(test_java_dir):
      shutil.rmtree(test_java_dir)
    shutil.copytree(saved_orig_tests, test_java_dir)
    shutil.rmtree(tmp_dir, ignore_errors=True)

  # 5. Bandingkan hasil per metode tes (berbeda status = bug terdeteksi)
  diff_tests = [
      t
      for t in sorted(set(buggy_outcomes) | set(patched_outcomes))
      if buggy_outcomes.get(t) != patched_outcomes.get(t)
  ]
  return {
      "timestamp": datetime.now(timezone.utc).isoformat(),
      "put_name": entry["name"],
      "buggy_commit": buggy_commit,
      "patched_commit": patched_commit,
      "cut": cut,
      "buggy_tests_total": len(buggy_outcomes),
      "patched_tests_total": len(patched_outcomes),
      "patched_compile_ok": patched_ok,
      "diff_count": len(diff_tests),
      "fault_reproduced": len(diff_tests) > 0,
      "diff_tests": ";".join(diff_tests),
  }


def main(manifest_path: str) -> None:
  with open(manifest_path, "r", encoding="utf-8") as f:
    benchmarks = json.load(f)

  os.makedirs(os.path.dirname(os.path.abspath(CSV_OUT)), exist_ok=True)
  fieldnames = [
      "timestamp",
      "put_name",
      "buggy_commit",
      "patched_commit",
      "cut",
      "buggy_tests_total",
      "patched_tests_total",
      "patched_compile_ok",
      "diff_count",
      "fault_reproduced",
      "diff_tests",
  ]
  file_exists = os.path.exists(CSV_OUT) and os.path.getsize(CSV_OUT) > 0

  with open(CSV_OUT, "a", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=fieldnames)
    if not file_exists:
      writer.writeheader()
    for entry in benchmarks:
      res = evaluate_entry(entry)
      writer.writerow(res)
      print(
          f"[FaultRepro] {res['put_name']} -> "
          f"reproduced={res['fault_reproduced']} (diff={res['diff_count']})"
      )


if __name__ == "__main__":
  manifest = (
      sys.argv[1]
      if len(sys.argv) > 1
      else "/workspace/app/benchmarks/benchmarks.json"
  )
  main(manifest)