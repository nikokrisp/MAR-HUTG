import glob
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from llm_generator import repair_failed_test
from metrics_logger import parse_jacoco_covered_lines

KEX_HELPER_FILES = {"EqualityUtils.java", "ReflectionUtils.java"}


def _remove_compiled_classes(project_dir: str, test_file_rel_path: str) -> None:
  """Menghapus .class (beserta inner class) di target/test-classes agar tidak dijalankan ulang."""
  rel_no_ext = test_file_rel_path.replace("src/test/java/", "").removesuffix(
      ".java"
  )
  class_base = os.path.join(project_dir, "target", "test-classes", rel_no_ext)
  targets = [f"{class_base}.class", *glob.glob(f"{class_base}$*.class")]
  for cls_file in targets:
    if os.path.exists(cls_file):
      os.remove(cls_file)


def _count_test_methods_in_code(code: str) -> int:
  return sum(
      1
      for ln in code.splitlines()
      if not ln.strip().startswith("//") and re.match(r"@Test\b", ln.strip())
  )


def _run_mvn_test_stable(
    project_dir: str,
    test_fqn: str,
    repeats: int = 3,
    clean_jacoco_last: bool = False,
) -> tuple[bool, str]:
  """Memastikan test lolos `repeats` (default 3) kali eksekusi berturut-turut (Subbab C)."""
  last_output = ""
  for run_idx in range(repeats):
    pom_path = os.path.join(project_dir, "pom.xml")
    has_jacoco = (
        os.path.exists(pom_path)
        and "jacoco-maven-plugin"
        in open(pom_path, "r", encoding="utf-8", errors="ignore").read()
    )

    cmd = ["mvn", "-ntp"]
    if clean_jacoco_last and run_idx == repeats - 1:
      jacoco_exec = os.path.join(project_dir, "target", "jacoco.exec")
      if os.path.exists(jacoco_exec):
        os.remove(jacoco_exec)
      if not has_jacoco:
        cmd.append("org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent")
      cmd.extend(["test", "org.jacoco:jacoco-maven-plugin:0.8.12:report"])
    else:
      cmd.append("test")

    cmd.extend([
        "-Dsurefire.failIfNoSpecifiedTests=false",
        f"-Dtest={test_fqn}",
    ])

    proc = subprocess.run(
        cmd,
        cwd=project_dir,
        capture_output=True,
        text=True,
    )
    last_output = proc.stdout + "\n" + proc.stderr
    if proc.returncode != 0:
      return False, last_output
  return True, last_output


def _adjust_assertions_to_actual(
    project_dir: str, test_file_abs: str, test_class_fqn: str
) -> int:
  """Menyesuaikan assertion yang masih gagal ke keluaran asli program (Subbab C)."""
  report_xml = os.path.join(
      project_dir, "target", "surefire-reports", f"TEST-{test_class_fqn}.xml"
  )
  if not os.path.exists(report_xml) or not os.path.exists(test_file_abs):
    return 0

  tree = ET.parse(report_xml)
  with open(test_file_abs, "r", encoding="utf-8") as f:
    content = f.read()

  adjusted = 0
  for tc in tree.getroot().findall("testcase"):
    failure = tc.find("failure")
    if failure is None:
      continue
    msg = (failure.attrib.get("message", "") or "") + "\n" + (failure.text or "")
    # Pola JUnit 4 ComparisonFailure: expected:<...>[X]<...> but was:<...>[Y]<...>
    m = re.search(r"expected:<(.*?)>\s+but was:<(.*?)>", msg)
    if not m:
      continue
    expected_val = m.group(1).replace("[", "").replace("]", "")
    actual_val = m.group(2).replace("[", "").replace("]", "")
    if not expected_val or expected_val == actual_val:
      continue

    method = tc.attrib.get("name", "")
    method_pat = re.compile(
        rf"(public\s+void\s+{re.escape(method)}\s*\(\s*\)[^{{]*\{{.*?\n\s*\}})",
        re.DOTALL,
    )
    mm = method_pat.search(content)
    if not mm:
      continue
    body = mm.group(1)
    # Coba ganti literal string terlebih dahulu, lalu literal numerik/boolean
    new_body = body
    if f'"{expected_val}"' in body:
      new_body = body.replace(f'"{expected_val}"', f'"{actual_val}"', 1)
    elif f"assertEquals({expected_val}," in body:
      new_body = body.replace(
          f"assertEquals({expected_val},", f"assertEquals({actual_val},", 1
      )
    if new_body != body:
      content = content[: mm.start(1)] + new_body + content[mm.end(1) :]
      adjusted += 1

  if adjusted > 0:
    with open(test_file_abs, "w", encoding="utf-8") as f:
      f.write(content)
  return adjusted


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


