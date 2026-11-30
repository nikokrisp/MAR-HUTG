from collections.abc import Mapping
import csv
from datetime import datetime, timezone
import glob
import os
import re
import xml.etree.ElementTree as ET
from router import EXCLUDED_STATUSES, KILLED_STATUSES, make_mutant_id

CSV_COLUMNS = [
    "timestamp",
    "mode",
    "run_id",
    "put_name",
    "commit_hash",
    "cut",
    "iteration",
    "line_coverage_pct",
    "branch_coverage_pct",
    "mutation_score_pct",
    "ms_star_pct",
    "killed",
    "uncovered",
    "survived",
    "equiv_mutants",
    "total_mutants",
    "se_candidates",
    "se_valid",
    "se_reached",
    "se_killed",
    "llm_candidates",
    "llm_valid",
    "llm_killed",
    "uncov_routed",
    "uncov_reached",
    "uncov_killed",
    "surv_routed",
    "surv_killed",
    "t0_uncov_to_killed",
    "t0_uncov_to_survived",
    "t0_uncov_to_uncov",
    "t0_surv_to_killed",
    "t0_surv_to_survived",
    "final_test_count",
    "llm_calls",
    "llm_tokens",
    "elapsed_sec",
    "stage_timings",
    "notes",
]


def parse_jacoco_metrics(
    project_dir: str, target_class: str
) -> tuple[float, float]:
  """Membaca target/site/jacoco/jacoco.xml dan mengembalikan (line_cov_pct, branch_cov_pct)."""
  jacoco_path = os.path.join(
      project_dir, "target", "site", "jacoco", "jacoco.xml"
  )
  if not os.path.exists(jacoco_path):
    return 0.0, 0.0

  tree = ET.parse(jacoco_path)
  root = tree.getroot()
  target_internal_name = target_class.replace(".", "/")

  for cls_elem in root.findall(".//class"):
    if cls_elem.attrib.get("name") == target_internal_name:
      line_cov = 0.0
      branch_cov = 0.0
      for counter in cls_elem.findall("counter"):
        ctype = counter.attrib.get("type")
        covered = int(counter.attrib.get("covered", "0"))
        missed = int(counter.attrib.get("missed", "0"))
        total = covered + missed
        if total > 0:
          pct = (covered / total) * 100.0
          if ctype == "LINE":
            line_cov = round(pct, 2)
          elif ctype == "BRANCH":
            branch_cov = round(pct, 2)
      return line_cov, branch_cov

  return 0.0, 0.0


def parse_jacoco_covered_lines(project_dir: str, target_class: str) -> set[int]:
  """Mengembalikan himpunan nomor baris CUT yang tereksekusi (ci > 0) di jacoco.xml."""
  jacoco_path = os.path.join(
      project_dir, "target", "site", "jacoco", "jacoco.xml"
  )
  if not os.path.exists(jacoco_path):
    return set()

  parts = target_class.split(".")
  pkg_internal = "/".join(parts[:-1])
  src_file_name = f"{parts[-1]}.java"

  tree = ET.parse(jacoco_path)
  root = tree.getroot()
  covered_lines: set[int] = set()

  for pkg in root.findall("package"):
    if pkg.attrib.get("name", "") != pkg_internal:
      continue
    for sf in pkg.findall("sourcefile"):
      if sf.attrib.get("name", "") != src_file_name:
        continue
      for line in sf.findall("line"):
        ci = int(line.attrib.get("ci", "0"))
        if ci > 0:
          covered_lines.add(int(line.attrib.get("nr", "0")))
      return covered_lines

  return covered_lines


def count_test_methods(project_dir: str, target_class: str) -> int:
  """Menghitung jumlah metode @Test aktif pada test suite CUT (ukuran test suite RQ3)."""
  parts = target_class.split(".")
  pkg_dir = os.path.join(*parts[:-1]) if len(parts) > 1 else ""
  simple_name = parts[-1]
  pattern = os.path.join(
      project_dir, "src", "test", "java", pkg_dir, f"{simple_name}*Test.java"
  )
  count = 0
  for path in glob.glob(pattern):
    with open(path, "r", encoding="utf-8") as f:
      for line in f:
        stripped = line.strip()
        if stripped.startswith("//"):
          continue
        if re.match(r"@Test\b", stripped):
          count += 1
  return count


