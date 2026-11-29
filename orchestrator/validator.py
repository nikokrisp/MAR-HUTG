import glob
import os
import re
import shutil
import subprocess
from llm_generator import repair_failed_test
import xml.etree.ElementTree as ET

KEX_HELPER_FILES = {"EqualityUtils.java", "ReflectionUtils.java"}


def _remove_compiled_classes(project_dir: str, test_file_rel_path: str) -> None:
  """Menghapus file .class (beserta inner class) di target/test-classes agar tidak dieksekusi ulang Surefire."""
  rel_no_ext = test_file_rel_path.replace("src/test/java/", "").removesuffix(".java")
  class_base = os.path.join(project_dir, "target", "test-classes", rel_no_ext)
  targets = [f"{class_base}.class", *glob.glob(f"{class_base}$*.class")]
  for cls_file in targets:
    if os.path.exists(cls_file):
      os.remove(cls_file)
      
      
def _prune_failing_methods(
    project_dir: str, test_file_abs: str, test_class_fqn: str
) -> int:
  """Menonaktifkan hanya metode @Test yang gagal berdasarkan laporan Surefire XML."""
  report_xml = os.path.join(
      project_dir, "target", "surefire-reports", f"TEST-{test_class_fqn}.xml"
  )
  if not os.path.exists(report_xml) or not os.path.exists(test_file_abs):
    return 0

  tree = ET.parse(report_xml)
  failed_methods = [
      tc.attrib["name"]
      for tc in tree.getroot().findall("testcase")
      if tc.find("failure") is not None or tc.find("error") is not None
  ]
  if not failed_methods:
    return 0

  with open(test_file_abs, "r", encoding="utf-8") as f:
    content = f.read()

  pruned = 0
  for method in failed_methods:
    pattern = rf"@Test(?:\([^)]*\))?\s+(public\s+void\s+{re.escape(method)}\s*\()"
    content, count = re.subn(
        pattern, r"// [Pruned failing oracle]\n  \1", content
    )
    pruned += count

  if pruned > 0:
    with open(test_file_abs, "w", encoding="utf-8") as f:
      f.write(content)
  return pruned


def run_and_integrate_kex(
    project_dir: str,
    class_name: str,
    output_dir: str = "/tmp/kex-out",
    timeout_sec: int = 120,
    classpath: str = "target/classes",
) -> tuple[int, list[str]]:
  """Menjalankan Kex 0.0.8 dalam concolic mode (tanpa built-in coverage),

  menyalin utilitas & test Java ke src/test/java, menamai ulang test agar
  terdeteksi Surefire (*_KexTest.java), dan memvalidasi tiap file dengan Maven.

  Returns:
    (jumlah_test_lolos, daftar_path_relatif_test_lolos)
  """
  if os.path.exists(output_dir):
    shutil.rmtree(output_dir)

  kex_script = os.environ.get(
    "KEX_SCRIPT",
    "/workspace/tools/kex/kex.py"
    if os.path.exists("/workspace/tools/kex/kex.py")
    else os.path.expanduser("~/research/tools/kex/kex.py"),
  )
  cmd = [
      "python3",
      kex_script,
      "-cp",
      classpath,
      "-t",
      class_name,
      "-m",
      "concolic",
      "--option",
      "kex:computeCoverage:false",
      "--option",
      "testGen:testCaseLanguage:java",
      "--output",
      output_dir,
  ]

  try:
    subprocess.run(
        cmd,
        cwd=project_dir,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
    )
  except subprocess.TimeoutExpired:
    print(f"[Kex] Timeout setelah {timeout_sec}s untuk {class_name}.")

  kex_tests_root = os.path.join(output_dir, "tests")
  if not os.path.exists(kex_tests_root):
    return 0, []

  package_parts = class_name.split(".")[:-1]
  pkg_rel_dir = os.path.join(*package_parts) if package_parts else ""
  src_kex_pkg_dir = os.path.join(kex_tests_root, pkg_rel_dir)
  dest_test_pkg_dir = os.path.join(project_dir, "src", "test", "java", pkg_rel_dir)
  os.makedirs(dest_test_pkg_dir, exist_ok=True)

  if not os.path.exists(src_kex_pkg_dir):
    return 0, []

  java_files = glob.glob(os.path.join(src_kex_pkg_dir, "*.java"))

  # 1. Salin kelas utilitas pendukung Kex terlebih dahulu (EqualityUtils, ReflectionUtils)
  for fpath in java_files:
    fname = os.path.basename(fpath)
    if fname in KEX_HELPER_FILES:
      shutil.copy2(fpath, os.path.join(dest_test_pkg_dir, fname))

  # 2. Salin, rename (*_KexTest.java), dan validasi tiap file test Kex secara terisolasi
  integrated_rel_paths: list[str] = []
  for fpath in java_files:
    fname = os.path.basename(fpath)
    if fname in KEX_HELPER_FILES:
      continue

    orig_cls_name = fname.replace(".java", "")
    new_cls_name = (
        orig_cls_name
        if orig_cls_name.endswith("Test")
        else f"{orig_cls_name}_KexTest"
    )
    dest_file_abs = os.path.join(dest_test_pkg_dir, f"{new_cls_name}.java")
    dest_file_rel = os.path.relpath(dest_file_abs, project_dir)

    with open(fpath, "r", encoding="utf-8") as f:
      code = f.read()

    # Ganti deklarasi kelas & konstruktor (jika ada) agar cocok dengan nama file baru
    if new_cls_name != orig_cls_name:
      code = re.sub(rf"\b{re.escape(orig_cls_name)}\b", new_cls_name, code)

    with open(dest_file_abs, "w", encoding="utf-8") as f:
      f.write(code)

    test_fqn = (
        f"{'.'.join(package_parts)}.{new_cls_name}"
        if package_parts
        else new_cls_name
    )
    proc = subprocess.run(
        ["mvn", "-ntp", "test", f"-Dtest={test_fqn}"],
        cwd=project_dir,
        capture_output=True,
        text=True,
    )

    if proc.returncode == 0:
      integrated_rel_paths.append(dest_file_rel)
      print(f"[Kex] LOLOS & terintegrasi: {new_cls_name}")
    else:
      os.remove(dest_file_abs)
      _remove_compiled_classes(project_dir, dest_file_rel)
      print(f"[Kex] GAGAL (dihapus): {new_cls_name}")

  return len(integrated_rel_paths), integrated_rel_paths