def _invoke_kex(
    project_dir: str,
    kex_script: str,
    classpath: str,
    target_spec: str,
    output_dir: str,
    timeout_sec: int,
) -> bool:
  if os.path.exists(output_dir):
    shutil.rmtree(output_dir)
  cmd = [
      "python3",
      kex_script,
      "-cp",
      classpath,
      "-t",
      target_spec,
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
    print(f"[Kex] Timeout setelah {timeout_sec}s untuk {target_spec}.")
  return os.path.exists(os.path.join(output_dir, "tests"))


def run_and_integrate_kex(
    project_dir: str,
    class_name: str,
    target_methods: list[str] | None = None,
    target_lines: set[int] | None = None,
    output_dir: str = "/tmp/kex-out",
    timeout_sec: int = 120,
    classpath: str = "target/classes",
    stability_runs: int = 3,
    iter_tag: str = "i1",
) -> tuple[int, list[str], dict[str, int | float]]:
  """Menjalankan Kex 0.0.8 mode concolic per method target (Table 1 & Subbab C).

  Hanya kasus uji yang lolos 3x eksekusi DAN mengeksekusi baris mutasi target
  (diperiksa via JaCoCo) yang diteruskan ke valid test pool P.
  """
  kex_script = os.environ.get(
      "KEX_SCRIPT",
      "/workspace/tools/kex/kex.py"
      if os.path.exists("/workspace/tools/kex/kex.py")
      else os.path.expanduser("~/research/tools/kex/kex.py"),
  )

  # Susun daftar target per method (skip <clinit>; <init> diarahkan ke kelas)
  unique_methods = sorted({
      m for m in (target_methods or []) if m and m not in {"<init>", "<clinit>"}
  })
  target_specs = (
      [f"{class_name}::{m}" for m in unique_methods]
      if unique_methods
      else [class_name]
  )
  per_target_timeout = max(20, timeout_sec // max(len(target_specs), 1))

  package_parts = class_name.split(".")[:-1]
  pkg_rel_dir = os.path.join(*package_parts) if package_parts else ""
  dest_test_pkg_dir = os.path.join(
      project_dir, "src", "test", "java", pkg_rel_dir
  )
  os.makedirs(dest_test_pkg_dir, exist_ok=True)

  stats: dict[str, int | float] = {
      "candidates": 0,
      "valid": 0,
      "reached": 0,
      "killed": 0,
      "se_sec": 0.0,
      "val_sec": 0.0,
  }
  integrated_rel_paths: list[str] = []
  reached_target_lines: set[int] = set()

  generated_sources: list[tuple[str, str]] = []
  for idx, spec in enumerate(target_specs):
    sub_out = f"{output_dir}_{idx}"
    t_se0 = time.perf_counter()
    has_tests = _invoke_kex(
        project_dir, kex_script, classpath, spec, sub_out, per_target_timeout
    )
    # Fallback ke level kelas jika sintaks method tidak menghasilkan output
    if not has_tests and "::" in spec and len(target_specs) == 1:
      has_tests = _invoke_kex(
          project_dir, kex_script, classpath, class_name, sub_out, timeout_sec
      )
    stats["se_sec"] += time.perf_counter() - t_se0

    src_pkg_dir = os.path.join(sub_out, "tests", pkg_rel_dir)
    if os.path.exists(src_pkg_dir):
      for fpath in sorted(glob.glob(os.path.join(src_pkg_dir, "*.java"))):
        generated_sources.append((fpath, f"{iter_tag}_m{idx}"))

  # 1. Salin utilitas pendukung Kex terlebih dahulu
  for fpath, _ in generated_sources:
    fname = os.path.basename(fpath)
    if fname in KEX_HELPER_FILES:
      shutil.copy2(fpath, os.path.join(dest_test_pkg_dir, fname))

  # 2. Validasi 3x + cek keterjangkauan baris mutasi via JaCoCo untuk tiap tes Kex
  for fpath, suffix in generated_sources:
    fname = os.path.basename(fpath)
    if fname in KEX_HELPER_FILES:
      continue

    stats["candidates"] += 1
    orig_cls_name = fname.removesuffix(".java")
    new_cls_name = f"{orig_cls_name}_{suffix}_KexTest"
    dest_file_abs = os.path.join(dest_test_pkg_dir, f"{new_cls_name}.java")
    dest_file_rel = os.path.relpath(dest_file_abs, project_dir)

    with open(fpath, "r", encoding="utf-8") as f:
      code = f.read()
    code = re.sub(rf"\b{re.escape(orig_cls_name)}\b", new_cls_name, code)
    with open(dest_file_abs, "w", encoding="utf-8") as f:
      f.write(code)

    test_fqn = (
        f"{'.'.join(package_parts)}.{new_cls_name}"
        if package_parts
        else new_cls_name
    )

    t_val0 = time.perf_counter()
    passed_3x, _ = _run_mvn_test_stable(
        project_dir,
        test_fqn,
        repeats=stability_runs,
        clean_jacoco_last=True,
    )
    stats["val_sec"] += time.perf_counter() - t_val0

    if not passed_3x:
      os.remove(dest_file_abs)
      _remove_compiled_classes(project_dir, dest_file_rel)
      print(f"[Kex] GAGAL validasi {stability_runs}x (dihapus): {new_cls_name}")
      continue

    # Cek keterjangkauan baris mutasi target melalui JaCoCo (Subbab C)
    if target_lines:
      covered = parse_jacoco_covered_lines(project_dir, class_name)
      hit = covered & target_lines
      if not hit:
        os.remove(dest_file_abs)
        _remove_compiled_classes(project_dir, dest_file_rel)
        print(
            f"[Kex] Tidak mengeksekusi baris mutasi target (ditolak): {new_cls_name}"
        )
        continue
      reached_target_lines.update(hit)

    integrated_rel_paths.append(dest_file_rel)
    stats["valid"] += 1
    print(f"[Kex] LOLOS {stability_runs}x & menjangkau target: {new_cls_name}")

  stats["reached"] = len(reached_target_lines)
  return len(integrated_rel_paths), integrated_rel_paths, stats


def validate_and_repair_llm_test(
    project_dir: str,
    class_name: str,
    source_code: str,
    test_file_rel_path: str,
    candidate_test_code: str,
    method_name: str | None = None,
    target_lines: list[int] | None = None,
    max_retries: int = 2,
    stability_runs: int = 3,
) -> tuple[bool, str, dict[str, int | float]]:
  """Validasi kandidat test LLM: kompilasi, repair maks [r] kali, penyesuaian assertion

  ke keluaran asli, dan verifikasi lulus 3x eksekusi (Subbab C & Fig. 1 Tahap 5).
  """
  test_file_abs = os.path.join(project_dir, test_file_rel_path)
  os.makedirs(os.path.dirname(test_file_abs), exist_ok=True)
  test_class_fqn = (
      test_file_rel_path.replace("src/test/java/", "")
      .replace(".java", "")
      .replace("/", ".")
  )
  current_code = candidate_test_code
  total_candidates = max(1, _count_test_methods_in_code(candidate_test_code))
  stats: dict[str, int | float] = {
      "candidates": total_candidates,
      "valid": 0,
      "killed": 0,
      "llm_sec": 0.0,
      "val_sec": 0.0,
  }

  last_output = ""
  for attempt in range(max_retries + 1):
    with open(test_file_abs, "w", encoding="utf-8") as f:
      f.write(current_code)

    t_val0 = time.perf_counter()
    ok_3x, last_output = _run_mvn_test_stable(
        project_dir, test_class_fqn, repeats=stability_runs
    )
    stats["val_sec"] += time.perf_counter() - t_val0

    if ok_3x:
      stats["valid"] = _count_test_methods_in_code(current_code)
      return True, current_code, stats

    if attempt < max_retries:
      t_llm0 = time.perf_counter()
      current_code = repair_failed_test(
          class_name=class_name,
          source_code=source_code,
          failed_test_code=current_code,
          error_log=last_output[-1500:],
          method_name=method_name,
          target_lines=target_lines,
      )
      stats["llm_sec"] += time.perf_counter() - t_llm0

  # Jika bukan galat kompilasi:
  # 1) Arsipkan kandidat asli untuk evaluasi fault reproduction (opsional)
  # 2) Sesuaikan assertion gagal ke keluaran asli program (Subbab C)
  # 3) Pangkas metode yang masih gagal agar metode valid tetap dipertahankan
  is_compile_err = "COMPILATION ERROR" in last_output
  if os.path.exists(test_file_abs) and not is_compile_err:
    rel_inside_test = test_file_rel_path.replace("src/test/java/", "", 1)
    cand_path = os.path.join(
        project_dir, "src", "test_bug_candidates", rel_inside_test
    )
    os.makedirs(os.path.dirname(cand_path), exist_ok=True)
    shutil.copy2(test_file_abs, cand_path)

    adjusted = _adjust_assertions_to_actual(
        project_dir, test_file_abs, test_class_fqn
    )
    if adjusted > 0:
      t_val0 = time.perf_counter()
      ok_adj, _ = _run_mvn_test_stable(
          project_dir, test_class_fqn, repeats=stability_runs
      )
      stats["val_sec"] += time.perf_counter() - t_val0
      if ok_adj:
        with open(test_file_abs, "r", encoding="utf-8") as f:
          adj_code = f.read()
        stats["valid"] = _count_test_methods_in_code(adj_code)
        print(
            f"[OracleAdjust] Menyesuaikan {adjusted} assertion ke keluaran asli "
            f"& lolos {stability_runs}x: {test_class_fqn}"
        )
        return True, adj_code, stats

    pruned = _prune_failing_methods(project_dir, test_file_abs, test_class_fqn)
    if pruned > 0:
      t_val0 = time.perf_counter()
      ok_pruned, _ = _run_mvn_test_stable(
          project_dir, test_class_fqn, repeats=stability_runs
      )
      stats["val_sec"] += time.perf_counter() - t_val0
      if ok_pruned:
        with open(test_file_abs, "r", encoding="utf-8") as f:
          pruned_code = f.read()
        stats["valid"] = _count_test_methods_in_code(pruned_code)
        print(
            f"[ExeFilter] Memangkas {pruned} metode gagal; "
            f"{stats['valid']} metode valid lolos {stability_runs}x: {test_class_fqn}"
        )
        return True, pruned_code, stats

  if os.path.exists(test_file_abs):
    os.remove(test_file_abs)
  _remove_compiled_classes(project_dir, test_file_rel_path)
  return False, current_code, stats