def parse_pitest_metrics(
    mutations_xml_path: str | None,
    target_class: str,
    equiv_mutants: int = 0,
    equiv_ids: set[str] | None = None,
) -> dict[str, int | float]:
  """Membaca mutations.xml sesuai pemetaan dimana NON_VIABLE dikeluarkan dan MS* dihitung."""
  if not mutations_xml_path or not os.path.exists(mutations_xml_path):
    return {
        "mutation_score_pct": 0.0,
        "ms_star_pct": 0.0,
        "killed": 0,
        "uncovered": 0,
        "survived": 0,
        "equiv_mutants": 0,
        "total_mutants": 0,
    }

  tree = ET.parse(mutations_xml_path)
  root = tree.getroot()

  killed = 0
  uncovered = 0
  survived = 0
  matched_equiv = 0
  total = 0

  for mut in root.findall("mutation"):
    mutated_cls = (mut.findtext("mutatedClass") or "").strip()
    if mutated_cls != target_class:
      continue
    status = (mut.attrib.get("status") or "").strip().upper()
    if status in EXCLUDED_STATUSES:
      continue
    total += 1
    if status in KILLED_STATUSES:
      killed += 1
    elif status == "NO_COVERAGE":
      uncovered += 1
    elif status == "SURVIVED":
      survived += 1
      if equiv_ids is not None:
        rec = {
            "mutated_class": mutated_cls,
            "mutated_method": (mut.findtext("mutatedMethod") or "").strip(),
            "method_desc": (mut.findtext("methodDescription") or "").strip(),
            "line_number": int((mut.findtext("lineNumber") or "0").strip()),
            "mutator": (mut.findtext("mutator") or "").strip(),
            "description": (mut.findtext("description") or "").strip(),
        }
        if make_mutant_id(rec) in equiv_ids:
          matched_equiv += 1
    else:
      uncovered += 1

  ms = round((killed / total) * 100.0, 2) if total > 0 else 0.0
  adj_equiv = (
      matched_equiv if equiv_ids is not None else min(equiv_mutants, survived)
  )
  denom_star = total - adj_equiv
  if denom_star > 0:
    ms_star = round((killed / denom_star) * 100.0, 2)
  else:
    ms_star = 100.0 if total > 0 else 0.0

  return {
      "mutation_score_pct": ms,
      "ms_star_pct": ms_star,
      "killed": killed,
      "uncovered": uncovered,
      "survived": survived,
      "equiv_mutants": adj_equiv,
      "total_mutants": total,
  }


def append_experiment_row(
    csv_path: str,
    put_name: str,
    commit_hash: str,
    cut: str,
    iteration: int,
    project_dir: str,
    mutations_xml_path: str | None,
    mode: str = "P",
    run_id: int = 1,
    equiv_mutants: int = 0,
    equiv_ids: set[str] | None = None,
    se_stats: Mapping[str, int | float] | None = None,
    llm_stats: Mapping[str, int | float] | None = None,
    route_stats: Mapping[str, int] | None = None,
    transitions: Mapping[str, int] | None = None,
    llm_calls: int = 0,
    llm_tokens: int = 0,
    elapsed_sec: float = 0.0,
    stage_timings: str = "",
    notes: str = "",
) -> None:
  """Menambahkan satu baris evaluasi lengkap (RQ1–RQ3, Table 3–6, Fig. 2–4) ke CSV."""
  os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
  line_cov, branch_cov = parse_jacoco_metrics(project_dir, cut)
  pit = parse_pitest_metrics(
      mutations_xml_path,
      cut,
      equiv_mutants=equiv_mutants,
      equiv_ids=equiv_ids,
  )
  se = se_stats or {}
  llm = llm_stats or {}
  rt = route_stats or {}
  tr = transitions or {}

  file_exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
  row = {
      "timestamp": datetime.now(timezone.utc).isoformat(),
      "mode": mode,
      "run_id": run_id,
      "put_name": put_name,
      "commit_hash": commit_hash,
      "cut": cut,
      "iteration": iteration,
      "line_coverage_pct": line_cov,
      "branch_coverage_pct": branch_cov,
      "mutation_score_pct": pit["mutation_score_pct"],
      "ms_star_pct": pit["ms_star_pct"],
      "killed": pit["killed"],
      "uncovered": pit["uncovered"],
      "survived": pit["survived"],
      "equiv_mutants": pit["equiv_mutants"],
      "total_mutants": pit["total_mutants"],
      "se_candidates": int(se.get("candidates", 0)),
      "se_valid": int(se.get("valid", 0)),
      "se_reached": int(se.get("reached", 0)),
      "se_killed": int(se.get("killed", 0)),
      "llm_candidates": int(llm.get("candidates", 0)),
      "llm_valid": int(llm.get("valid", 0)),
      "llm_killed": int(llm.get("killed", 0)),
      "uncov_routed": int(rt.get("uncov_routed", 0)),
      "uncov_reached": int(rt.get("uncov_reached", 0)),
      "uncov_killed": int(rt.get("uncov_killed", 0)),
      "surv_routed": int(rt.get("surv_routed", 0)),
      "surv_killed": int(rt.get("surv_killed", 0)),
      "t0_uncov_to_killed": int(tr.get("t0_uncov_to_killed", 0)),
      "t0_uncov_to_survived": int(tr.get("t0_uncov_to_survived", 0)),
      "t0_uncov_to_uncov": int(tr.get("t0_uncov_to_uncov", 0)),
      "t0_surv_to_killed": int(tr.get("t0_surv_to_killed", 0)),
      "t0_surv_to_survived": int(tr.get("t0_surv_to_survived", 0)),
      "final_test_count": count_test_methods(project_dir, cut),
      "llm_calls": llm_calls,
      "llm_tokens": llm_tokens,
      "elapsed_sec": round(elapsed_sec, 3),
      "stage_timings": stage_timings,
      "notes": notes,
  }

  with open(csv_path, "a", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
    if not file_exists:
      writer.writeheader()
    writer.writerow(row)