def validate_and_repair_llm_test(
    project_dir: str,
    class_name: str,
    source_code: str,
    test_file_rel_path: str,
    candidate_test_code: str,
    code_summary: str | None = None,
    max_retries: int = 2,
) -> tuple[bool, str]:
  """Menulis kandidat test GPT-4o, menjalankan `mvn test`, dan memanggil

  repair_failed_test jika terjadi compilation/assertion error.
  """
  test_file_abs = os.path.join(project_dir, test_file_rel_path)
  test_class_fqn = (
      test_file_rel_path.replace("src/test/java/", "")
      .replace(".java", "")
      .replace("/", ".")
  )
  current_code = candidate_test_code

  last_output = ""
  for attempt in range(max_retries + 1):
    with open(test_file_abs, "w", encoding="utf-8") as f:
      f.write(current_code)

    proc = subprocess.run(
        ["mvn", "-ntp", "test", f"-Dtest={test_class_fqn}"],
        cwd=project_dir,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
      return True, current_code

    last_output = proc.stdout + "\n" + proc.stderr
    if attempt < max_retries:
      current_code = repair_failed_test(
          class_name=class_name,
          source_code=source_code,
          failed_test_code=current_code,
          error_log=last_output[-1500:],
          code_summary=code_summary,
      )

  # Jika bukan compilation error: arsipkan versi utuh untuk fault reproduction,
  # lalu pangkas hanya metode yang gagal agar metode yang lolos tetap masuk PITest
  is_compile_err = "COMPILATION ERROR" in last_output
  if os.path.exists(test_file_abs) and not is_compile_err:
    rel_inside_test = test_file_rel_path.replace("src/test/java/", "", 1)
    cand_path = os.path.join(
        project_dir, "src", "test_bug_candidates", rel_inside_test
    )
    os.makedirs(os.path.dirname(cand_path), exist_ok=True)
    shutil.copy2(test_file_abs, cand_path)
    print(f"[FaultCandidate] Diarsipkan untuk evaluasi patched: {cand_path}")

    pruned = _prune_failing_methods(project_dir, test_file_abs, test_class_fqn)
    if pruned > 0:
      recheck = subprocess.run(
          ["mvn", "-ntp", "test", f"-Dtest={test_class_fqn}"],
          cwd=project_dir,
          capture_output=True,
          text=True,
      )
      if recheck.returncode == 0:
        with open(test_file_abs, "r", encoding="utf-8") as f:
          pruned_code = f.read()
        print(
            f"[ExeFilter] Memangkas {pruned} metode gagal; "
            f"metode lolos pada {test_class_fqn} tetap dipertahankan."
        )
        return True, pruned_code

  if os.path.exists(test_file_abs):
    os.remove(test_file_abs)
  _remove_compiled_classes(project_dir, test_file_rel_path)
  return False, current_code